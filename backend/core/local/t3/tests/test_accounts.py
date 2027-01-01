"""Tests for the engine's copy of Skynet's accounts, with a fake engine and a temporary HOME."""

from __future__ import annotations

import asyncio
import contextlib
import re
import shlex
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local import cli_accounts, cli_settings
from core.local.chat_providers import acp_registry, registry
from core.local.t3 import accounts
from core.local.t3.client import T3DisconnectedError, T3EngineError, T3InvalidError
from core.local.tests import fake_wsl
from core.platform_compat import IS_WINDOWS


class FakeEngine:
    """Keep the accounts that a sync saves."""

    def __init__(self, rows: dict[str, Any] | None = None, refuse: str | None = None) -> None:
        """Create the engine.

        Args:
            rows: Its accounts by id.
            refuse: The id of an account whose settings it refuses.
        """
        self.rows = dict(rows or {})
        self.refuse = refuse
        self.calls: list[tuple[str, Any]] = []
        # The accounts that the one project of this engine turns on itself.
        self.project_accounts: dict[str, bool] = {}
        # The error of each change that turns an account on in the project.
        self.project_error: T3EngineError | None = None

    async def call(self, group: str, method: str, *args: Any) -> Any:
        """Answer one ``providers`` call, or work with the chats and the rules of their project.

        Args:
            group: The group.
            method: The method.
            *args: Its arguments.

        Returns:
            The accounts for ``list``, else nothing.
        """
        if group == "threads":
            return [{"id": "c1", "folder": "/work"}]
        if group == "projectRules":
            assert args[0] == "/work"
            if method == "change":
                if self.project_error is not None and True in args[1]["set"]["accounts"].values():
                    raise self.project_error
                self.project_accounts |= args[1]["set"]["accounts"]
            own = {name: row["enabled"] for name, row in self.rows.items()}
            return {"rules": {"accounts": {**own, **self.project_accounts}}, "own": []}
        assert group == "providers"
        if method == "list":
            return [{"account": name} for name in self.rows]
        self.calls.append((method, args[0]))
        if method == "save":
            if args[0]["account"] == self.refuse:
                raise T3InvalidError("invalid", "no")
            self.rows[args[0]["account"]] = args[0]
        elif method == "remove":
            del self.rows[args[0]]
        else:
            assert method == "setOrder"
        return None


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Use an empty HOME and data folder, and three CLIs.

    Args:
        tmp_path: The folder.
        monkeypatch: The patcher.

    Yields:
        Nothing.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "data"))

    async def provider_list() -> list[dict[str, Any]]:
        """List the CLIs of this test.

        Returns:
            The rows.
        """
        names = ["claude-code", "pi", "copilot", "acp:kimi"]
        return [{"id": name, "name": name, "label": None, "enabled": name != "copilot"} for name in names]

    monkeypatch.setattr(registry, "provider_list", provider_list)
    accounts._Saved.client = None
    yield
    accounts._Saved.client = None


def test_engine_account_ids_are_valid_and_different() -> None:
    """Every id passes the engine's rule, and each account has its own."""
    added = "0123456789abcdef" * 2
    names = ["claude-code", "codex-cli", "copilot", "acp:factory-droid", "acp:" + "a.b" * 40]
    ids = [accounts.engine_account(name, account) for name in names for account in ("first", added)]
    assert len(set(ids)) == len(ids)
    assert all(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}", name) for name in ids)
    assert ids[0] == "claudeAgent"
    with pytest.raises(ValueError):
        accounts.engine_account("openai")


def test_sync_names_the_folder_of_each_account() -> None:
    """The second account of a CLI gets its own folder, and the first keeps the CLI's own."""
    claude = cli_accounts.add("claude-code").id
    pi = cli_accounts.add("pi").id
    engine = FakeEngine()
    kept = asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert [(row.provider_id, row.account_id) for row in kept] == [
        ("claude-code", "first"),
        ("claude-code", claude),
        ("pi", "first"),
        ("pi", pi),
        ("copilot", "first"),
        ("acp:kimi", "first"),
        ("cursor", "first"),
    ]
    assert "cursor" not in engine.rows
    assert "homePath" not in engine.rows["claudeAgent"]["config"]
    folder = cli_accounts.folder_env("claude-code", claude)["CLAUDE_CONFIG_DIR"]
    assert engine.rows[f"claudeAgent-{claude}"]["config"]["homePath"] == folder
    assert engine.rows["pi"]["environment"] == []
    assert {row["name"]: row["value"] for row in engine.rows[f"pi-{pi}"]["environment"]} == cli_accounts.folder_env(
        "pi", pi
    )
    assert engine.rows["githubCopilot"]["enabled"] is False
    assert engine.rows["acp-kimi"]["driver"] == "acpRegistry"
    assert engine.rows["acp-kimi"]["config"] == {"source": "registry", "agentId": "kimi", "customModels": []}


def test_sync_saves_only_changes_and_removes_only_its_own() -> None:
    """A second sync saves nothing, a changed setting saves one CLI, and only accounts that Skynet made go."""
    gone = "claudeAgent-" + "a" * 32
    engine = FakeEngine({"codex": {}, "mine": {}, gone: {}, "acp-old": {}})
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert {"codex", "mine"} <= set(engine.rows)
    assert not {gone, "acp-old"} & set(engine.rows)
    engine.calls.clear()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert engine.calls == []
    cli_settings.save_settings("claude-code", {"values": {"autoCompactTokens": 200000}})
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert [(name, spec["account"]) for name, spec in engine.calls] == [("save", "claudeAgent")]
    assert engine.rows["claudeAgent"]["config"]["autoCompactWindow"] == "200000"


def test_sync_sends_the_users_order_only_when_it_changes() -> None:
    """The engine gets the accounts in the user's order, and again after a new order."""
    second = cli_accounts.add("claude-code").id
    engine = FakeEngine()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert engine.calls[-1] == ("setOrder", ["claudeAgent", f"claudeAgent-{second}", "pi", "githubCopilot", "acp-kimi"])
    engine.calls.clear()
    cli_accounts.reorder("claude-code", [second, "first"])
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert engine.calls == [
        ("setOrder", [f"claudeAgent-{second}", "claudeAgent", "pi", "githubCopilot", "acp-kimi"]),
    ]


def test_claude_folders_and_chrome_become_launch_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user's flags stay first, a folder that is gone is left out, and the user's own Chrome flag wins."""
    folder = tmp_path / "it's here"
    folder.mkdir()
    values = {"extraFolders": [str(folder), str(tmp_path / "gone")], "chrome": False, "launchFlags": "--verbose"}
    monkeypatch.setattr(cli_settings, "settings_for", lambda _id: cli_settings.CliSettings(None, {}, values))
    config = accounts._config("claude-code", "first")
    assert config is not None
    assert shlex.split(config["launchArgs"]) == ["--verbose", f"--add-dir={folder}", "--no-chrome"]
    assert config["autoCompactWindow"] == "400000"
    values["launchFlags"] = "--chrome"
    config = accounts._config("claude-code", "first")
    assert config is not None
    assert "--no-chrome" not in config["launchArgs"]


def test_a_registry_agent_runs_the_users_program(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine gets the path of the user's own program, and still the agent of the registry."""
    monkeypatch.setattr(cli_settings, "own_program", lambda _id: "/opt/kimi")
    assert accounts._config("acp:kimi", "first") == {
        "source": "registry",
        "agentId": "kimi",
        "commandPath": "/opt/kimi",
        "customModels": [],
    }


def test_a_refused_account_does_not_stop_the_others() -> None:
    """The refused account is not in the answer, and the next sync tries it again."""
    engine = FakeEngine(refuse="claudeAgent")
    kept = asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert [row.engine_id for row in kept] == ["pi", "githubCopilot", "acp-kimi", "cursor"]
    engine.refuse = None
    assert len(asyncio.run(accounts.sync(engine))) == 5  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("added", [False, True])
def test_a_reset_ends_the_limit_of_only_its_own_account(added: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine names an account in its own way, and the limit of every other account stays."""
    account_id = cli_accounts.add("codex-cli").id if added else cli_accounts.FIRST
    forgotten = []
    monkeypatch.setattr(accounts.cli_accounts, "clear_limit", lambda *names: forgotten.append(names))
    monkeypatch.setattr(accounts.cli_quota, "forget_quota", lambda *names: forgotten.append(names))
    accounts.limits_reset(accounts.engine_account("codex-cli", account_id))
    assert forgotten == [("codex-cli", account_id)] * 2
    accounts.limits_reset("githubCopilot")
    assert len(forgotten) == 2


def test_the_secrets_go_only_to_the_account_that_uses_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """The password goes with the user's OpenCode server, and the key with a key sign-in of Antigravity."""
    values: dict[str, Any] = {"serverUrl": "http://127.0.0.1:4096"}
    monkeypatch.setattr(cli_settings, "settings_for", lambda _id: cli_settings.CliSettings(None, {}, values))
    monkeypatch.setattr(cli_settings, "secret_for", lambda provider, field: f"made-up {provider} {field}")
    first, added = (accounts._config("opencode", account) for account in ("first", "0" * 32))
    assert first is not None
    assert added is not None
    assert (first["serverUrl"], first["serverPassword"]) == (values["serverUrl"], "made-up opencode serverPassword")
    assert not {"serverUrl", "serverPassword"} & added.keys()
    for sign_in, key in {"gemini-api-key": "made-up antigravity apiKey", "oauth-personal": None}.items():
        values["signInType"] = sign_in
        config = accounts._config("antigravity", "first")
        assert config is not None
        assert config.get("apiKey") == key


def test_a_place_in_a_password_manager_goes_to_the_engine_as_a_place() -> None:
    """The engine reads the value itself, and a variable of the user never moves an added account's folder."""
    place = {"provider": "work", "reference": "op://Work/api/key"}
    cli_settings.save_settings("pi", {"env": {"PLAIN": "1", "OPENAI_API_KEY": place, "PI_CODING_AGENT_DIR": place}})
    pi = cli_accounts.add("pi").id
    engine = FakeEngine()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    first, added = (
        {row["name"]: (row["value"], row["secret"]) for row in engine.rows[name]["environment"]}
        for name in ("pi", f"pi-{pi}")
    )
    assert (first["PLAIN"], first["OPENAI_API_KEY"]) == (("1", False), (place, True))
    for name, folder in cli_accounts.folder_env("pi", pi).items():
        assert added[name] == (folder, False)


@pytest.mark.parametrize("fails", [False, True])
def test_an_account_is_off_in_the_engine_during_its_sign_out(fails: bool) -> None:
    """The engine then ends the CLIs that hold the login, and the account comes back also after a failure."""
    engine = FakeEngine()

    async def sign_out() -> list[bool]:
        """Sign out, and read the switch of the account during it."""
        await accounts.sync(engine)  # ty: ignore[invalid-argument-type]
        [name] = [name for name in engine.rows if name.startswith("pi")]
        seen = [engine.rows[name]["enabled"]]
        with contextlib.suppress(OSError):
            async with accounts.held_off("pi"):
                seen.append(engine.rows[name]["enabled"])
                if fails:
                    raise OSError
        return [*seen, engine.rows[name]["enabled"]]

    assert asyncio.run(sign_out()) == [True, False, True]


@pytest.mark.parametrize(("provider_id", "account"), [("pi", "pi"), ("copilot", "githubCopilot")])
def test_an_account_is_off_in_its_projects_during_its_sign_out(provider_id: str, account: str) -> None:
    """A project that turns the account on keeps its CLIs, also when the account is off in general."""
    engine = FakeEngine()
    engine.project_accounts = {account: True, "kiro": True}

    async def sign_out() -> dict[str, bool]:
        """Read the switches of the project during the sign-out."""
        await accounts.sync(engine)  # ty: ignore[invalid-argument-type]
        async with accounts.held_off(provider_id):
            return dict(engine.project_accounts)

    assert asyncio.run(sign_out()) == {account: False, "kiro": True}
    assert engine.project_accounts == {account: True, "kiro": True}


@pytest.mark.parametrize("new_app", [False, True])
def test_a_later_sync_turns_the_account_on_in_its_projects(new_app: bool) -> None:
    """The engine was away at the end of the sign-out, and the app can also end before the next sync."""
    engine = FakeEngine()
    engine.project_accounts = {"pi": True}

    async def sign_out() -> None:
        """Sign out two times while the engine does not take the rule back."""
        await accounts.sync(engine)  # ty: ignore[invalid-argument-type]
        engine.project_error = T3DisconnectedError("disconnected", "away")
        for _ in range(2):
            async with accounts.held_off("pi"):
                assert engine.project_accounts == {"pi": False}
        await accounts.sync(engine)  # ty: ignore[invalid-argument-type]
        assert engine.project_accounts == {"pi": False}

    asyncio.run(sign_out())
    engine.project_error = None
    if new_app:
        accounts._Saved.client = None
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert engine.project_accounts == {"pi": True}
    engine.project_accounts = {"pi": False}
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert engine.project_accounts == {"pi": False}


def test_a_rule_that_the_engine_never_takes_back_is_dropped() -> None:
    """A sync must not ask for it forever."""
    engine = FakeEngine()
    engine.project_accounts = {"pi": True}
    engine.project_error = T3InvalidError("invalid", "no")

    async def sign_out() -> None:
        """Sign out."""
        await accounts.sync(engine)  # ty: ignore[invalid-argument-type]
        async with accounts.held_off("pi"):
            pass

    asyncio.run(sign_out())
    assert accounts._read_off() == {}


def test_an_engine_in_wsl_gets_no_path_of_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A program of Windows is left out, and so is an added account that gets no folder in the Linux system."""
    cli_accounts.add("claude-code")
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    monkeypatch.setattr(settings, "engine_wsl_exe", str(tmp_path / "absent.exe"))
    engine = FakeEngine()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert [name for name in engine.rows if name.startswith("claudeAgent")] == ["claudeAgent"]
    values = {"extraFolders": ["C:\\work"], "chrome": True}
    monkeypatch.setattr(cli_settings, "settings_for", lambda _id: cli_settings.CliSettings(None, {}, values))
    config = accounts._config("claude-code", "first")
    assert config is not None
    assert "--add-dir" not in config.get("launchArgs", "")
    for program, kept in (("C:\\kimi.exe", False), ("C:/kimi.exe", False), ("/opt/kimi", True)):
        saved = cli_settings.CliSettings(program, {}, {})
        monkeypatch.setattr(cli_settings, "settings_for", lambda _id, saved=saved: saved)
        config = accounts._config("acp:kimi", "first")
        assert config is not None
        assert ("commandPath" in config) is kept, program


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_the_paths_of_a_cli_are_those_of_linux_while_the_engine_runs_there(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Linux looks for the program, ``~`` is the home folder there, and the engine gets the program and the folders."""
    home = fake_wsl.turn_on(monkeypatch, tmp_path / "wsl")
    program = home / "my claude"
    program.write_text("#!/bin/sh\n")
    calls = tmp_path / "wsl" / "calls"
    with pytest.raises(cli_settings.CliSettingsError, match="program"):
        cli_settings.save_settings("claude-code", {"program": "~/my claude"})
    assert calls.read_text().count("sh -s") == 1, "Linux answered, not this computer"
    program.chmod(0o755)
    values = {"configFolder": "~/claude", "extraFolders": ["/srv/a b"]}
    cli_settings.save_settings("claude-code", {"program": "~/my claude", "values": values})
    config = accounts._config("claude-code", "first")
    assert config is not None
    assert (config["binaryPath"], config["homePath"]) == (str(program), f"{home}/claude")
    assert "'--add-dir=/srv/a b'" in config["launchArgs"]
    for value in ("C:\\claude", "C:/claude", "claude"):
        with pytest.raises(cli_settings.CliSettingsError, match="program"):
            cli_settings.save_settings("claude-code", {"program": value})
        with pytest.raises(cli_settings.CliSettingsError, match="folder"):
            cli_settings.save_settings("claude-code", {"values": {"configFolder": value}})


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_the_program_of_an_own_agent_is_in_linux_while_the_engine_runs_there(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Linux finds it by its path or on the search path of the engine, and a program of Windows is refused."""
    home = fake_wsl.turn_on(monkeypatch, tmp_path / "wsl")
    tools = home / "tools"
    tools.mkdir()
    agent = tools / "my-agent"
    agent.write_text("#!/bin/sh\n")
    agent.chmod(0o755)
    monkeypatch.setattr(settings, "engine_wsl_path", f"/usr/bin:/bin:{tools}")
    catalog = acp_registry.Catalog(tmp_path)
    for command in (str(agent), "my-agent"):
        catalog.add_local_agent("Mine", command, [])
    assert len(catalog.local_agents()) == 2
    for command in ("C:\\agent.exe", "C:/agent.exe", "tools/my-agent", "not-there"):
        with pytest.raises(acp_registry.RegistryError) as refusal:
            catalog.add_local_agent("Mine", command, [])
        assert refusal.value.reason == "local_command", command


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_an_added_account_of_an_engine_in_wsl_has_its_folder_in_linux(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each account gets its own private and empty folder there, and no file of the Windows folder goes to it."""
    ids = {name: cli_accounts.add(name).id for name in ("claude-code", "pi")}
    windows = {name: cli_accounts.folder(name, account) for name, account in ids.items()}
    (windows["claude-code"] / ".credentials.json").write_text("made up")
    home = fake_wsl.turn_on(monkeypatch, tmp_path / "wsl")
    engine = FakeEngine()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    linux = {name: home / ".skynet" / "cli-accounts" / name / account for name, account in ids.items()}
    for folder in linux.values():
        assert [oct(place.stat().st_mode & 0o777) for place in (folder, *list(folder.parents)[:2])] == ["0o700"] * 3
        assert list(folder.iterdir()) == []
    claude = engine.rows[f"claudeAgent-{ids['claude-code']}"]
    assert claude["config"]["homePath"] == str(linux["claude-code"])
    sent = str(list(engine.rows.values()))
    assert str(linux["pi"]) in str(engine.rows[f"pi-{ids['pi']}"]["environment"])
    assert not any(str(folder) in sent for folder in windows.values())


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_an_account_whose_linux_folder_is_a_link_stays_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A link could lead to the sign-in of another account. The other accounts stay."""
    claude, pi = cli_accounts.add("claude-code").id, cli_accounts.add("pi").id
    home = fake_wsl.turn_on(monkeypatch, tmp_path / "wsl")
    other = home / "other"
    other.mkdir()
    place = home / ".skynet" / "cli-accounts" / "claude-code"
    place.mkdir(parents=True)
    (place / claude).symlink_to(other)
    engine = FakeEngine()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert f"claudeAgent-{claude}" not in engine.rows
    assert {"claudeAgent", f"pi-{pi}"} <= set(engine.rows)


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_a_linux_system_that_does_not_answer_keeps_an_added_account_and_its_projects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The engine has the account from the last start of the app, and WSL is still waking up."""
    account = f"pi-{cli_accounts.add('pi').id}"
    fake_wsl.turn_on(monkeypatch, tmp_path / "wsl")
    engine = FakeEngine()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    accounts._write_off(account, ["/work"])
    accounts._Saved.client = None
    (tmp_path / "wsl" / "broken").touch()
    rows = asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert account not in [row.engine_id for row in rows]
    assert account in engine.rows
    assert accounts._read_off() == {account: ["/work"]}
    (tmp_path / "wsl" / "broken").unlink()
    asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert engine.project_accounts == {account: True}
    assert accounts._read_off() == {}


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
def test_the_linux_system_checks_the_folder_of_an_account_one_time_for_each_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A sync is before each turn, and each question to WSL is a new process."""
    for name in ("claude-code", "pi"):
        cli_accounts.add(name)
    fake_wsl.turn_on(monkeypatch, tmp_path / "wsl")
    calls = tmp_path / "wsl" / "calls"
    engine = FakeEngine()
    for _ in range(3):
        asyncio.run(accounts.sync(engine))  # ty: ignore[invalid-argument-type]
    assert len(calls.read_text().splitlines()) == 2
    asyncio.run(accounts.sync(FakeEngine(engine.rows)))  # ty: ignore[invalid-argument-type]
    assert len(calls.read_text().splitlines()) == 4
