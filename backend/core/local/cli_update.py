"""Find a newer version of each host CLI, and install it when the user asks.

The host CLIs are the chat providers of :data:`.chat_providers.registry.PROVIDERS`.
The real path of a CLI's binary tells who installed it, and only that owner
updates it: Homebrew, npm, or the vendor's own update command. The newest
version comes from the place that this owner installs from, so the app never
offers a version that the update cannot give. An install with another owner
gets no update button: the app shows the exact command when it knows it, and
no command when it does not.

Agents of the public ACP registry are different: Skynet itself installs them,
one folder per version, so their update is that install.

A failed check gives ``unknown``, never "up to date". The app names only the
provider; every command here is a fixed argument list.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import functools
import json
import logging
import os
import platform
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ..async_tasks import log_failure
from ..platform_compat import IS_WINDOWS, pty
from . import cli_accounts, cli_busy, cli_compat, cli_settings, wsl_engine
from .chat_providers import acp_registry, kept_clis, registry
from .claude_code import find_cli, search_path
from .cli_probe import cli_env, cli_folder_env, probe_env
from .t3.accounts import engine_account
from .t3.client import T3DisconnectedError, T3EngineError, T3NotFoundError, T3UnsupportedError
from .t3.engine import get_engine

_CLAUDE_DOWNLOADS = "https://downloads.claude.ai/claude-code-releases"
_CODEX_RELEASES = "https://github.com/openai/codex/releases/download"
_NPM_LATEST = "https://registry.npmjs.org/{name}/latest"
_BREW_API = "https://formulae.brew.sh/api/{kind}/{name}.json"

_FETCH_SECONDS = 4.0
_VERSION_SECONDS = 15.0
_ACP_INDEX_SECONDS = 8.0
# Releases come out a few times a day at most; a failed check retries sooner.
_CACHE_SECONDS = 6 * 3600.0
_FAILED_CACHE_SECONDS = 300.0
_UPDATE_SECONDS = 600.0
_POLL_SECONDS = 1.0
_STOP_SECONDS = 3.0
_REASON_CHARS = 300
_NOT_ON_WINDOWS = "CLI updates from the app are not available on Windows yet."

# A version read must not start the CLI's own background update.
_VERSION_ENV = {
    "DISABLE_AUTOUPDATER": "1",
    "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
    "MUSE_NO_AUTO_UPDATE": "1",
    "FX_AUTO_UPGRADE": "0",
    "PI_SKIP_VERSION_CHECK": "1",
}

_VERSION = re.compile(r"(\d+(?:\.\d+){2,3})(-[0-9A-Za-z.]+)?")
_BREW_PATH = re.compile(r"^(?P<prefix>.*)/(?P<kind>Caskroom|Cellar)/(?P<name>[^/]+)/")
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-_])")
_SECRETS = (
    (re.compile(r"(?<=://)[^/\s@]+@"), "***@"),
    (re.compile(r"(?i)\bbearer\s+\S+"), "Bearer ***"),
    (re.compile(r"(?i)([\w-]*(?:token|secret|password|authorization|api[_-]?key|_auth)[\"']?\s*[:=]\s*)\S+"), r"\1***"),
    (re.compile(r"\b(?:sk|gh[a-z]|github_pat|npm|xox[a-z])[-_][A-Za-z0-9_-]{8,}"), "***"),
)


@dataclass(frozen=True)
class _Cli:
    """How one built-in CLI installs and updates.

    ``vendor_paths`` are parts of the real path that the vendor's installer
    gives; ``source`` and ``source_key`` are where the vendor's updater finds
    the newest version (no key: the answer is plain text).
    """

    vendor_paths: tuple[str, ...]
    vendor_args: tuple[str, ...]
    source: str
    source_key: str | None = "version"
    npm: tuple[str, ...] = ()
    npm_flags: tuple[str, ...] = ()
    casks: tuple[str, ...] = ()
    formulas: tuple[str, ...] = ()


_CLIS: dict[str, _Cli] = {
    "claude-code": _Cli(
        vendor_paths=("/.local/share/claude/versions/",),
        vendor_args=("update",),
        source=f"{_CLAUDE_DOWNLOADS}/{{channel}}",
        source_key=None,
        npm=("@anthropic-ai/claude-code",),
        casks=("claude-code", "claude-code@latest"),
    ),
    "codex-cli": _Cli(
        vendor_paths=("/.codex/packages/standalone/",),
        vendor_args=("update",),
        source=_NPM_LATEST.format(name="@openai/codex"),
        npm=("@openai/codex",),
        casks=("codex",),
    ),
    "antigravity": _Cli(
        vendor_paths=("/.local/bin/agy",),
        vendor_args=("update",),
        source="https://storage.googleapis.com/antigravity-public/antigravity-cli/latest",
        source_key=None,
        casks=("antigravity-cli",),
    ),
    "kiro": _Cli(
        vendor_paths=("/.local/bin/kiro-cli", "/usr/local/bin/kiro-cli", "/Applications/Kiro CLI.app/"),
        vendor_args=("update",),
        source="https://prod.download.cli.kiro.dev/stable/latest/manifest.json",
        casks=("kiro-cli",),
    ),
    "copilot": _Cli(
        vendor_paths=("/.local/bin/copilot", "/usr/local/bin/copilot"),
        vendor_args=("update",),
        source="https://api.github.com/repos/github/copilot-cli/releases/latest",
        source_key="tag_name",
        npm=("@github/copilot",),
        casks=("copilot-cli",),
    ),
    "opencode": _Cli(
        vendor_paths=("/.opencode/bin/",),
        vendor_args=("upgrade",),
        source="https://opencode.ai/update/api/latest/cli/npm",
        npm=("@opencode/cli", "opencode-ai"),
        formulas=("opencode",),
    ),
    "pi": _Cli(
        vendor_paths=("/.pi/agent/bin/pi", "/.pi/agent/install/releases/"),
        vendor_args=("update", "--self"),
        source="https://pi.dev/api/latest-version",
        npm=("@earendil-works/pi-coding-agent",),
        # The vendor's own npm install uses it.
        npm_flags=("--ignore-scripts",),
        formulas=("pi-coding-agent",),
    ),
    "muse": _Cli(
        vendor_paths=("/muse",),
        # The launcher has no update command: MUSE_LAUNCHER_INSTALL makes it update and exit.
        vendor_args=(),
        source="https://api.meta.ai/muse-code/channels/muse-stable",
    ),
    "fx": _Cli(
        vendor_paths=("/.local/bin/fx",),
        vendor_args=("upgrade",),
        source="https://releases.fx.sh/latest.txt",
        source_key=None,
    ),
}


@dataclass(frozen=True)
class _Plan:
    """The owner of one install: where its newest version is and how it updates."""

    source: str
    source_key: str | None
    argv: tuple[str, ...] | None = None
    manual: str | None = None
    env: dict[str, str] = field(default_factory=dict)


_latest: dict[str, tuple[float, str | None]] = {}
_jobs: dict[str, dict[str, Any]] = {}
# The version that each CLI last gave, so that the start of a chat turn waits for no CLI.
_seen: dict[str, str | None] = {}
_tasks: set[asyncio.Task[None]] = set()
_groups: set[int] = set()
_watchers: set[subprocess.Popen[bytes]] = set()


def _parse(text: str) -> str | None:
    """Return the first version in a text.

    Args:
        text: For example ``codex-cli 0.180.0`` or ``v0.0.21``.

    Returns:
        The version with its suffix, or ``None``.
    """
    found = _VERSION.search(text)
    return found.group(0) if found else None


def _order(version: str) -> tuple[tuple[int, ...], bool, tuple[int, ...]]:
    """Return the sort key of a version from :func:`_parse`.

    Args:
        version: For example ``1.5.4-R11531.1``.

    Returns:
        The numbers, whether it is a full release, and the numbers of the suffix.
    """
    core, _, suffix = version.partition("-")
    return tuple(map(int, core.split("."))), not suffix, tuple(map(int, re.findall(r"\d+", suffix)))


def _claude_channel() -> str:
    """Return the Claude Code release channel that ``claude update`` follows.

    Returns:
        ``stable`` when the ``settings.json`` of Claude Code's config folder asks for it, else ``latest``.
    """
    folder = Path(cli_folder_env("CLAUDE_CONFIG_DIR").get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        document = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "latest"
    channel = document.get("autoUpdatesChannel") if isinstance(document, dict) else None
    return "stable" if channel == "stable" else "latest"


def _official_formula(real: str) -> bool:
    """Tell whether a Homebrew formula install comes from Homebrew's own tap.

    Args:
        real: The real path of the binary, inside the Cellar.

    Returns:
        ``False`` for a third-party tap, whose newest version Homebrew's API does not have.
    """
    keg = re.match(r"^.*/Cellar/[^/]+/[^/]+", real)
    try:
        receipt = json.loads((Path(keg.group(0)) / "INSTALL_RECEIPT.json").read_text(encoding="utf-8")) if keg else {}
        return receipt["source"]["tap"] == "homebrew/core"
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _brew_plan(cli: _Cli, real: str) -> _Plan | None:
    """Plan the update of a Homebrew install.

    Args:
        cli: The CLI.
        real: The real path of its binary.

    Returns:
        The plan, or ``None`` when Homebrew does not own the binary.
    """
    found = _BREW_PATH.match(real)
    if found:
        prefix, name, cask = found["prefix"], found["name"], found["kind"] == "Caskroom"
    elif "/Applications/Kiro CLI.app/" in real:
        # The cask moves the app out of the Caskroom, so only its receipt folder shows the owner.
        prefix = next((p for p in ("/opt/homebrew", "/usr/local") if Path(p, "Caskroom", "kiro-cli").is_dir()), "")
        name, cask = "kiro-cli", True
        if not prefix:
            return None
    else:
        return None
    if name not in (cli.casks if cask else cli.formulas) or not (cask or _official_formula(real)):
        return None
    kind = "cask" if cask else "formula"
    command = ("upgrade", f"--{kind}", name)
    brew = f"{prefix}/bin/brew"
    return _Plan(
        source=_BREW_API.format(kind=kind, name=name),
        source_key="version" if cask else "versions.stable",
        argv=(brew, *command) if os.access(brew, os.X_OK) else None,
        manual=shlex.join(("brew", *command)),
        # Homebrew asks for a confirmation by default, and nobody can answer it here.
        env={"HOMEBREW_NO_ASK": "1"},
    )


def _windows_npm_plan(cli: _Cli, real: str, package: str | None) -> _Plan | None:
    """Plan the update of an npm install on Windows, which has no ``lib`` folder.

    Args:
        cli: The CLI.
        real: The real path of its binary.
        package: The npm package that the path names, if any.

    Returns:
        The plan with only a manual command, or ``None`` when npm does not own the binary.
    """
    if package:
        prefix = real[: real.replace("\\", "/").index(f"/node_modules/{package}/")]
    else:
        # npm puts a ``.cmd`` file on PATH, whose path does not name the package.
        prefix = str(Path(real).parent)
        beside = (name for name in cli.npm if Path(prefix, "node_modules", name).is_dir())
        package = next(beside, None) if real.lower().endswith(".cmd") else None
    if package is None:
        return None
    # A folder name can hold a character such as ``&``, which ends a command in cmd and in PowerShell.
    folder = prefix if re.fullmatch(r"[\w\\/:.~-]+", prefix) else f'"{prefix}"'
    command = ("npm", "install", "-g", *cli.npm_flags, "--prefix", folder, f"{package}@latest")
    return _Plan(_NPM_LATEST.format(name=package), "version", manual=" ".join(command))


def _node_plan(cli: _Cli, real: str) -> _Plan | None:
    """Plan the update of an npm, pnpm or Bun install.

    Args:
        cli: The CLI.
        real: The real path of its binary.

    Returns:
        The plan, or ``None`` when no package manager of Node owns the binary.
    """
    if not cli.npm:
        return None
    native = real
    if IS_WINDOWS:
        real = real.replace("\\", "/")
    package = next((name for name in cli.npm if f"/node_modules/{name}/" in real), None)
    for marker, tool in (("/pnpm/", "pnpm"), ("/.bun/", "bun")):
        # pnpm puts a small script on PATH, whose path does not name the package.
        name = package or (cli.npm[0] if len(cli.npm) == 1 else None)
        if marker in real and name:
            return _Plan(_NPM_LATEST.format(name=name), "version", manual=f"{tool} add -g {name}@latest")
    if IS_WINDOWS:
        return _windows_npm_plan(cli, native, package)
    prefix = real.partition(f"/lib/node_modules/{package}/")[0]
    if package is None or prefix == real:
        return None
    command = ("install", "-g", *cli.npm_flags)
    own = f"{prefix}/bin/npm"
    npm = own if os.access(own, os.X_OK) else find_cli("npm")
    writable = os.access(f"{prefix}/lib/node_modules", os.W_OK)
    return _Plan(
        source=_NPM_LATEST.format(name=package),
        source_key="version",
        argv=(npm, *command, "--prefix", prefix, f"{package}@latest") if npm and writable else None,
        manual=shlex.join(("npm", *command, "--prefix", prefix, f"{package}@latest")),
    )


def _muse_launcher(real: str) -> bool:
    """Tell whether ``muse`` is the vendor's launcher script, which updates the real binary.

    Args:
        real: The real path of ``muse``.

    Returns:
        Whether the launcher has its version file and knows the install variable.
    """
    try:
        script = Path(real).read_bytes()[:200_000]
    except OSError:
        return False
    return b"MUSE_LAUNCHER_INSTALL" in script and Path(real).with_name(".muse-version").is_file()


def _plan(provider_id: str, path: str) -> _Plan:
    """Find the owner of a CLI's install from the real path of its binary.

    Args:
        provider_id: The built-in provider.
        path: The binary that the chat runs.

    Returns:
        The plan. With neither ``argv`` nor ``manual``, the owner is not known.
    """
    cli = _CLIS[provider_id]
    real = os.path.realpath(path)
    # A package that Homebrew owns under another name or tap has no other owner, also when npm files are in it.
    in_brew = _BREW_PATH.match(real) is not None
    owned = _brew_plan(cli, real) or (None if in_brew else _node_plan(cli, real))
    if owned is not None:
        return owned
    source = cli.source.format(channel=_claude_channel())
    vendor = not in_brew and any(part in real for part in cli.vendor_paths)
    env: dict[str, str] = {}
    if provider_id == "muse":
        vendor = vendor and _muse_launcher(real)
        env = {"MUSE_LAUNCHER_INSTALL": "1", "MUSE_LOGIN": "0"}
    return _Plan(source, cli.source_key, argv=(path, *cli.vendor_args) if vendor else None, env=env)


def _fetch_latest(source: str, key: str | None) -> str | None:
    """Ask a release source for its newest version.

    Args:
        source: The URL.
        key: The dotted path of the version in the JSON answer, or ``None`` for plain text.

    Returns:
        The version, or ``None`` when the check fails.
    """
    try:
        response = httpx.get(source, timeout=_FETCH_SECONDS, follow_redirects=True)
        response.raise_for_status()
        value: Any = response.text if key is None else response.json()
        for part in key.split(".") if key else ():
            value = value[part]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
    return _parse(str(value).strip())


def _cached_latest(source: str, key: str | None) -> str | None:
    """Return a source's newest version, from the cache while it is fresh.

    Args:
        source: The URL.
        key: See :func:`_fetch_latest`.

    Returns:
        The version, or ``None`` when the check failed.
    """
    cached = _latest.get(source)
    if cached and time.monotonic() - cached[0] < (_CACHE_SECONDS if cached[1] else _FAILED_CACHE_SECONDS):
        return cached[1]
    latest = _fetch_latest(source, key)
    _latest[source] = (time.monotonic(), latest)
    return latest


def _child_env(provider_id: str, path: str, extra: dict[str, str]) -> dict[str, str]:
    """Build the environment of a version read or an update, with no key of Skynet and no value of the password manager.

    Neither signs in, so neither needs such a value. A variable whose value is in the CLI's settings is there.

    Args:
        provider_id: The provider.
        path: The command; its folder comes first on PATH, so npm finds its own Node.
        extra: More variables.

    Returns:
        The environment.
    """
    return {
        **(cli_accounts.windows_env() if IS_WINDOWS else {}),
        **cli_env(),
        **cli_settings.plain_env(provider_id),
        "PATH": os.pathsep.join([str(Path(path).parent), search_path()]),
        **extra,
    }


def _installed_version(provider_id: str, path: str) -> str | None:
    """Read the version of the installed CLI.

    Args:
        provider_id: The built-in provider.
        path: Its binary.

    Returns:
        The version, or ``None`` when it cannot be read or is a development build.
    """
    if provider_id == "muse":
        # The launcher can start an update on any call; it keeps the version in this file.
        with contextlib.suppress(OSError):
            return _parse(Path(os.path.realpath(path)).with_name(".muse-version").read_text(encoding="utf-8"))
    argv, env = [path, "--version"], _child_env(provider_id, path, _VERSION_ENV)
    try:
        if IS_WINDOWS:
            result = cli_accounts.run_on_windows(argv, env, _VERSION_SECONDS, subprocess.PIPE)
        else:
            result = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=_VERSION_SECONDS,
                env=env,
                stdin=subprocess.DEVNULL,
                check=False,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    # fx's development channel has its own newest version, which the stable source does not give.
    if result.returncode != 0 or "[dev]" in result.stdout:
        return None
    return _parse(result.stdout)


async def _engine_versions() -> dict[str, str]:
    """Ask the chat engine for the newest version of each CLI. It knows the release channel of the install.

    Returns:
        The versions by the engine's account id. Empty when the engine cannot tell.
    """
    try:
        rows = await get_engine().client().call("providers", "list")
    except T3EngineError:
        return {}
    return {row["account"]: version for row in rows if (version := _parse(row.get("latestVersion") or ""))}


def _status(provider_id: str, current: str | None, latest: str | None) -> str:
    """Compare an installed version with the newest one.

    Args:
        provider_id: The provider.
        current: The installed version.
        latest: The newest version.

    Returns:
        The ``status`` of :func:`read_updates`.
    """
    if current is None or latest is None:
        return "unknown"
    if cli_compat.blocks_update(provider_id, latest):
        return "current"
    return "available" if _order(latest) > _order(current) else "current"


async def _linux_rows() -> dict[str, dict[str, Any]]:
    """Read the built-in CLIs of the Linux system from the chat engine in WSL.

    Returns:
        The engine's row of each installed CLI, by provider id. Empty when the engine does not answer.
    """
    try:
        rows = await get_engine().client().call("providers", "list")
    except T3EngineError:
        return {}
    installed = {row["account"]: row for row in rows if row["installed"]}
    return {
        provider_id: installed[engine_account(provider_id)]
        for provider_id in _CLIS
        if engine_account(provider_id) in installed
    }


def _linux_version(row: Mapping[str, Any] | None) -> str | None:
    """Return the installed version of a CLI of the Linux system.

    Args:
        row: The engine's row, or ``None`` when the CLI is not installed.

    Returns:
        The version, or ``None`` when it is not known.
    """
    return _parse(row["installedVersion"] or "") if row else None


def _check_linux(provider_id: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """Compare one CLI of the Linux system with the newest version that the chat engine knows.

    Args:
        provider_id: The provider.
        row: The engine's row.

    Returns:
        One entry of :func:`read_updates`.
    """
    current, latest = _linux_version(row), _parse(row["latestVersion"] or "")
    return {
        "id": provider_id,
        "current": current,
        "latest": latest,
        "status": _status(provider_id, current, latest),
        "automatic": row["canUpdate"],
        "manual": None if row["canUpdate"] else row["updateCommand"],
        "compatibility": cli_compat.problem(provider_id, current),
    }


def _check(provider_id: str, binary: str, told: str | None) -> dict[str, Any] | None:
    """Compare one built-in CLI with its newest version.

    Args:
        provider_id: The provider.
        binary: The name of its binary.
        told: The newest version that the chat engine knows, or ``None`` to ask the release source.

    Returns:
        One entry of :func:`read_updates`, or ``None`` when the CLI is not installed.
    """
    path = find_cli(binary)
    if path is None:
        return None
    plan = _plan(provider_id, path)
    current = _installed_version(provider_id, path)
    _seen[provider_id] = current
    latest = told or _cached_latest(plan.source, plan.source_key)
    automatic = plan.argv is not None and not IS_WINDOWS
    return {
        "id": provider_id,
        "current": current,
        "latest": latest,
        "status": _status(provider_id, current, latest),
        "automatic": automatic,
        "manual": None if automatic else plan.manual,
        "compatibility": cli_compat.problem(provider_id, current),
    }


def read_versions() -> None:
    """Read the version of each installed CLI once, for :func:`broken_problem`."""
    for provider_id in _CLIS:
        factory = registry.PROVIDERS.get(provider_id)
        path = find_cli(factory.binary) if factory is not None else None
        if path is not None:
            _seen[provider_id] = _installed_version(provider_id, path)


def broken_problem(provider_id: str) -> str | None:
    """Say why the installed version of a CLI cannot work.

    It starts the CLI only when the last known version is broken, because the user can have updated it since then.

    Args:
        provider_id: The chat provider.

    Returns:
        The message for the user, or ``None`` when the version works or is not known.
    """
    factory = registry.PROVIDERS.get(provider_id)
    known = cli_compat.problem(provider_id, _seen.get(provider_id))
    if factory is None or known is None or known["status"] != cli_compat.BROKEN:
        return None
    path = find_cli(factory.binary)
    version = _installed_version(provider_id, path) if path else None
    _seen[provider_id] = version
    known = cli_compat.problem(provider_id, version)
    if known is None or known["status"] != cli_compat.BROKEN:
        return None
    return (
        f"{factory.label} {version} does not work with this version of Skynet. "
        f"Update {factory.label} to {known['recommended']} or later, then try again."
    )


def _acp_agents() -> dict[str, acp_registry.RegistryProviderFactory]:
    """Return the ACP registry agents that Skynet installed.

    Returns:
        The factories by provider id.
    """
    return {
        provider_id: factory
        for provider_id, factory in registry.PROVIDERS.items()
        if isinstance(factory, acp_registry.RegistryProviderFactory) and factory.installed_any_version()
    }


def _newest_installed(versions: set[str]) -> str | None:
    """Return the newest of an agent's installed versions.

    Args:
        versions: The versions.

    Returns:
        The newest one, or ``None`` when no version can be read.
    """
    readable = {version: parsed for version in versions if (parsed := _parse(version))}
    return max(readable, key=lambda version: _order(readable[version]), default=None)


def _check_acp(factory: acp_registry.RegistryProviderFactory) -> dict[str, Any]:
    """Compare one installed ACP agent with the registry index.

    Args:
        factory: The agent.

    Returns:
        One entry of :func:`read_updates`. ``current`` is known also when the index is old.
    """
    agent = factory.agent()
    latest = agent["version"] if agent and factory.index_is_fresh() else None
    installed = factory.installed()
    status = "unknown" if latest is None else "current" if installed else "available"
    return {
        "id": factory.provider_id,
        "current": agent["version"] if agent and installed else _newest_installed(factory.installed_versions()),
        "latest": latest,
        "status": status,
        "automatic": not IS_WINDOWS,
        "manual": None,
        "compatibility": None,
    }


async def read_updates() -> list[dict[str, Any]]:
    """Compare every installed host CLI with its newest version.

    Returns:
        ``{id, current, latest, status, automatic, manual, compatibility}`` for each installed CLI.
        ``status`` is ``available``, ``current``, or ``unknown`` when a version could not be
        read. A newest version that is known to be broken or unsupported is never ``available``.
        ``compatibility`` is the answer of :func:`.cli_compat.problem` for the installed version. ``automatic`` tells whether :func:`start_update` can update it; ``manual`` is
        the command to show when it cannot, or ``None`` when the install's owner is not known.
        On Windows, an ACP agent with a newer version has no entry: Skynet installed it, so
        the user has no way to update it.
        With the engine in WSL, the entries are the CLIs of the Linux system, as the engine reports them.
    """
    if wsl_engine.is_on():
        return [_check_linux(provider_id, row) for provider_id, row in (await _linux_rows()).items()]
    told = await _engine_versions()
    checks = [
        asyncio.to_thread(
            _check, provider_id, registry.PROVIDERS[provider_id].binary, told.get(engine_account(provider_id))
        )
        for provider_id in _CLIS
        if provider_id in registry.PROVIDERS
    ]
    agents = await asyncio.to_thread(_acp_agents)

    async def check_agents() -> list[dict[str, Any]]:
        """Refresh the registry index, then compare the installed agents.

        Returns:
            Their entries.
        """
        if not agents:
            return []
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_ACP_INDEX_SECONDS):
                await acp_registry.refresh_providers()
        entries = await asyncio.to_thread(lambda: [_check_acp(factory) for factory in agents.values()])
        return [entry for entry in entries if not IS_WINDOWS or entry["status"] != "available"]

    found, acp = await asyncio.gather(asyncio.gather(*checks), check_agents())
    return [*(entry for entry in found if entry is not None), *acp]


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


def _download_size(provider_id: str, plan: _Plan) -> int | None:
    """Return how many bytes the update downloads, when a release says so.

    Args:
        provider_id: The provider.
        plan: Its update.

    Returns:
        The size, or ``None`` when no release file gives it; the app then shows no percent.
    """
    if sys.platform != "darwin" or plan.argv is None:
        return None
    arm = platform.machine() == "arm64"
    latest = _cached_latest(plan.source, plan.source_key)
    try:
        if plan.argv[1:3] == ("upgrade", "--cask") and arm:
            # The cask's main URL is the Apple silicon file.
            response = httpx.get(plan.source, timeout=_FETCH_SECONDS)
            response.raise_for_status()
            return _head_size(str(response.json()["url"]))
        if plan.argv[1:] != ("update",) or latest is None:
            return None
        if provider_id == "claude-code":
            response = httpx.get(f"{_CLAUDE_DOWNLOADS}/{latest}/manifest.json", timeout=_FETCH_SECONDS)
            response.raise_for_status()
            size = response.json()["platforms"]["darwin-arm64" if arm else "darwin-x64"]["size"]
            return size if isinstance(size, int) and size > 0 else None
        if provider_id == "codex-cli":
            target = "aarch64-apple-darwin" if arm else "x86_64-apple-darwin"
            return _head_size(f"{_CODEX_RELEASES}/rust-v{latest}/codex-package-{target}.tar.gz")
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
    nettop = shutil.which("nettop", path="/usr/bin")
    if nettop is None:
        return
    reader, writer = pty.openpty()
    try:
        watcher = subprocess.Popen(
            [nettop, "-P", "-x", "-J", "bytes_in", "-L", "0", "-s", "1"],
            stdin=subprocess.DEVNULL,
            stdout=writer,
            stderr=subprocess.DEVNULL,
            env=probe_env(),
        )
    except OSError:
        os.close(reader)
        return
    finally:
        os.close(writer)
    _watchers.add(watcher)
    received: dict[int, int] = {}
    tree, tree_read_at, pending = {root}, 0.0, b""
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
            job["bytes"] = sum(received.values())
    finally:
        watcher.kill()
        watcher.wait()
        _watchers.discard(watcher)
        os.close(reader)


def _reason(output: str) -> str | None:
    """Return the end of an updater's output for the user, without secrets.

    Args:
        output: What the updater printed.

    Returns:
        Its last lines, or ``None`` when it printed nothing.
    """
    text = _ANSI.sub("", output).replace("\r", "\n")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    reason = " ".join([line for line in lines if line][-3:])
    for pattern, replacement in _SECRETS:
        reason = pattern.sub(replacement, reason)
    reason = "".join(char for char in reason.replace(str(Path.home()), "~") if char.isprintable())
    return reason[-_REASON_CHARS:].strip() or None


def _signal_group(group: int, sig: int) -> bool:
    """Send a signal to a process group.

    Args:
        group: The group id.
        sig: The signal; ``0`` only checks.

    Returns:
        Whether the group still has a process.
    """
    try:
        os.killpg(group, sig)
    except (ProcessLookupError, PermissionError):
        # macOS answers EPERM for a group that has only zombies left.
        return False
    return True


def _stop_group(group: int) -> None:
    """End every process of an updater's group, first with TERM, then with KILL.

    Args:
        group: The group id.
    """
    if not _signal_group(group, signal.SIGTERM):
        return
    ends_at = time.monotonic() + _STOP_SECONDS
    while time.monotonic() < ends_at:
        if not _signal_group(group, 0):
            return
        time.sleep(0.05)
    _signal_group(group, signal.SIGKILL)


def stop_updates() -> None:
    """End every running updater, because the app closes."""
    for watcher in list(_watchers):
        watcher.kill()
    for group in list(_groups):
        _stop_group(group)


atexit.register(stop_updates)


async def _run_command(
    provider_id: str, plan: _Plan, argv: tuple[str, ...], job: dict[str, Any]
) -> tuple[int | None, str]:
    """Run an updater in its own process group, and count its download.

    Args:
        provider_id: The provider.
        plan: Its update.
        argv: The plan's command.
        job: The update's progress record.

    Returns:
        The exit code, or ``None`` after the time limit, and the end of its output.
    """

    async def read_total() -> None:
        """Store the download's size while the updater already runs."""
        job["total"] = await asyncio.to_thread(_download_size, provider_id, plan)

    with tempfile.TemporaryFile() as output:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            cwd=tempfile.gettempdir(),
            env=_child_env(provider_id, argv[0], plan.env),
            start_new_session=True,
        )
        _groups.add(process.pid)
        done = threading.Event()
        threading.Thread(target=_count_bytes, args=(job, process.pid, done), daemon=True).start()
        total = asyncio.create_task(read_total())
        # The update goes on without the size.
        total.add_done_callback(functools.partial(log_failure, level=logging.WARNING))
        code: int | None = None
        try:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_UPDATE_SECONDS):
                    code = await process.wait()
        finally:
            done.set()
            total.cancel()
            # Also after a normal end: a helper that the updater left must not outlive it.
            await asyncio.to_thread(_stop_group, process.pid)
            await process.wait()
            _groups.discard(process.pid)
        output.seek(max(0, output.seek(0, os.SEEK_END) - 4096))
        return code, output.read().decode("utf-8", "replace")


async def _engine_update(provider_id: str) -> tuple[str, str] | None:
    """Let the chat engine update a CLI, so the update cannot replace the binary under one of its chats.

    Args:
        provider_id: The provider.

    Returns:
        The engine's final status (``updated``, ``unchanged``, ``busy``, ``failed`` or ``timeout``) and its message.
        ``None`` when the engine does not run or cannot update this install, and nothing was started.
    """
    try:
        client = get_engine().client()
    except T3DisconnectedError:
        return None
    account = engine_account(provider_id)
    try:
        async with asyncio.timeout(_UPDATE_SECONDS):
            state = await client.call("providers", "startUpdate", account)
            while state["status"] == "running":
                await asyncio.sleep(_POLL_SECONDS)
                state = await client.call("providers", "updateState", account)
    except TimeoutError:
        return "timeout", ""
    except (T3UnsupportedError, T3NotFoundError):
        return None
    except T3EngineError as exc:
        # The engine may already update the CLI, so a second updater must not start.
        return "failed", exc.message
    return state["status"], state["message"] or ""


async def _update_linux_cli(provider_id: str) -> dict[str, Any]:
    """Let the chat engine in WSL update a CLI of the Linux system. Nothing changes in Windows.

    Args:
        provider_id: The provider.

    Returns:
        The final ``status``, ``version`` and ``reason``.
    """
    ended, output = await _engine_update(provider_id) or ("failed", "")
    if ended == "busy":
        return {"status": "busy"}
    version = _linux_version((await _linux_rows()).get(provider_id))
    status = "error" if ended == "failed" else ended
    return {"status": status, "version": version, "reason": None if ended == "updated" else _reason(output)}


async def _update_cli(provider_id: str, job: dict[str, Any]) -> dict[str, Any]:
    """Update a built-in CLI, then read its version again.

    Args:
        provider_id: The provider.
        job: The update's progress record.

    Returns:
        The final ``status``, ``version`` and ``reason``.
    """
    binary = registry.PROVIDERS[provider_id].binary
    path = await asyncio.to_thread(find_cli, binary)
    plan = await asyncio.to_thread(_plan, provider_id, path) if path else None
    if path is None or plan is None or plan.argv is None:
        return {"status": "error"}
    before = await asyncio.to_thread(_installed_version, provider_id, path)
    code: int | None
    by_engine = await _engine_update(provider_id)
    if by_engine is None:
        code, output = await _run_command(provider_id, plan, plan.argv, job)
    else:
        ended, output = by_engine
        if ended == "busy":
            return {"status": "busy"}
        code = None if ended == "timeout" else int(ended == "failed")
    path = await asyncio.to_thread(find_cli, binary)
    after = await asyncio.to_thread(_installed_version, provider_id, path) if path else None
    if after != before:
        # A kept or spare process still runs the old binary, on every account.
        await kept_clis.retire_provider(provider_id)
    _seen[provider_id] = after
    if code is None:
        return {"status": "timeout", "version": after}
    if code != 0 or after is None:
        return {"status": "error", "version": after, "reason": _reason(output)}
    latest = await asyncio.to_thread(_cached_latest, plan.source, plan.source_key)
    # The CLI's own updater can install the version between the check and the click.
    newest = latest is not None and _order(after) >= _order(latest)
    if after != before or newest:
        return {"status": "updated", "version": after}
    return {"status": "unchanged", "version": after, "reason": _reason(output)}


async def _update_acp(factory: acp_registry.RegistryProviderFactory) -> dict[str, Any]:
    """Install the registry's current version of an ACP agent, for Skynet and for the chat engine.

    Args:
        factory: The agent.

    Returns:
        The final ``status``, ``version`` and ``reason``.
    """
    before = await asyncio.to_thread(factory.installed)
    try:
        async with asyncio.timeout(_UPDATE_SECONDS):
            await factory.install()
    except TimeoutError:
        return {"status": "timeout"}
    except acp_registry.RegistryError as exc:
        return {"status": "error", "reason": _reason(str(exc))}
    agent = factory.agent()
    installed = await asyncio.to_thread(factory.installed)
    if installed and not before:
        # An open chat's agent still runs the old version.
        await kept_clis.retire_provider(factory.provider_id)
    version = agent["version"] if agent else None
    # The chat engine has its own copy of the agent.
    ended, reason = await _engine_update(factory.provider_id) or ("updated", "")
    if ended == "timeout":
        return {"status": "timeout", "version": version}
    if ended == "failed":
        return {"status": "error", "version": version, "reason": _reason(reason)}
    return {"status": "updated" if installed else "unchanged", "version": version}


async def _run_update(provider_id: str, job: dict[str, Any]) -> None:
    """Run one update and record how it ended.

    Args:
        provider_id: The provider; its claim in :mod:`.cli_busy` ends here.
        job: The update's progress record.
    """
    result: dict[str, Any] = {"status": "error"}
    try:
        factory = registry.PROVIDERS[provider_id]
        if wsl_engine.is_on():
            result = await _update_linux_cli(provider_id)
        elif isinstance(factory, acp_registry.RegistryProviderFactory):
            result = await _update_acp(factory)
        else:
            result = await _update_cli(provider_id, job)
    except (OSError, subprocess.SubprocessError) as exc:
        result = {"status": "error", "reason": _reason(str(exc))}
    finally:
        cli_busy.end_update(provider_id)
        job.update(result)


def supports(provider_id: str) -> bool:
    """Tell whether this module knows how a provider updates.

    Args:
        provider_id: The provider id.

    Returns:
        Whether it is a registered host CLI with an update here.
    """
    factory = registry.PROVIDERS.get(provider_id)
    return factory is not None and (provider_id in _CLIS or isinstance(factory, acp_registry.RegistryProviderFactory))


async def start_update(provider_id: str) -> dict[str, Any]:
    """Start one CLI's update in the background.

    Args:
        provider_id: A provider that :func:`supports` knows.

    Returns:
        The progress, as :func:`read_update` gives it. A call while the update runs starts
        nothing and returns that update. ``busy`` when a chat turn or a background task of
        the CLI runs, or a turn that it began by itself waits for its chat.
        On Windows it starts nothing and returns ``error`` with the reason, but the engine in WSL updates
        the CLI of the Linux system.
    """
    job = _jobs.get(provider_id)
    if job is not None and job["status"] == "running":
        return dict(job)
    idle = {"bytes": None, "total": None, "version": None, "reason": None}
    if IS_WINDOWS and not wsl_engine.is_on():
        _jobs[provider_id] = {"status": "error", **idle, "reason": _NOT_ON_WINDOWS}
        return dict(_jobs[provider_id])
    if kept_clis.works(provider_id):
        return {"status": "busy", **idle}
    if not cli_busy.begin_update(provider_id):
        return {"status": "busy", **idle}
    job = {"status": "running", **idle}
    _jobs[provider_id] = job
    # The loop keeps only a weak reference to a task.
    task = asyncio.create_task(_run_update(provider_id, job))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    task.add_done_callback(log_failure)
    return dict(job)


def read_update(provider_id: str) -> dict[str, Any]:
    """Return the progress of a CLI's last update.

    Args:
        provider_id: The provider id.

    Returns:
        ``{status, bytes, total, version, reason}``. ``status`` is ``idle`` (no update since the
        app started), ``running``, ``updated``, ``unchanged`` (the updater ended well, but the
        version is the same), ``timeout`` or ``error``. ``bytes`` and ``total`` are ``None`` when
        they are not known. ``reason`` is the end of the updater's output.
    """
    job = _jobs.get(provider_id)
    if job is None:
        return {"status": "idle", "bytes": None, "total": None, "version": None, "reason": None}
    return dict(job)
