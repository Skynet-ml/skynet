"""Find a newer version of each local CLI, and install it when the user asks.

The installed version comes from :func:`.cli_probe.probe_clis`. The newest
version comes from the place that each CLI's own updater reads:

- Claude Code: ``downloads.claude.ai`` on the release channel that
  ``autoUpdatesChannel`` in ``~/.claude/settings.json`` picks (``latest`` by
  default). ``claude update`` installs that channel's version, so a check on
  another channel would show an update that the command does not install.
- Codex: the ``@openai/codex`` package on npm, which ``codex update`` installs.
- Antigravity: a Homebrew cask install updates only through Homebrew (its
  ``agy`` wrapper turns agy's own updater off), so the module reads the
  cask's version and runs ``brew upgrade --cask``. Other installs read agy's
  own release pointer and run ``agy update``.

A failed or slow check means "no update", so the app never shows an update
that the module cannot confirm. The update commands are fixed: the app only
names the CLI. An update runs in the background; :func:`read_update` gives
its progress, so the app can show how much of the download arrived.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import pty
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from .cli_catalog import CliProvider
from .cli_probe import _version_tuple, clear_listed_cache, clear_probe_cache, cli_binary, cli_env, probe_clis

_CLAUDE_RELEASES = "https://downloads.claude.ai/claude-code-releases/{channel}"
_CODEX_NPM = "https://registry.npmjs.org/@openai/codex/latest"
_AGY_CASK = "https://formulae.brew.sh/api/cask/antigravity-cli.json"
_AGY_RELEASES = "https://storage.googleapis.com/antigravity-public/antigravity-cli/latest"
_AGY_CASK_NAME = "antigravity-cli"
_CLAUDE_DOWNLOADS = "https://downloads.claude.ai/claude-code-releases"
_CODEX_RELEASES = "https://github.com/openai/codex/releases/download"

_FETCH_SECONDS = 4.0
# Releases come out a few times a day at most; a failed check retries sooner.
_CACHE_SECONDS = 6 * 3600.0
_FAILED_CACHE_SECONDS = 1800.0
_UPDATE_SECONDS = 600.0

_lock = threading.Lock()
_latest: dict[CliProvider, tuple[float, str | None]] = {}
_jobs: dict[CliProvider, dict[str, Any]] = {}


def _claude_channel() -> str:
    """Return the Claude Code release channel that ``claude update`` follows.

    Returns:
        ``stable`` when ``~/.claude/settings.json`` asks for it, else ``latest``.
    """
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    try:
        document = json.loads((Path(config_dir) / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "latest"
    channel = document.get("autoUpdatesChannel") if isinstance(document, dict) else None
    return "stable" if channel == "stable" else "latest"


def _agy_cask(path: str | None) -> bool:
    """Return whether ``agy`` at ``path`` is the Homebrew cask install.

    Args:
        path: The resolved ``agy`` command, or ``None`` when it is missing.

    Returns:
        ``True`` when the command or its target lies in a Homebrew Caskroom,
        or the wrapper script runs the Caskroom binary.
    """
    if path is None:
        return False
    real = os.path.realpath(path)
    if f"/Caskroom/{_AGY_CASK_NAME}/" in real:
        return True
    try:
        # The cask installs a small shell wrapper, not a link.
        with Path(real).open("rb") as wrapper:
            return f"/Caskroom/{_AGY_CASK_NAME}/".encode() in wrapper.read(4096)
    except OSError:
        return False


def _fetch_latest(cli: CliProvider, cask: bool) -> str | None:
    """Ask the CLI's release source for its newest version.

    Args:
        cli: The CLI to check.
        cask: For agy, whether it is the Homebrew cask install.

    Returns:
        The newest ``major.minor.patch``, or ``None`` when the check fails.
    """
    try:
        if cli == "claude":
            response = httpx.get(_CLAUDE_RELEASES.format(channel=_claude_channel()), timeout=_FETCH_SECONDS)
            response.raise_for_status()
            text = response.text
        elif cli == "codex":
            response = httpx.get(_CODEX_NPM, timeout=_FETCH_SECONDS)
            response.raise_for_status()
            text = str(response.json().get("version", ""))
        elif cask:
            response = httpx.get(_AGY_CASK, timeout=_FETCH_SECONDS)
            response.raise_for_status()
            # The cask version is "<version>,<build>".
            text = str(response.json().get("version", "")).split(",")[0]
        else:
            response = httpx.get(_AGY_RELEASES, timeout=_FETCH_SECONDS)
            response.raise_for_status()
            text = response.text
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    found = _version_tuple(text.strip())
    return ".".join(str(part) for part in found) if found is not None else None


def _cached_latest(cli: CliProvider, cask: bool) -> str | None:
    """Return the CLI's newest version, from the cache while it is fresh.

    Args:
        cli: The CLI to check.
        cask: For agy, whether it is the Homebrew cask install.

    Returns:
        The newest version, or ``None`` when the check failed.
    """
    now = time.monotonic()
    with _lock:
        cached = _latest.get(cli)
    if cached is not None:
        age = now - cached[0]
        if age < (_CACHE_SECONDS if cached[1] is not None else _FAILED_CACHE_SECONDS):
            return cached[1]
    latest = _fetch_latest(cli, cask)
    with _lock:
        _latest[cli] = (time.monotonic(), latest)
    return latest


def clear_update_cache() -> None:
    """Forget the newest versions, so the next read checks again."""
    with _lock:
        _latest.clear()


def read_cli_updates(settings: Settings) -> dict[CliProvider, dict[str, Any] | None]:
    """Compare each installed CLI with its newest version.

    Args:
        settings: Settings with the ``*_bin`` overrides.

    Returns:
        For each CLI, ``{current, latest}`` when a newer version exists,
        else ``None``. A missing CLI, an unknown version or a failed check
        gives ``None``.
    """
    statuses = {status.id: status for status in probe_clis(settings)}
    installed = {cli: status for cli, status in statuses.items() if status.path and status.version}
    with ThreadPoolExecutor(max_workers=max(1, len(installed))) as pool:
        futures = {
            cli: pool.submit(_cached_latest, cli, cli == "antigravity" and _agy_cask(status.path))
            for cli, status in installed.items()
        }
    updates: dict[CliProvider, dict[str, Any] | None] = dict.fromkeys(statuses)
    for cli, future in futures.items():
        current = installed[cli].version
        latest = future.result()
        current_tuple = _version_tuple(current or "")
        latest_tuple = _version_tuple(latest or "")
        if current_tuple is not None and latest_tuple is not None and latest_tuple > current_tuple:
            updates[cli] = {"current": current, "latest": latest}
    return updates


def _update_command(cli: CliProvider, settings: Settings) -> list[str] | None:
    """Return the fixed command that updates the CLI.

    Args:
        cli: The CLI to update.
        settings: Settings with the ``*_bin`` overrides.

    Returns:
        The command, or ``None`` when the CLI or Homebrew is missing.
    """
    path = shutil.which(cli_binary(cli, settings))
    if path is None:
        return None
    if cli == "antigravity" and _agy_cask(path):
        brew = shutil.which("brew") or next(
            (candidate for candidate in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew") if Path(candidate).exists()),
            None,
        )
        return [brew, "upgrade", "--cask", _AGY_CASK_NAME] if brew else None
    return [path, "update"]


def _head_size(url: str) -> int | None:
    """Return the size that a download URL reports.

    Args:
        url: The file to download.

    Returns:
        Its ``Content-Length`` after redirects, or ``None`` when it is unknown.
    """
    try:
        response = httpx.head(url, follow_redirects=True, timeout=_FETCH_SECONDS)
        response.raise_for_status()
        size = int(response.headers.get("content-length", ""))
    except (httpx.HTTPError, ValueError):
        return None
    return size if size > 0 else None


def _download_size(cli: CliProvider, command: list[str]) -> int | None:
    """Return how many bytes the CLI's updater downloads, when a release says so.

    Args:
        cli: The CLI to update.
        command: The update command from :func:`_update_command`.

    Returns:
        The size of the new release's download, or ``None`` when no release
        file gives it. Only macOS installs are known; for agy, only Apple silicon.
    """
    if sys.platform != "darwin":
        return None
    arm = platform.machine() == "arm64"
    latest = _cached_latest(cli, command[1:2] == ["upgrade"])
    if latest is None:
        return None
    try:
        if cli == "claude":
            response = httpx.get(f"{_CLAUDE_DOWNLOADS}/{latest}/manifest.json", timeout=_FETCH_SECONDS)
            response.raise_for_status()
            size = response.json()["platforms"]["darwin-arm64" if arm else "darwin-x64"]["size"]
            return size if isinstance(size, int) and size > 0 else None
        if cli == "codex":
            if "/.codex/packages/standalone/" not in os.path.realpath(command[0]):
                return None
            target = "aarch64-apple-darwin" if arm else "x86_64-apple-darwin"
            return _head_size(f"{_CODEX_RELEASES}/rust-v{latest}/codex-package-{target}.tar.gz")
        if command[1:2] == ["upgrade"] and arm:
            # The cask's main URL is the Apple silicon file.
            response = httpx.get(_AGY_CASK, timeout=_FETCH_SECONDS)
            response.raise_for_status()
            url = response.json()["url"]
            return _head_size(url) if isinstance(url, str) else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
    return None


def _process_tree(root: int) -> set[int]:
    """Return ``root`` and every process below it.

    Args:
        root: The updater's process id.

    Returns:
        The process ids. Only ``root`` when ``ps`` fails.
    """
    try:
        listing = subprocess.run(
            ["/bin/ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {root}
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    tree, queue = {root}, [root]
    while queue:
        for child in children.get(queue.pop(), []):
            if child not in tree:
                tree.add(child)
                queue.append(child)
    return tree


def _nettop_bytes(line: str) -> tuple[int, int] | None:
    """Read one ``nettop -P -x -J bytes_in`` line.

    Args:
        line: For example ``21:17:10.196379,curl.29064,10185066,``.

    Returns:
        ``(pid, bytes received so far)``, or ``None`` for a header or another line.
    """
    parts = line.strip().split(",")
    if len(parts) < 3:
        return None
    pid = parts[1].rpartition(".")[2]
    if not pid.isdigit() or not parts[2].isdigit():
        return None
    return int(pid), int(parts[2])


def _count_bytes(job: dict[str, Any], root: int, done: threading.Event) -> None:
    """Keep ``job["bytes"]`` at the bytes that the updater's processes received.

    The updaters print no progress when no terminal is attached, so the count
    comes from ``nettop``. It needs no admin rights. It writes to a pipe only
    when its buffer fills, so it gets a pseudo-terminal. The updater can start
    ``curl`` children, so the count covers the whole process tree.

    Args:
        job: The update's progress record.
        root: The updater's process id.
        done: Set when the updater exits.
    """
    nettop = shutil.which("nettop") or ("/usr/bin/nettop" if Path("/usr/bin/nettop").exists() else None)
    if nettop is None:
        return
    reader, writer = pty.openpty()
    try:
        watcher = subprocess.Popen(
            [nettop, "-P", "-x", "-J", "bytes_in", "-L", "0", "-s", "1"],
            stdin=subprocess.DEVNULL,
            stdout=writer,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        os.close(reader)
        os.close(writer)
        return
    os.close(writer)
    received: dict[int, int] = {}
    tree, tree_read_at, pending = {root}, 0.0, b""
    with _lock:
        job["bytes"] = 0
    try:
        while not done.is_set():
            if not select.select([reader], [], [], 0.5)[0]:
                continue
            try:
                chunk = os.read(reader, 65536)
            except OSError:
                break
            if not chunk:
                break
            *lines, pending = (pending + chunk).split(b"\n")
            if time.monotonic() - tree_read_at >= 1.0:
                tree, tree_read_at = tree | _process_tree(root), time.monotonic()
            for line in lines:
                found = _nettop_bytes(line.decode("utf-8", "replace"))
                if found is not None and found[0] in tree:
                    received[found[0]] = max(received.get(found[0], 0), found[1])
            with _lock:
                job["bytes"] = sum(received.values())
    finally:
        watcher.kill()
        watcher.wait()
        os.close(reader)


def _run_update(cli: CliProvider, command: list[str], job: dict[str, Any]) -> None:
    """Run the updater, count its download, and record how it ended.

    Args:
        cli: The CLI to update.
        command: The update command.
        job: The update's progress record.
    """
    ok = False
    try:
        size = _download_size(cli, command)
        with _lock:
            job["total"] = size
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),
            env=cli_env(),
            # Its own process group, so a timeout also stops the updater's
            # children (brew's download, the curl of ``claude update``).
            start_new_session=True,
        )
        done = threading.Event()
        counter = threading.Thread(target=_count_bytes, args=(job, process.pid, done), daemon=True)
        counter.start()
        try:
            ok = process.wait(timeout=_UPDATE_SECONDS) == 0
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        finally:
            done.set()
            counter.join(timeout=5)
    except (OSError, subprocess.SubprocessError):
        ok = False
    finally:
        # The next read must see the new version, or the failed one again.
        clear_probe_cache()
        clear_listed_cache()
        clear_update_cache()
        with _lock:
            job["status"] = "updated" if ok else "error"


def start_update(cli: CliProvider, settings: Settings) -> dict[str, Any]:
    """Start the CLI's own updater in the background.

    Args:
        cli: The CLI to update.
        settings: Settings with the ``*_bin`` overrides.

    Returns:
        The update's progress, as :func:`read_update` gives it. A call while
        an update of that CLI runs starts nothing and returns that update.
        A missing CLI or Homebrew gives ``error``.
    """
    command = _update_command(cli, settings)
    with _lock:
        running = _jobs.get(cli)
        if running is not None and running["status"] == "running":
            return dict(running)
        job: dict[str, Any] = {"status": "running" if command else "error", "bytes": None, "total": None}
        _jobs[cli] = job
        snapshot = dict(job)
    if command is not None:
        threading.Thread(target=_run_update, args=(cli, command, job), daemon=True).start()
    return snapshot


def read_update(cli: CliProvider) -> dict[str, Any]:
    """Return the progress of the CLI's last update.

    Args:
        cli: The CLI.

    Returns:
        ``{status, bytes, total}``. ``status`` is ``idle`` (no update since
        the app started), ``running``, ``updated`` or ``error``. ``bytes`` is
        what the updater downloaded so far, ``None`` when it cannot be
        counted. ``total`` is the release's download size, ``None`` when no
        release file gives it.
    """
    with _lock:
        job = _jobs.get(cli)
        return dict(job) if job is not None else {"status": "idle", "bytes": None, "total": None}
