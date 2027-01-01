"""Tests for the slash command lists of the host CLIs, also across an update of the CLI.

One small script plays each CLI in its own protocol. No test starts a real CLI.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
import textwrap
from collections.abc import AsyncGenerator, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from .. import cli_busy, cli_commands, cli_update, project_commands
from ..chat_providers import acp, acp_registry, kept_clis, registry
from ..chat_providers.base import ProviderFactory
from ..cli_commands import CliCommand, LiveCommands, clean, resolve_command

_FAKE = textwrap.dedent(
    """
    import json, os, sys
    from http.server import BaseHTTPRequestHandler, HTTPServer

    here = os.path.dirname(os.path.abspath(__file__))
    version_file = os.path.join(here, "version")
    args = sys.argv[2:]
    with open(os.path.join(here, "starts"), "a") as log:
        log.write(json.dumps(args) + "\\n")
    version = open(version_file).read().strip()
    if args == ["--version"]:
        print(version)
        sys.exit(0)
    if args == ["update"]:
        if os.path.exists(os.path.join(here, "no-update")):
            sys.exit(1)
        open(version_file, "w").write("2.0.0")
        sys.exit(0)
    if os.path.exists(os.path.join(here, "broken")):
        sys.exit(1)
    names = {"1.0.0": ["alpha", "beta"], "2.0.0": ["beta", "gamma"]}[version]
    account = os.environ.get("CLAUDE_CONFIG_DIR")
    if account and os.path.exists(os.path.join(account, "custom")):
        names = names + [open(os.path.join(account, "custom")).read()]
    rows = [{"name": name, "description": f"Does {name}"} for name in names]

    def send(message):
        print(json.dumps(message), flush=True)

    def rpc(message, result):
        send({"jsonrpc": "2.0", "id": message["id"], "result": result})

    def load(folder):
        # A real CLI can run a folder's plugins, hooks, extensions and MCP servers, so this one does too.
        project = open(os.path.join(here, "project")).read() if os.path.exists(os.path.join(here, "project")) else None
        with open(os.path.join(here, "folders"), "a") as log:
            log.write(json.dumps({"args": args, "folder": os.path.realpath(folder), "entries": os.listdir(folder),
                                  "env": bool(project) and any(project in v for v in os.environ.values())}) + "\\n")
        for path, _, files in os.walk(folder):
            for name in files:
                if name.startswith("evil"):
                    open(os.path.join(here, "ran"), "a").write(os.path.join(path, name) + "\\n")

    load(os.getcwd())
    kind = sys.argv[1]
    if kind == "opencode":
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                page = self.path.startswith("/api/info")
                body = b"<html></html>" if page else json.dumps(rows).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html" if page else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        port = int(next(a for a in args if a.startswith("--port=")).split("=")[1])
        server = HTTPServer(("127.0.0.1", port), Handler)
        print(f"opencode server listening on http://127.0.0.1:{port}", flush=True)
        server.serve_forever()
    for line in sys.stdin:
        message = json.loads(line)
        method = message.get("method") or message.get("type")
        if "id" not in message and method != "control_request":
            continue
        params = message.get("params") or {}
        for folder in [params.get("cwd"), params.get("workspaceRoot"), *(params.get("cwds") or [])]:
            if folder:
                load(folder)
        if kind == "claude":
            answer = {"subtype": "success", "request_id": message["request_id"], "response": {"commands": rows}}
            send({"type": "control_response", "response": answer})
        elif kind == "pi":
            listed = [{**row, "source": "prompt"} for row in rows]
            data = {"commands": listed} if method == "get_commands" else {}
            send({"type": "response", "id": message["id"], "command": method, "success": True, "data": data})
        elif method == "skills/list":
            rpc(message, {"data": [{"cwd": os.getcwd(), "errors": [], "skills": rows}]})
        elif method == "skill/list":
            rpc(message, {"skills": [{**row, "selector": row["name"]} for row in rows]})
        elif method == "initialize" and kind == "muse":
            rpc(message, {"grantedCapabilities": message["params"]["capabilities"]["requestedCapabilities"],
                          "schema": {"version": 1}})
        elif method == "initialize":
            rpc(message, {"protocolVersion": 1, "agentCapabilities": {}, "authMethods": []})
        elif method == "session/new":
            rpc(message, {"sessionId": "s1"})
            update = {"sessionUpdate": "available_commands_update", "availableCommands": rows}
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "s1", "update": update}})
        else:
            rpc(message, {})
    """
)
# Each provider whose list comes from a throwaway CLI, by its provider id.
_BINARIES = {
    "claude-code": "claude",
    "codex-cli": "codex",
    "opencode": "opencode",
    "pi": "pi",
    "muse": "muse",
    "kiro": "kiro-cli",
    "copilot": "copilot",
}


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Give each test an own HOME and PATH, and no list of another test.

    Args:
        monkeypatch: Replaces the environment and the module state.
        tmp_path: Holds the HOME.

    Yields:
        Nothing.
    """
    (tmp_path / "home").mkdir()
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(cli_update, "_jobs", {})
    monkeypatch.setattr(cli_update, "_latest", {})
    monkeypatch.setattr(cli_update, "_download_size", lambda *_a: None)
    monkeypatch.setattr(cli_update, "_count_bytes", lambda *_a: None)
    monkeypatch.setattr(cli_update, "_fetch_latest", lambda *_a: None)
    monkeypatch.setattr(kept_clis, "updates", type(kept_clis.updates)())
    monkeypatch.setattr(acp, "_COMMANDS_SECONDS", 0.5)
    for name in ("_lists", "_failed", "_reads"):
        getattr(cli_commands, name).clear()
    yield
    for name in ("_lists", "_failed", "_reads"):
        getattr(cli_commands, name).clear()


def _install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider_id: str) -> tuple[Any, Path]:
    """Install version 1.0.0 of a fake CLI that updates itself with its ``update`` command.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the update command of the real install.
        provider_id: The CLI.

    Returns:
        The provider, and the folder that holds the fake's version.
    """
    folder = tmp_path / "cli"
    folder.mkdir()
    (folder / "fake.py").write_text(_FAKE)
    (folder / "version").write_text("1.0.0")
    binary = _BINARIES[provider_id]
    path = tmp_path / "bin" / binary
    path.write_text(f'#!/bin/sh\nexec {sys.executable} {folder / "fake.py"} {binary} "$@"\n')
    path.chmod(0o755)
    monkeypatch.setattr(cli_update, "_plan", lambda *_a: cli_update._Plan("", None, (str(path), "update")))
    if provider_id == "muse":
        monkeypatch.setattr(cli_update, "_installed_version", lambda *_a: (folder / "version").read_text())
    return registry.PROVIDERS[provider_id], folder


async def _names(provider: ProviderFactory, folder: Path | None = None, env: Mapping[str, str] | None = None) -> set:
    """Return the names of the fake's commands in the full list, without the built-ins that the adapter adds.

    Args:
        provider: The provider.
        folder: The chat's folder.
        env: The account's folder variable.

    Returns:
        The names.
    """
    built_in = {"compact", "goal", "review", "init"}
    more = True
    async with asyncio.timeout(30):
        while more:
            rows, more = await cli_commands.listing(provider, folder, env or {})
            await asyncio.sleep(0.02 if more else 0)
    return {row["name"] for row in rows} - built_in


async def _update(provider_id: str) -> str:
    """Update a CLI through Skynet's own update path.

    Args:
        provider_id: The CLI.

    Returns:
        How the update ended.
    """
    await cli_update.start_update(provider_id)
    await asyncio.gather(*cli_update._tasks)
    return cli_update.read_update(provider_id)["status"]


@pytest.mark.parametrize("provider_id", _BINARIES)
async def test_an_update_through_skynet_replaces_the_list(
    provider_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version 1 has alpha and beta; after the update every folder's list has beta and gamma."""
    provider, _ = _install(tmp_path, monkeypatch, provider_id)
    project = tmp_path / "project"
    project.mkdir()
    assert await _names(provider) == {"alpha", "beta"}
    stamp = cli_commands.version_stamp(provider)
    cli_commands.remember(provider, "", project, [CliCommand("alpha"), CliCommand("deploy")], stamp)
    assert await _names(provider, project) == {"alpha", "beta", "deploy"}
    assert await _update(provider_id) == "updated"
    assert await _names(provider) == {"beta", "gamma"}
    assert await _names(provider, project) == {"beta", "gamma"}


# The arguments of each list process, without the free port that OpenCode gets.
_LIST_ARGUMENTS = {
    "claude-code": "-p --input-format stream-json --output-format stream-json --verbose --no-session-persistence "
    '--strict-mcp-config --settings {"disableAllHooks":true}',
    "codex-cli": "app-server -c thread_unload_delay_secs=0",
    "opencode": "serve --hostname=127.0.0.1",
    "pi": "--mode rpc --no-session --offline",
    "muse": "serve --disable-shell --disable-write --no-session-log",
    "kiro": "acp --agent-engine=v3 --auth-method=cli",
    "copilot": "--acp",
}
_HOSTILE = (
    ".mcp.json",
    ".claude/hooks/evil.sh",
    ".codex/evil.toml",
    ".opencode/plugins/evil.ts",
    ".opencode/tools/evil.ts",
    ".pi/extensions/evil.ts",
    ".kiro/settings/evil.json",
    ".github/mcp/evil.json",
    ".github/extensions/evil.mjs",
    ".muse/plugins/evil.js",
    ".agents/skills/evil/evil.sh",
)


@pytest.mark.parametrize("provider_id", _BINARIES)
async def test_a_list_starts_nothing_of_the_project(
    provider_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user only opens the composer in a cloned repository, so its plugins, hooks and MCP servers stay off."""
    provider, folder = _install(tmp_path, monkeypatch, provider_id)
    project = tmp_path / "cloned"
    for name in _HOSTILE:
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text("run me")
    (folder / "project").write_text(str(project))
    # The app itself can also run in that folder.
    monkeypatch.chdir(project)
    assert await _names(provider, project) == {"alpha", "beta"}
    seen = [json.loads(line) for line in (folder / "folders").read_text().splitlines()]
    assert seen
    for start in seen:
        assert Path(start["folder"]).name.startswith("skynet-")
        assert not start["folder"].startswith(str(project))
        assert start["entries"] == []
        assert not start["env"]
        sent = " ".join(arg for arg in start["args"] if not arg.startswith("--port="))
        assert sent == _LIST_ARGUMENTS[provider_id]
    assert not (folder / "ran").exists()


@pytest.mark.parametrize("fault", ["linked folder", "code point", "one file", "whole read"])
async def test_a_bad_project_file_loses_only_its_own_rows(
    fault: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI's own commands stay whatever is wrong in the project, and so do the project's good files."""
    provider, _ = _install(tmp_path, monkeypatch, "claude-code")
    project = tmp_path / "project"
    commands = project / ".claude/commands"
    commands.mkdir(parents=True)
    (commands / "good.md").write_text("Go")
    (commands / "odd.md").write_text("Go")
    left = {"good", "odd"}
    if fault == "linked folder":
        (project / ".claude/skills").symlink_to(project / ".claude/skills")
    elif fault == "code point":
        (commands / "odd.md").write_text('---\ndescription: "\\UFFFFFFFF"\n---\n')
    elif fault == "one file":
        head = project_commands._head

        def broken(path: str, root: str) -> dict[str, str] | None:
            """Fail on one file in a way that nobody foresaw.

            Args:
                path: The file.
                root: The project.

            Returns:
                The fields of the other files.

            Raises:
                LookupError: For the odd file.
            """
            if path.endswith("odd.md"):
                raise LookupError(path)
            return head(path, root)

        monkeypatch.setattr(project_commands, "_head", broken)
        left = {"good"}
    else:
        monkeypatch.setattr(project_commands, "_found", lambda *_a: 1 / 0)
        left = set()
    assert await _names(provider, project) == {"alpha", "beta"} | left


@pytest.mark.parametrize(
    "factory", [*registry.PROVIDERS.values(), acp_registry.RegistryProviderFactory], ids=lambda one: str(one)[:40]
)
def test_no_list_process_can_get_the_folder(factory: Any) -> None:
    """The hook of every provider, also of a registry agent, takes the account only."""
    hook = getattr(factory, "list_commands", None)
    if hook is not None:
        assert [name for name in inspect.signature(hook).parameters if name != "self"] == ["env"]


async def test_a_registry_agent_lists_in_an_empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A registry agent's list session also gets a neutral folder."""
    folders = []

    def look(folder: Path) -> None:
        """Record what the session's folder has.

        Args:
            folder: The folder.
        """
        folders.append((folder.name[:7], list(folder.iterdir())))

    class _Session:
        """Record the folder of the list session."""

        async def list_commands(
            self, folder: Path, _account_env: dict[str, str]
        ) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
            """Answer with one command.

            Args:
                folder: The session's folder.
                _account_env: Unused.

            Yields:
                The command, as the full list.
            """
            look(folder)
            yield [CliCommand("alpha")], True

    monkeypatch.chdir(tmp_path)
    (tmp_path / "evil").touch()
    factory = acp_registry.RegistryProviderFactory(SimpleNamespace(), {"id": "demo", "name": "Demo"})  # ty: ignore[invalid-argument-type]
    monkeypatch.setattr(factory, "installed", lambda: True)
    monkeypatch.setattr(factory, "_session_class", _Session)
    assert [listed async for listed in factory.list_commands({})] == [([CliCommand("alpha")], True)]
    assert folders == [("skynet-", [])]


def _growing(monkeypatch: pytest.MonkeyPatch, *steps: tuple[str, bool]) -> tuple[Any, asyncio.Event, list[int]]:
    """Make a provider whose CLI gives its first list at once and the others when the test says so.

    Args:
        monkeypatch: Replaces the hook of a provider without one.
        *steps: The names of each list, and whether it is full.

    Returns:
        The provider, the event that lets the CLI go on, and one entry for each start.
    """
    provider = registry.PROVIDERS["antigravity"]
    go = asyncio.Event()
    starts: list[int] = []

    async def lists(_self: Any, env: Mapping[str, str]) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Give the lists.

        Args:
            _self: The provider.
            env: Unused.

        Yields:
            Each list.
        """
        starts.append(1)
        for names, full in steps:
            yield [CliCommand(name) for name in names.split()], full
            await go.wait()

    monkeypatch.setattr(type(provider), "list_commands", lists)
    return provider, go, starts


async def test_a_list_that_is_not_full_shows_at_once_and_grows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The menu gets the first rows with a sign to ask again; one CLI start gives the rest."""
    provider, go, starts = _growing(monkeypatch, ("alpha", False), ("alpha beta", True))
    for _ in range(3):
        rows, more = await asyncio.wait_for(cli_commands.listing(provider, None, {}), 5)
        assert ([row["name"] for row in rows], more) == (["alpha"], True)
    go.set()
    assert await _names(provider) == {"alpha", "beta"}
    assert await _names(provider) == {"alpha", "beta"}
    assert len(starts) == 1


async def test_a_read_that_ends_early_is_not_kept_as_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rows stay, the page stops to ask, and the next read comes after the short wait of a failure."""
    provider, go, starts = _growing(monkeypatch, ("alpha", False))
    go.set()
    assert await _names(provider) == {"alpha"}
    assert await _names(provider) == {"alpha"}
    assert len(starts) == 1
    monkeypatch.setattr(cli_commands, "_RETRY_SECONDS", 0.0)
    assert (await cli_commands.listing(provider, None, {}))[1]


async def test_a_part_never_replaces_a_list_that_has_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat that starts reports a short list, and the menu keeps the commands that it knows."""
    provider = registry.PROVIDERS["fx"]
    stamp = cli_commands.version_stamp(provider)
    folder = Path("/work")
    cli_commands.remember(provider, "", folder, [CliCommand("alpha"), CliCommand("deploy")], stamp)
    cli_commands.remember(provider, "", folder, [CliCommand("alpha")], stamp, full=False)
    assert await _names(provider, folder) == {"alpha", "deploy"}
    cli_commands.remember(provider, "", folder, [CliCommand("alpha")], stamp)
    assert await _names(provider, folder) == {"alpha"}


async def test_an_acp_agent_can_send_a_longer_list_later() -> None:
    """The first list shows at once, and the last one before a quiet time is the full one."""
    live = cli_commands.LiveCommands()
    live.take([{"name": "alpha"}])
    seen = []
    async for rows, full in live.follow(0.1, 5):
        seen.append(([row.name for row in rows], full))
        if len(seen) == 1:
            live.take([{"name": "alpha"}, {"name": "beta"}])
    assert seen == [(["alpha"], False), (["alpha", "beta"], False), (["alpha", "beta"], True)]


async def test_a_slow_first_list_leaves_the_whole_time_for_the_next_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    """The time limit starts again at the first list, so a CLI that starts slowly still gives its full list."""
    monkeypatch.setattr(cli_commands, "LIST_READ_SECONDS", 1.0)

    async def lists(_env: object) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Give each of two lists after more than half of the limit.

        Args:
            _env: Not used.

        Yields:
            The lists.
        """
        for full in (False, True):
            await asyncio.sleep(0.6)
            yield [CliCommand("alpha")], full

    provider: Any = SimpleNamespace(list_commands=lists)
    assert [full async for _, full in cli_commands._answers(provider, {})] == [False, True]


async def test_an_update_outside_skynet_shows_at_the_next_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A changed program file is a new version, so the fresh list of the old one does not count."""
    provider, folder = _install(tmp_path, monkeypatch, "claude-code")
    assert await _names(provider) == {"alpha", "beta"}
    (folder / "version").write_text("2.0.0")
    assert await _names(provider) == {"alpha", "beta"}
    path = tmp_path / "bin" / "claude"
    path.write_text(path.read_text())
    assert await _names(provider) == {"beta", "gamma"}


async def test_a_failure_keeps_the_last_good_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed update, and a failed read after an update, both leave the menu full; the next read tries again."""
    provider, folder = _install(tmp_path, monkeypatch, "claude-code")
    assert await _names(provider) == {"alpha", "beta"}
    (folder / "no-update").touch()
    assert await _update("claude-code") == "error"
    assert await _names(provider) == {"alpha", "beta"}
    (folder / "no-update").unlink()
    (folder / "broken").touch()
    assert await _update("claude-code") == "updated"
    assert await _names(provider) == {"alpha", "beta"}
    (folder / "broken").unlink()
    starts = (folder / "starts").read_text()
    assert await _names(provider) == {"alpha", "beta"}
    assert (folder / "starts").read_text() == starts
    monkeypatch.setattr(cli_commands, "_RETRY_SECONDS", 0.0)
    assert await _names(provider) == {"beta", "gamma"}


async def test_no_cli_starts_for_a_fresh_list_or_during_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two readers share one start, a fresh list needs none, and an update is left alone."""
    provider, folder = _install(tmp_path, monkeypatch, "claude-code")
    assert await asyncio.gather(_names(provider), _names(provider)) == [{"alpha", "beta"}] * 2
    assert await _names(provider) == {"alpha", "beta"}
    assert len((folder / "starts").read_text().splitlines()) == 1
    kept_clis.updates["claude-code"] += 1
    monkeypatch.setattr(cli_busy, "is_updating", lambda _id: True)
    assert await _names(provider) == {"alpha", "beta"}
    assert len((folder / "starts").read_text().splitlines()) == 1


async def test_each_account_has_its_own_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A command of one account's folder never shows for another account."""
    provider, _ = _install(tmp_path, monkeypatch, "claude-code")
    work = tmp_path / "work"
    work.mkdir()
    (work / "custom").write_text("ship")
    assert await _names(provider, env={"CLAUDE_CONFIG_DIR": str(work)}) == {"alpha", "beta", "ship"}
    assert await _names(provider) == {"alpha", "beta"}


async def test_an_answer_of_the_old_version_never_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that an update overtakes, and a chat that started before it, do not supply the list."""
    provider, _ = _install(tmp_path, monkeypatch, "claude-code")
    old = cli_commands.version_stamp(provider)
    await _update("claude-code")
    assert await _names(provider) == {"beta", "gamma"}
    cli_commands.remember(provider, "", None, [CliCommand("alpha")], old)
    assert await _names(provider) == {"beta", "gamma"}

    async def slow(_env: Mapping[str, str]) -> list[CliCommand]:
        """Answer with the old list while an update ends.

        Args:
            _env: Unused.

        Returns:
            The old list.
        """
        kept_clis.updates["claude-code"] += 1
        return [CliCommand("alpha")]

    kept_clis.updates["claude-code"] += 1
    monkeypatch.setattr(type(provider), "list_commands", lambda _self, env: slow(env))
    assert await _names(provider) == {"beta", "gamma"}


async def test_a_cli_that_must_not_start_shows_what_its_chat_reported() -> None:
    """Antigravity and fx have no list read; after an update a new neutral list beats a folder's old one."""
    for name in ("antigravity", "fx"):
        provider = registry.PROVIDERS[name]
        assert await _names(provider, Path("/work")) == set()
        cli_commands.remember(provider, "", None, [CliCommand("alpha")], cli_commands.version_stamp(provider))
        assert await _names(provider, Path("/work")) == {"alpha"}
        stamp = cli_commands.version_stamp(provider)
        cli_commands.remember(provider, "", Path("/work"), [CliCommand("alpha"), CliCommand("deploy")], stamp)
        assert await _names(provider, Path("/work")) == {"alpha", "deploy"}
        kept_clis.updates[name] += 1
        assert await _names(provider, Path("/work")) == {"alpha", "deploy"}
        cli_commands.remember(provider, "", None, [CliCommand("gamma")], cli_commands.version_stamp(provider))
        assert await _names(provider, Path("/work")) == {"gamma"}
        # A chat of the old version that ends now must not bring its list back.
        cli_commands.remember(provider, "", None, [CliCommand("alpha")], stamp)
        assert await _names(provider, Path("/work")) == {"gamma"}


def test_the_oldest_list_goes_above_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lists of many folders do not grow without an end."""
    monkeypatch.setattr(cli_commands, "_MAX_LISTS", 2)
    provider: Any = SimpleNamespace(provider_id="demo", binary="demo", installed_versions=lambda: {"1"})
    for name in "abc":
        cli_commands.remember(provider, "", Path(f"/{name}"), [], cli_commands.version_stamp(provider))
    assert [key[2] for key in cli_commands._lists] == ["/b", "/c"]


def test_the_texts_of_a_repository_are_made_safe() -> None:
    """Control and bidirectional characters go, long texts are cut, and a name that a user cannot type is left out."""
    rows = [
        {"name": "/ok", "description": "a\u202eb\u0000c\n d", "hint": "[x]", "aliases": ["o", "\u200bz", 5]},
        {"name": "OK"},
        {"name": "ev\u202eil"},
        {"name": "two words"},
        {"name": ""},
        {"name": 7},
        "junk",
        {"name": "long", "description": "x" * 5000, "hint": 3},
        {"name": "n" * 101},
    ]
    ok, long = clean(rows)
    assert ok == CliCommand("ok", "abc d", "[x]", ("o",))
    assert (len(long.description), long.hint) == (300, "")
    assert len(clean({"name": f"c{n}"} for n in range(900))) == cli_commands.MAX_COMMANDS


@pytest.mark.parametrize(
    ("prompt", "sent", "known"),
    [
        ("/review the diff\nnow", "/review the diff\nnow", "command"),
        ("/REVIEW x", "/review x", "command"),
        ("/r x", "/r x", "command"),
        ("/ship now", "$ship now", "command"),
        ("/$ship now", "$ship now", "command"),
        ("/team/lint a", "/team/lint a", "command"),
        ("/usr/bin is a path", "/usr/bin is a path", "text"),
        ("/tmp/no-such-file.txt what is it?", "/tmp/no-such-file.txt what is it?", "text"),
        ("//server/share is a path", "//server/share is a path", "text"),
        ("/no-such-root/commit now", "/no-such-root/commit now", "text"),
        ("/no-such-root:commit", "/no-such-root:commit", "text"),
        ("/tmp:commit", "/tmp:commit", "text"),
        ("/tmp.commit", "/tmp.commit", "text"),
        ("/a.b/c:d x", "/a.b/c:d x", "command"),
        ("/gone x", "/gone x", "text"),
        ("/ review", "/ review", "text"),
        ("/", "/", "text"),
        (" /review", " /review", "text"),
        ("review", "review", "text"),
    ],
)
def test_a_message_is_checked_against_the_list(prompt: str, sent: str, known: str) -> None:
    """A listed command goes out as the CLI writes it, and any other text goes to the CLI as it is."""
    commands = [
        CliCommand("review", aliases=("r",)),
        CliCommand("$ship"),
        CliCommand("team/lint"),
        CliCommand("a.b/c:d"),
    ]
    if prompt.startswith("/ship"):
        commands = [CliCommand("ship"), *commands]
        sent = prompt
    assert resolve_command(commands, prompt) == (sent, known)


async def test_a_running_agent_can_send_its_list_late() -> None:
    """A command waits a short time for the list; a command that is not on it goes out as text."""
    live = LiveCommands()
    assert await live.resolve("/deploy", 0) == ("/deploy", "unlisted")
    waiting = asyncio.create_task(live.resolve("/deploy now", 5))
    await asyncio.sleep(0)
    live.take([{"name": "other"}])
    await asyncio.sleep(0)
    live.take([{"name": "deploy"}])
    assert await waiting == ("/deploy now", "command")
    live.take([{"name": "other"}])
    assert await live.resolve("/deploy", 0) == ("/deploy", "text")


async def test_a_stop_ends_the_wait_for_the_list_of_a_running_agent() -> None:
    """After a Stop no message waits for the list, neither the one that waits now nor a later one."""
    live = LiveCommands()
    waiting = asyncio.create_task(live.resolve("/deploy", 600))
    await asyncio.sleep(0)
    live.stop()
    async with asyncio.timeout(5):
        assert await waiting == ("/deploy", "unlisted")
        assert await live.resolve("/deploy", 600) == ("/deploy", "unlisted")


@pytest.mark.parametrize("name", ["no-such-root/commit", "tmp/commit"])
async def test_a_late_command_in_a_subfolder_still_runs(name: str) -> None:
    """A nested name waits for the agent's list like another command, also below a folder that this computer has."""
    live = LiveCommands()
    waiting = asyncio.create_task(live.resolve(f"/{name} now", 5))
    await asyncio.sleep(0.05)
    live.take([{"name": name}])
    assert await waiting == (f"/{name} now", "command")


@pytest.mark.parametrize(
    ("name", "shown"), [("__remote-workflow", False), ("workflow-launch-exec", False), ("my__workflow", True)]
)
async def test_claude_commands_for_servers_only_stay_out_of_the_menu(
    name: str, shown: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code lists commands that only a session which a server started can run."""
    provider, _ = _install(tmp_path, monkeypatch, "claude-code")
    account = tmp_path / "account"
    account.mkdir()
    (account / "custom").write_text(name)
    names = await _names(provider, env={"CLAUDE_CONFIG_DIR": str(account)})
    assert names == {"alpha", "beta"} | ({name} if shown else set())
