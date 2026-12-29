"""Tests for what this computer tells a phone about new chats, and for the start of one (SKY-1719).

Every key, address and path here is made up. A guard fails each test that starts a program or opens a connection.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import litellm
import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

from ...api.errors import DomainError
from ...api.model_catalog import CatalogModel
from ...api.routers import billing
from ...api.routers.generalist_agent import GeneralistAgentRequest
from ...billing.byok_vault import ProviderKeyVault, SyncedKey
from ...config import settings
from ...connectors.github_repo import RepoFetchError
from ...remote_control.protocol import CAPABILITIES, COMMANDS, CONTROLS, Code, _check, _dump, to_parts
from ...storage.models import (
    AgentConversationModel,
    AgentMessageModel,
    Base,
    BillingProviderKeyModel,
    ChatMediaModel,
    RemoteControlChatModel,
    RemoteControlCommandModel,
    RemoteControlFolderModel,
    RemoteControlLimitsModel,
    RemoteControlPhoneModel,
)
from .. import byok_sync, cli_accounts, cli_commands, cli_quota, command_sandbox, git_access, workspace
from ..chat_providers import acp_registry, antigravity_sign_in, registry
from ..chat_providers.base import ChatMode, ProviderModel, SignedOutModels
from ..cli_accounts import CliAccount
from ..picked_folders import PICKED_FOLDERS_FILE
from ..remote import bridge as bridge_module
from ..remote import capabilities, command_log, policy, turn_changes
from ..remote.bridge import Bridge
from ..remote.capabilities import ChoiceError, Choices
from ..remote.handlers import new_chat
from ..remote.handlers.base import FixedText
from ..remote.handlers.new_chat import NewChat, Steps
from ..remote.policy import LimitError
from ..remote.turns import TurnSettings
from . import test_remote_bridge
from .fake_phone import FakePhone, ec
from .test_remote_bridge import World, until

USER = "local@skynet.local"
PHONE = "phone-1"
COMPUTER = "abcdefghijklmnopqrstuvwxyz234567"
TEST_SECRET = b"a-test-secret-for-the-ids"
# One marker for each source. None of them may reach the phone.
EMAIL = "marker.person@marker-mail.example"
# It is no key: only its form is the one of a key, so that the report must hide it.
FAKE_KEY = "sk-" + "MARKERKEY" * 3
MARKERS = ("MARKER", "marker.person", "marker-mail")
BUILT_IN = ("claude-code", "codex-cli", "antigravity", "kiro", "copilot", "opencode", "pi", "muse", "fx")
MENU = [
    CatalogModel(value="openrouter::openrouter/a/keyed", label="Keyed", provider="openrouter", byok_provider="openrouter", available=True),
    CatalogModel(value="lab::openai/local-1", label="local-1", provider="lab", byok_provider="lab", available=True),
    CatalogModel(value="anthropic/direct", label="Direct", provider="anthropic", byok_provider="anthropic", available=True),
    CatalogModel(
        value="openrouter/a/managed", label="a/managed", display_name="Managed", provider="openrouter", available=True,
        reasoning_efforts=["low", "high"], default_reasoning_effort="high",
    ),
]  # fmt: skip
LIMITS_BODY: dict[str, Any] = {
    "all_chats": True,
    "folders": [],
    "highest_mode": "auto",
    "groups": [{"group": "new_chat", "state": "allowed"}],
    "session_approval": False,
}


@pytest.fixture(autouse=True)
def _nothing_starts(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail each test that starts a program or opens a connection, also when the code hides the error.

    Args:
        monkeypatch: Pytest monkeypatch.

    Yields:
        Nothing.
    """
    tried: list[Any] = []

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        """Stop the test."""
        # It reads the name of a Mac and opens nothing. Without it the name of the host counts.
        if _args and _args[0][0] == "/usr/sbin/scutil":
            raise FileNotFoundError
        tried.append(_args)
        raise AssertionError("A program or a connection started.")

    # The look at the files of a turn starts Git. ``test_remote_changes.py`` tests it.
    monkeypatch.setattr(turn_changes, "look", lambda *_args: None)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield
    assert tried == []


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give the app an empty state folder, all built-in CLIs and nothing listed yet.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The state folder.
    """
    folder = tmp_path.resolve() / "state"
    folder.mkdir()
    (tmp_path / "bin").mkdir()
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(folder))
    monkeypatch.setattr(registry, "search_path", lambda: str(tmp_path / "bin"))
    monkeypatch.setattr(
        registry, "PROVIDERS", {key: value for key, value in registry.PROVIDERS.items() if key in BUILT_IN}
    )
    for name in ("_account_rows", "_last_models", "_installed"):
        monkeypatch.setattr(registry, name, {})
    for name in ("_signed_out", "_answered"):
        monkeypatch.setattr(registry, name, set())
    monkeypatch.setattr(antigravity_sign_in, "SIGN_IN", antigravity_sign_in.SignIn())
    monkeypatch.setattr(cli_quota, "_cache", {})
    monkeypatch.setattr(cli_quota, "_last_good", {})
    return folder


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    """Make a database with the tables of this feature.

    Args:
        tmp_path: Pytest's temporary directory.

    Returns:
        The engine.
    """
    made = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    names = ("agent_conversations", "remote_control_limits", "remote_control_folders", "remote_control_chats")
    more = ("remote_control_phones", BillingProviderKeyModel.__tablename__)
    Base.metadata.create_all(made, tables=[Base.metadata.tables[name] for name in names + more])
    return made


def _set_models(provider_id: str, models: list[ProviderModel], account: str = "first") -> None:
    """Set the last list of one account of a CLI whose models depend on the account.

    Args:
        provider_id: The CLI.
        models: Its models.
        account: The account.
    """
    rows = registry._menu_rows(registry.PROVIDERS[provider_id], None, models, {})
    registry._account_rows[provider_id, account] = rows


class Computer:
    """One computer with an approved project, two Codex accounts, two keys and models."""

    def __init__(self, engine: Engine, state: Path) -> None:
        """Fill the state.

        Args:
            engine: The database.
            state: The state folder.
        """
        self.engine, self.state = engine, state
        self.menu = list(MENU)
        self.project = state.parent / "MARKER-parent" / "project"
        self.project.mkdir(parents=True)
        (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(self.project)]))
        with Session(engine) as session, session.begin():
            session.add(RemoteControlLimitsModel(username=USER, enabled=True, max_mode="auto"))
            session.add(RemoteControlFolderModel(username=USER, id="folder-1", path=str(self.project)))
        self.add_key("openrouter", "verified", "My key")
        self.add_key("lab", "verified", f"key {FAKE_KEY}")
        self.accounts(
            CliAccount("first", "codex-cli", "", default=True, email=EMAIL),
            CliAccount("a" * 32, "codex-cli", "Work", paused=True),
        )
        model = ProviderModel("m1", "Model 1", efforts=("low", "high"))
        registry._installed.update(dict.fromkeys(BUILT_IN, True))
        registry._answered.update((name, "first" if name in registry.BY_ACCOUNT else "") for name in BUILT_IN)
        shared = [name for name in BUILT_IN if name not in registry.BY_ACCOUNT | {"antigravity"}]
        registry._last_models.update({name: [model] for name in shared})
        for name in registry.BY_ACCOUNT & set(BUILT_IN):
            _set_models(name, [model])

    def add_key(self, provider: str, status: str, label: str) -> None:
        """Save a key.

        Args:
            provider: Its provider.
            status: Its state.
            label: Its name.
        """
        with Session(self.engine) as session, session.begin():
            session.add(
                BillingProviderKeyModel(
                    username=USER, provider=provider, label=label, last4="cdef", secret_ciphertext=FAKE_KEY.encode(), status=status,
                    api_base="https://MARKER.example/v1" if provider == "lab" else None,
                )
            )  # fmt: skip

    def accounts(self, *rows: CliAccount) -> None:
        """Save the accounts. A CLI without one here has its first account only.

        Args:
            *rows: The accounts.
        """
        saved: dict[str, list[CliAccount]] = {"codex-cli": [], "claude-code": []}
        for row in rows:
            saved.setdefault(row.provider_id, []).append(row)
        cli_accounts._write(saved)

    def limit(self, **values: Any) -> None:
        """Change the limits of the phone.

        Args:
            **values: The columns.
        """
        with Session(self.engine) as session, session.begin():
            for name, value in values.items():
                setattr(session.get_one(RemoteControlLimitsModel, USER), name, value)

    def approve_clones(self) -> None:
        """Approve the repositories that Skynet clones."""
        (self.state / "clones").mkdir(exist_ok=True)
        with Session(self.engine) as session, session.begin():
            session.add(
                RemoteControlFolderModel(username=USER, id="clones", path=str(self.state / "clones"), kind="clones")
            )

    def clone(self, name: str, head: str = "ref: refs/heads/main\n") -> None:
        """Make a clone.

        Args:
            name: ``owner/name``.
            head: What its HEAD holds.
        """
        git = self.state / "clones" / name / ".git"
        git.mkdir(parents=True)
        (git / "HEAD").write_text(head)

    def chat(self, repository: str, branch: str | None, chat_id: str = "chat-1") -> None:
        """Store a chat about a repository.

        Args:
            repository: The repository.
            branch: The branch.
            chat_id: The id.
        """
        with Session(self.engine) as session, session.begin():
            session.add(
                AgentConversationModel(
                    id=chat_id, username=USER, title="Chat", repo_provider="github", repository=repository,
                    repo_branch=branch, created_at=datetime.now(UTC), updated_at=datetime.now(UTC),
                )
            )  # fmt: skip

    def read(self, computer_id: str = COMPUTER, secret: bytes = TEST_SECRET) -> Choices:
        """Read the choices.

        Args:
            computer_id: The id of the computer.
            secret: The secret for the ids.

        Returns:
            The choices now.
        """
        limits = policy.read_limits(self.engine, USER)
        return capabilities.read_choices(self.engine, limits, self.menu, computer_id=computer_id, secret=secret)

    def report(self) -> dict[str, Any]:
        """Make a report that the contract takes.

        Returns:
            The report.
        """
        made = capabilities.report(self.read(), name="Desk", app_version="1.0", limits=LIMITS_BODY)
        _check(made, CAPABILITIES)
        return made

    def body(self, **values: Any) -> dict[str, Any]:
        """Make the body of a start, with a managed model in the approved folder.

        Args:
            **values: Other values. ``None`` leaves a field out.

        Returns:
            A body that the contract takes.
        """
        body = {
            "client_turn_id": "turn-1", "text": "Hello", "model": "openrouter/a/managed", "fast": False,
            "plan_mode": False, "permission_mode": "auto", "language": "he", "time_zone": "Asia/Jerusalem",
            "folder_id": "folder-1", **values,
        }  # fmt: skip
        body = {name: value for name, value in body.items() if value is not None}
        _check(body, COMMANDS["new_chat.start"].body)
        return body

    def refusal(self, *, signed_in: Any = capabilities.known_sign_in, **values: Any) -> str:
        """Try choices that the computer refuses.

        Args:
            signed_in: Tells about sign-ins.
            **values: The values of the body.

        Returns:
            The code.
        """
        with pytest.raises(ChoiceError) as caught:
            capabilities.resolve(self.read(), self.body(**values), signed_in=signed_in)
        assert str(caught.value) == capabilities.REFUSALS[caught.value.reason]
        return caught.value.reason


@pytest.fixture
def computer(engine: Engine, state: Path) -> Computer:
    """Make the computer of a test.

    Args:
        engine: The database.
        state: The state folder.

    Returns:
        The computer.
    """
    return Computer(engine, state)


def _by(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    """Index rows.

    Args:
        rows: The rows.
        key: The field.

    Returns:
        The rows by the field.
    """
    return {row[key]: row for row in rows}


# --- The report ---


def test_each_provider_has_its_state(computer: Computer) -> None:
    """Each built-in CLI is there, and a state that nobody asked for is unknown."""
    registry._installed["kiro"] = False
    registry._signed_out.add(("copilot", "first"))
    clis = _by(computer.report()["clis"], "cli_id")
    assert tuple(clis) == tuple(registry.PROVIDERS)
    assert set(clis) == set(BUILT_IN)
    assert [name for name, cli in clis.items() if not cli["installed"]] == ["kiro"]
    assert all(cli["enabled"] for cli in clis.values())
    signed = {name: cli["signed_in"] for name, cli in clis.items()}
    assert signed == {**dict.fromkeys(BUILT_IN, "unknown"), "copilot": "no", "codex-cli": "yes"}


def test_the_report_of_a_new_process_starts_nothing(state: Path, engine: Engine) -> None:
    """With empty caches the CLIs have no models, and only Antigravity has its default row."""
    limits = policy.read_limits(engine, USER)
    choices = capabilities.read_choices(engine, limits, [], computer_id=COMPUTER, secret=TEST_SECRET)
    made = capabilities.report(choices, name="Desk", app_version="1.0", limits=LIMITS_BODY)
    _check(made, CAPABILITIES)
    assert made["models"] == []
    assert not any(cli["installed"] for cli in made["clis"])
    assert made["computer"]["sandbox"] == "unknown"
    (state.parent / "bin" / "agy").write_text("")
    (state.parent / "bin" / "agy").chmod(0o755)
    assert [row["value"] for cli in registry.known_clis() for row in cli.rows] == ["antigravity/default"]


def test_antigravity_state(computer: Computer) -> None:
    """Only an answer of the CLI itself says yes or no."""

    def state() -> str:
        """Return the state in the report."""
        return _by(computer.report()["clis"], "cli_id")["antigravity"]["signed_in"]

    assert state() == "unknown"
    antigravity_sign_in.SIGN_IN.lost(True)
    assert state() == "no"
    antigravity_sign_in.SIGN_IN.opened()
    assert state() == "yes"


async def test_a_listing_of_the_desk_fills_the_report(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """The report has the rows of the last list that answered. A failed list does not remove them."""
    provider = registry.PROVIDERS["muse"]
    answers = [[ProviderModel("new", "New")], [], SignedOutModels()]

    async def listed() -> list[ProviderModel]:
        """Give the next answer."""
        return answers.pop(0)

    monkeypatch.setattr(provider, "available", lambda: True)
    monkeypatch.setattr(provider, "list_models", listed)
    seen = []
    for _ in range(3):
        await registry.host_cli_listing(provider_id="muse")
        made = computer.report()
        models = [model["model"] for model in made["models"] if model.get("cli_id") == "muse"]
        seen.append((models, _by(made["clis"], "cli_id")["muse"]["signed_in"]))
    assert seen == [(["muse/new"], "unknown"), (["muse/new"], "unknown"), ([], "no")]


def test_a_sign_in_at_the_desk_drops_the_old_answer(computer: Computer) -> None:
    """An account that signs in again is not "signed out" any more."""
    registry._signed_out.add(("codex-cli", "a" * 32))
    cli_accounts.login_changed("codex-cli", "a" * 32)
    assert registry.known_sign_in("codex-cli", "a" * 32) is None


def test_who_pays(computer: Computer) -> None:
    """Each model names its payer. A model of a key that no chat can run is not there."""
    paid = {model["model"]: model["paid_by"] for model in computer.report()["models"]}
    assert paid["codex-cli/m1"] == paid["claude-code/m1"] == "cli_plan"
    assert paid["openrouter/a/managed"] == "skynet_credit"
    assert paid["openrouter::openrouter/a/keyed"] == paid["lab::openai/local-1"] == "own_key"
    assert "anthropic/direct" not in paid


def test_the_features_of_a_model(computer: Computer) -> None:
    """The features come from the menu rows."""
    models = _by(computer.report()["models"], "model")
    assert models["codex-cli/m1"] == {
        "model": "codex-cli/m1", "label": "Model 1", "paid_by": "cli_plan", "efforts": ["low", "high"], "fast": True,
        "permission_modes": [mode.value for mode in ChatMode], "plan_mode": True, "cli_id": "codex-cli",
    }  # fmt: skip
    managed = models["openrouter/a/managed"]
    assert (managed["label"], managed["default_effort"], managed["plan_mode"]) == ("Managed", "high", False)


def test_accounts_and_keys(computer: Computer) -> None:
    """An account has a name without its address, and a key has its last characters only."""
    computer.add_key("other", "invalid", "Old")
    made = computer.report()
    accounts = [(row["cli_id"], row["name"], row["default"], row["paused"]) for row in made["accounts"]]
    assert accounts == [
        ("claude-code", "Claude Code 1", True, False),
        ("codex-cli", "Codex 1", True, False),
        ("codex-cli", "Work", False, True),
        ("opencode", "OpenCode 1", True, False),
        ("pi", "Pi 1", True, False),
        ("fx", "fx 1", True, False),
    ]
    keys = {row["provider"]: (row["label"], row["last4"], row["state"]) for row in made["saved_keys"]}
    assert keys == {
        "openrouter": ("My key", "cdef", "ok"),
        "lab": ("lab", "cdef", "ok"),
        "other": ("Old", "cdef", "refused"),
    }


@pytest.mark.parametrize(
    ("used", "age", "reset", "left"),
    [(10, 0, None, "ok"), (85, 0, None, "low"), (100, 9999, None, "used_up"), (10, 9999, None, "unknown"),
     (100, 0, "2001-01-01T00:00:00+00:00", "unknown")],
)  # fmt: skip
def test_quota(computer: Computer, used: float, age: float, reset: str | None, left: str) -> None:
    """An old answer counts only for a limit that is used up, and no answer counts after its reset."""
    window = {"window": "5h", "used_percent": used, "resets_at": reset}
    cli_quota._last_good["codex"] = (time.monotonic() - age, cli_quota._quota("ok", [window]))
    rows = [row for row in computer.report()["accounts"] if row["cli_id"] == "codex-cli"]
    assert [row["quota"] for row in rows] == [left, "unknown"]


def test_an_account_says_when_it_works_again(computer: Computer) -> None:
    """The time is the last reset of the limits that are used up. A pause of the person has no end."""
    windows = [
        {"window": name, "used_percent": used, "resets_at": f"21{year}-01-01T00:00:00+00:00"}
        for name, used, year in (("5h", 100, "01"), ("7d", 100, "02"), ("7d", 50, "03"))
    ]
    for key in ("codex", f"codex-cli@{'a' * 32}"):
        cli_quota._last_good[key] = (time.monotonic(), cli_quota._quota("ok", windows))
    first, paused = (row for row in computer.report()["accounts"] if row["cli_id"] == "codex-cli")
    assert first["paused_until"] == int(datetime(2102, 1, 1, tzinfo=UTC).timestamp() * 1000)
    assert paused["paused"]
    assert "paused_until" not in paused


def test_the_default_model_can_run(computer: Computer) -> None:
    """The default is the first model of the menu that can run."""
    assert computer.report()["default_model"] == "claude-code/m1"
    registry._signed_out.add(("claude-code", "first"))
    assert computer.report()["default_model"] == "codex-cli/m1"
    registry._installed.clear()
    assert computer.report()["default_model"] == "openrouter::openrouter/a/keyed"


def test_the_models_of_a_present_chat(computer: Computer) -> None:
    """A chat stays with its CLI or with Skynet's own agent, and its present model has the id of the report."""
    path = "pi/Users/MARKER/m.gguf"
    _set_models("pi", [ProviderModel(path.removeprefix("pi/"), "m")])
    choices = computer.read()
    cli = capabilities.chat_models(choices, path)
    assert [row["model"] for row in cli["models"]] == [cli["model"]]
    assert choices.models[cli["model"]].value == path
    assert "MARKER" not in json.dumps(cli)
    own = capabilities.chat_models(choices, "openrouter/a/managed")
    assert own["model"] == "openrouter/a/managed"
    assert {row["paid_by"] for row in own["models"]} == {"skynet_credit", "own_key"}
    assert "model" not in capabilities.chat_models(choices, None)
    for found in (cli, own):
        _check({"permission_mode": "auto", "plan_mode": False, "fast": False, **found}, CONTROLS)


def test_a_refusal_of_a_limit_has_the_reason_of_the_phone(computer: Computer) -> None:
    """The bridge asks the limits before the handler, and the phone still learns what to change."""
    place = {"folder_id": None, "repository": {"repository_id": "r", "branch": "main"}}
    cases: list[tuple[Any, dict[str, Any], Code, str]] = [
        ("folder", {}, Code.FAILED, "folder_not_allowed"),
        ("folder", place, Code.FAILED, "repository_not_allowed"),
        ("mode", {}, Code.NOT_ALLOWED, "mode_above_limit"),
        ("mode", {"permission_mode": "full_access"}, Code.NOT_ALLOWED, "full_access_off"),
        ("off", {}, Code.NOT_ALLOWED, ""),
    ]
    for limit, values, code, reason in cases:
        result = new_chat.limit_refused(LimitError(limit), computer.body(**values))
        assert (result.code, result.reason) == (code, reason)


def test_the_sandbox_state(computer: Computer) -> None:
    """The report has the setting of the last message from the desk."""
    command_sandbox.remember(True)
    assert computer.report()["computer"]["sandbox"] == "on"
    command_sandbox.remember(False)
    assert computer.report()["computer"]["sandbox"] == "off"


def test_nothing_private_is_in_the_report(computer: Computer) -> None:
    """A marker in each source does not reach the phone, also not in a label."""
    folder = f"/Users/MARKER person/models/{'x' * 5}.gguf"
    computer.accounts(
        CliAccount("first", "codex-cli", EMAIL, default=True, email=EMAIL),
        CliAccount("b" * 32, "codex-cli", f"me {FAKE_KEY}"),
    )
    computer.add_key(f"p{FAKE_KEY}", "verified", f"{EMAIL}")
    computer.add_key("third", "verified", f"/home/MARKER/{'y' * 4}")
    computer.menu += [
        # The catalog takes the first "/" of a path away.
        CatalogModel(value=f"lab::openai/{folder[1:]}", label=folder[1:], provider="lab", byok_provider="lab", available=True),
        CatalogModel(value=f"lab::openai/{EMAIL}/m", label=f"{EMAIL}/m", provider="lab", byok_provider="lab", available=True),
        CatalogModel(value=f"lab::openai/{FAKE_KEY}", label=FAKE_KEY, provider="lab", byok_provider="lab", available=True),
    ]  # fmt: skip
    _set_models("pi", [
        ProviderModel(folder, folder), ProviderModel(r"C:\Users\MARKER\m.gguf", r"C:\Users\MARKER\m.gguf"),
        ProviderModel("big[1m]", "Big"),
    ])  # fmt: skip
    with Session(computer.engine) as session, session.begin():
        mailbox = computer.state.parent / EMAIL
        mailbox.mkdir()
        session.add(RemoteControlFolderModel(username=USER, id="folder-2", path=str(mailbox)))
    picked = [str(computer.project), str(mailbox)]
    (computer.state / PICKED_FOLDERS_FILE).write_text(json.dumps(picked))
    made = capabilities.report(computer.read(), name=f"{EMAIL}", app_version="1.0", limits=LIMITS_BODY)
    text = _dump(made, CAPABILITIES).decode()
    for marker in (*MARKERS, "/Users/", "/home/", str(computer.state.parent), "a" * 32, "b" * 32, PHONE, USER):
        assert marker not in text
    assert [row["name"] for row in made["limits"]["folders"]] == ["project", "Folder"]
    labels = [model["label"] for model in made["models"]]
    assert labels.count("xxxxx.gguf") == 2
    assert "m.gguf" in labels
    # Each of these models still runs with its real value.
    real = {model.value for model in computer.read().models.values()}
    assert {f"pi/{folder}", "pi/big[1m]", f"lab::openai/{folder[1:]}"} <= real


@pytest.mark.parametrize(
    "root",
    ["/data", "/media", "/usr", "/workspace", "/models", "/nix", "/vault", "/Users", "/home", "~", "D:", "file:///srv",
     r"\\server\share", "../up"],
)  # fmt: skip
def test_no_part_of_a_path_but_the_last_reaches_the_phone(computer: Computer, root: str) -> None:
    """A model id or label has a known form, or the phone gets an opaque id and the last part of the text."""
    paths = [f"{root}/MARKER/dir/x.gguf", f"{root}/MARKER/x.gguf", f"{root}\\MARKER\\x.gguf", f"MARKER{root}/x.gguf"]
    paths += [f"%2Fdata%2FMARKER%2Fx.gguf{root}/x.gguf"]
    # The catalog takes the first "/" away.
    names = [name for path in paths for name in (path, path.lstrip("/"))]
    texts = [text for name in names for text in (name, f"Llama [{name}]", f"a;{name}", f"a|{name}", f"a,{name}")]
    computer.menu += [
        CatalogModel(value=f"lab::openai/{text}", label=text, provider="lab", byok_provider="lab", available=True)
        for text in texts
    ]
    _set_models("pi", [ProviderModel(text, text) for text in texts])
    computer.add_key("third", "verified", f"{root}/MARKER/x.gguf")
    computer.accounts(CliAccount("first", "codex-cli", f"{root}/MARKER/work", default=True))
    made = capabilities.report(computer.read(), name=f"{root}/MARKER/desk", app_version="1.0", limits=LIMITS_BODY)
    text = _dump(made, CAPABILITIES).decode()
    assert "MARKER" not in text
    rows = [*made["models"], *made["saved_keys"], *made["accounts"], made["computer"]]
    names = [row[field] for row in rows for field in ("model", "label", "name") if field in row]
    assert not [name for name in names if root in name or root.lstrip("/") + "/" in name]
    for model in made["models"]:
        assert re.fullmatch(r"c[0-9a-f]{32}|[^/\\]+/[^/\\]+|(openrouter::)?openrouter/a/[a-z]+", model["model"])
        assert not re.search(r"[/\\]", model["label"])
    assert "x.gguf" in {model["label"] for model in made["models"]}


def test_a_name_with_an_organization_is_opaque_on_an_own_endpoint(computer: Computer) -> None:
    """Nobody can tell ``org/name`` from the path ``/org/name`` there. The catalog of OpenRouter has no paths."""
    computer.menu.append(
        CatalogModel(value="lab::openai/org/big", label="org/big", provider="lab", byok_provider="lab", available=True)
    )
    choices = computer.read()
    [big] = [model for model in choices.models.values() if model.value == "lab::openai/org/big"]
    assert (big.id.startswith("c"), big.label) == (True, "big")
    assert {"openrouter/a/managed", "openrouter::openrouter/a/keyed", "lab::openai/local-1"} <= set(choices.models)
    # A key of OpenRouter with an own endpoint is no catalog.
    with Session(computer.engine) as session, session.begin():
        row = session.query(BillingProviderKeyModel).filter_by(provider="openrouter").one()
        row.api_base = "https://proxy.example/v1"
    assert "openrouter::openrouter/a/keyed" not in computer.read().models


def test_a_model_names_the_key_that_pays(computer: Computer) -> None:
    """The id is the one of the saved key, and only a model of a key has it."""
    computer.add_key("lab", "invalid", "Old")
    made = computer.report()
    keys = {row["key_id"]: (row["provider"], row["state"]) for row in made["saved_keys"]}
    paying = {model["model"]: keys[model["key_id"]] for model in made["models"] if "key_id" in model}
    assert paying == {"openrouter::openrouter/a/keyed": ("openrouter", "ok"), "lab::openai/local-1": ("lab", "ok")}
    assert all(("key_id" in model) == (model["paid_by"] == "own_key") for model in made["models"])


@pytest.mark.parametrize("cli", ["codex-cli", "pi"])
def test_the_models_of_each_account(computer: Computer, cli: str) -> None:
    """The account decides its models. The report has all of them, and the start checks the account."""
    second = CliAccount("b" * 32, cli, "Second")
    computer.accounts(
        CliAccount("first", cli, "Main", default=True),
        second,
        CliAccount("d" * 32, cli, "Paused", paused=True),
    )
    for account, name in ((second.id, "m2"), ("d" * 32, "m3"), ("e" * 32, "m4")):
        _set_models(cli, [ProviderModel(name, name)], account)

    def listed() -> list[str]:
        """Return the models of the CLI in the report."""
        return [row["model"] for row in computer.report()["models"] if row.get("cli_id") == cli]

    # Nobody can use a paused account, and the last one is gone.
    assert listed() == [f"{cli}/m1", f"{cli}/m2"]
    chosen = _account_id(computer, "Second")
    assert computer.refusal(model=f"{cli}/m1", account_id=chosen) == "model_not_found"
    assert computer.refusal(model=f"{cli}/m2") == "model_not_found"
    choice = capabilities.resolve(computer.read(), computer.body(model=f"{cli}/m2", account_id=chosen))
    assert choice.account == second
    # Only another account was listed: its models are there, and an account with no list can try.
    del registry._account_rows[cli, "first"]
    assert listed() == [f"{cli}/m2"]
    assert capabilities.resolve(computer.read(), computer.body(model=f"{cli}/m2"))
    # A list that failed is empty, and is no answer about the account.
    registry._account_rows[cli, "first"] = []
    assert capabilities.resolve(computer.read(), computer.body(model=f"{cli}/m2"))


def test_the_error_texts_are_fixed(computer: Computer) -> None:
    """No text of a refusal can hold a value, and each code has the form of the contract."""
    for reason, text in capabilities.REFUSALS.items():
        assert re.fullmatch(r"[a-z_]{1,64}", reason)
        assert "{" not in text
        assert "%" not in text
    assert capabilities.REFUSALS["cli_signed_out"] == "Sign in on your computer."


def test_a_very_large_computer_fits(computer: Computer) -> None:
    """The lists stop at the limits of the contract, and the answer fits into one message."""
    wide = "ש" * 400
    _set_models("pi", [ProviderModel(f"m{index}", f"{wide}{index}") for index in range(2500)])
    computer.approve_clones()
    for index in range(1050):
        computer.clone(f"owner/repository-{index}", f"ref: refs/heads/{'b' * 250}\n")
    for index in range(250):
        computer.add_key(f"p{index}", "verified", wide)
    made = computer.report()
    assert (len(made["models"]), len(made["repositories"]), len(made["saved_keys"])) == (2000, 1000, 200)
    assert to_parts(_dump(made, CAPABILITIES))


# --- What a CLI does with a text into its turn ---


def test_the_steer_support_of_each_cli(computer: Computer) -> None:
    """The report says what the code of each provider does. No CLI here ends its running tool for a text."""
    steers = {cli["cli_id"]: cli["steer"] for cli in computer.report()["clis"]}
    assert steers == {**dict.fromkeys(BUILT_IN, "into_turn"), "kiro": "none", "copilot": "none"}


async def test_a_cli_with_no_steer_takes_no_text() -> None:
    """``none`` is true: the session refuses the text, and the message then waits for the next turn."""
    for name in ("kiro", "copilot"):
        assert await registry.PROVIDERS[name].create().steer("text") is False


@pytest.mark.parametrize("name", ["codex-cli", "muse"])
async def test_a_text_during_a_requested_compaction_stops_nothing(name: str) -> None:
    """The session refuses the text and sends nothing to the CLI, so the compaction and the text both stay."""
    session: Any = registry.PROVIDERS[name].create()
    session._turn_id = session._thread_id = "turn"
    session._compacting = True

    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Fail on each request."""
        raise AssertionError("A request went to the CLI.")

    session._request = session._command = refuse
    assert await session.steer("text") is False


async def test_pi_refuses_a_text_during_a_compaction_with_no_harm() -> None:
    """Pi answers with an error then, and the text goes back to wait."""
    session: Any = registry.PROVIDERS["pi"].create()
    session._in_turn = True
    sent: list[dict[str, Any]] = []

    async def answer(command: dict[str, Any], *_args: Any, **_kwargs: Any) -> None:
        """Refuse the prompt."""
        sent.append(command)
        raise importlib.import_module("core.local.chat_providers.pi").PiRpcError("compacting")

    session._request = answer
    assert await session.steer("text") is False
    assert [command["type"] for command in sent] == ["prompt"]


# --- The state of the model lists ---


def test_the_state_of_the_model_lists(computer: Computer) -> None:
    """A list that nobody read is ``unknown``, and ``loading`` while the desk reads it. Antigravity waits for a person."""
    assert computer.report()["models_state"] == "ready"
    registry._answered.remove(("antigravity", ""))
    assert computer.report()["models_state"] == "ready"
    registry._answered.remove(("muse", ""))
    assert computer.report()["models_state"] == "unknown"
    registry._listing["muse"] += 1
    assert computer.report()["models_state"] == "loading"
    registry._listing.clear()
    # A CLI that is not installed has no list.
    registry._installed["muse"] = False
    assert computer.report()["models_state"] == "ready"
    # Without the catalog of Skynet credit, the models of the server are missing.
    computer.menu = [row for row in computer.menu if row.byok_provider]
    assert computer.report()["models_state"] == "unknown"


def test_a_codex_account_with_no_list_is_not_ready(computer: Computer) -> None:
    """The plan of each account has its own models, so one list does not speak for the other account."""
    first, second = CliAccount("first", "codex-cli", "", default=True), CliAccount("b" * 32, "codex-cli", "Work")
    computer.accounts(first, second)
    assert computer.report()["models_state"] == "unknown"
    registry._answered.add(("codex-cli", second.id))
    assert computer.report()["models_state"] == "ready"


async def test_the_list_of_another_claude_account_keeps_the_rows_of_the_default(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart the phone sees what the default account can do."""
    provider = registry.PROVIDERS["claude-code"]
    monkeypatch.setattr(provider, "available", lambda: True)
    monkeypatch.setattr(provider, "list_account_models", lambda *_: asyncio.sleep(0, [ProviderModel("m", "M")]))
    monkeypatch.setattr(registry, "_claude_folder", lambda account: {"account": account or "default"})
    real = registry._menu_rows

    def menu_rows(*args: Any) -> list[dict[str, Any]]:
        """Show the account of the folder in each row."""
        return [{**row, "capabilities": [args[3].get("account", "")]} for row in real(*args[:3], {})]

    monkeypatch.setattr(registry, "_menu_rows", menu_rows)
    rows, _ = await registry.host_cli_listing(provider_id="claude-code", claude_account="c" * 32)
    assert rows[0]["capabilities"] == ["c" * 32]
    assert registry._kept_rows()["claude-code"][""][0]["capabilities"] == ["default"]


async def test_the_models_stay_after_a_restart(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new process has the lists of the last one, says that they are old, and can start with the default model."""
    provider, codex = registry.PROVIDERS["claude-code"], registry.PROVIDERS["codex-cli"]
    seen: list[str] = []

    async def listed(*_args: Any) -> list[ProviderModel]:
        """Answer with one model, and note the state during the list."""
        seen.append(computer.report()["models_state"])
        return [ProviderModel("kept", "Kept", efforts=("low",), modes=(ChatMode.SUPERVISED,))]

    for one in (provider, codex):
        monkeypatch.setattr(one, "available", lambda: True)
        monkeypatch.setattr(one, "list_models", listed)
    registry._answered.difference_update((("claude-code", ""), ("codex-cli", "first")))
    for name in ("claude-code", "codex-cli"):
        await registry.host_cli_listing(provider_id=name)
    assert seen[0] == "loading"

    def restart() -> None:
        """Forget everything of the process."""
        for part in (registry._last_models, registry._account_rows, registry._answered, registry._installed):
            part.clear()
        for binary in ("claude", "codex"):
            program = computer.state.parent / "bin" / binary
            program.write_text("")
            program.chmod(0o755)

    restart()
    made = computer.report()
    assert (made["models_state"], made["default_model"]) == ("unknown", "claude-code/kept")
    models = _by(made["models"], "model")
    assert models["claude-code/kept"]["permission_modes"] == ["supervised"]
    assert "codex-cli/kept" in models
    for model in ("claude-code/kept", "codex-cli/kept"):
        assert capabilities.resolve(computer.read(), computer.body(model=model, permission_mode="supervised"))
    # A list that fails does not remove them.
    monkeypatch.setattr(provider, "list_models", lambda: asyncio.sleep(0, []))
    await registry.host_cli_listing(provider_id="claude-code")
    assert "claude-code/kept" in _by(computer.report()["models"], "model")
    assert computer.report()["models_state"] == "unknown"


@pytest.mark.parametrize(
    "text",
    ["broken", "[]", '{"claude-code": []}', '{"claude-code": {"": [{"value": "claude-code/x"}]}}',
     '{"claude-code": {"": [{"value": "pi/x", "label": "x", "reasoning_efforts": [], "capabilities": [], "modes": []}]}}'],
)  # fmt: skip
def test_a_damaged_list_file_counts_as_none(computer: Computer, text: str) -> None:
    """The report works without the file, and the next list writes it again."""
    file = computer.state / "chat-providers" / registry.KEPT_FILE
    file.parent.mkdir(exist_ok=True)
    file.write_text(text)
    registry._last_models.clear()
    assert not [model for model in computer.report()["models"] if model.get("cli_id") == "claude-code"]


def test_images_only_when_the_catalog_knows(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI and an own endpoint do not say if a model reads images, so the field is absent."""
    seeing = {"supports_vision": True}
    # LiteLLM has this model and says nothing about images.
    unknown = computer.menu[0].model_copy(update={"value": "openrouter::openrouter/a/unknown"})
    monkeypatch.setitem(litellm.model_cost, "openrouter/a/unknown", {"litellm_provider": "openrouter", "mode": "chat"})
    computer.menu = [row.model_copy(update=seeing if row.value.endswith("managed") else {}) for row in computer.menu]
    computer.menu.append(unknown)
    models = _by(computer.report()["models"], "model")
    assert models["openrouter/a/managed"]["images"] is True
    assert models["openrouter::openrouter/a/keyed"]["images"] is False
    assert "images" not in models["openrouter::openrouter/a/unknown"]
    assert "images" not in models["lab::openai/local-1"]
    assert "images" not in models["codex-cli/m1"]


# --- The ids ---


def test_ids_stay_and_belong_to_one_computer_and_account(computer: Computer) -> None:
    """Two reports have the same ids. Another computer, secret or user has other ones."""
    computer.approve_clones()
    computer.clone("owner/repo")

    def ids(choices: Choices) -> set[str]:
        """Collect the made ids."""
        return {*choices.accounts, *choices.keys, *choices.repositories}

    first = computer.read()
    assert len(ids(first)) == 9
    assert ids(first) == ids(computer.read())
    assert not ids(first) & ids(computer.read(computer_id="other"))
    assert not ids(first) & ids(computer.read(secret=b"other"))
    moved = replace(policy.read_limits(computer.engine, USER), username="other")
    other = capabilities.read_choices(computer.engine, moved, [], computer_id=COMPUTER, secret=TEST_SECRET)
    assert not ids(first) & ids(other)
    foreign = next(iter(computer.read(computer_id="other").accounts))
    assert computer.refusal(model="codex-cli/m1", account_id=foreign) == "account_not_found"


# --- The choices of a start ---


def _account_id(computer: Computer, name: str) -> str:
    """Find the id of an account.

    Args:
        computer: The computer.
        name: The name in the report.

    Returns:
        The id.
    """
    return next(row["account_id"] for row in computer.report()["accounts"] if row["name"] == name)


def test_real_values(computer: Computer) -> None:
    """The ids become the folder, the model and the account."""
    body = computer.body(
        model="codex-cli/m1", account_id=_account_id(computer, "Codex 1"), effort="high", plan_mode=True, fast=True
    )
    choice = capabilities.resolve(computer.read(), body)
    assert choice.account is not None
    assert choice.account.id == "first"
    assert (choice.folder, choice.model.value, choice.model.paid_by) == (
        str(computer.project),
        "codex-cli/m1",
        "cli_plan",
    )
    assert (choice.effort, choice.plan, choice.fast, choice.mode) == ("high", True, True, ChatMode.AUTO)
    # Without an account the default one pays.
    assert capabilities.resolve(computer.read(), computer.body(model="codex-cli/m1")).account == choice.account
    assert capabilities.resolve(computer.read(), computer.body()).account is None


def test_refused_folders(computer: Computer, tmp_path: Path) -> None:
    """Only a folder in the limits that the app knows can be the place of a chat."""
    assert computer.refusal(folder_id="unknown") == "folder_not_allowed"
    choices = computer.read()
    raw = {**computer.body(), "folder_id": str(computer.project)}
    with pytest.raises(ChoiceError, match="not approved"):
        capabilities.resolve(choices, raw)
    # The entry for the clones is no folder for a chat.
    computer.approve_clones()
    assert computer.refusal(folder_id="clones") == "folder_not_allowed"
    assert "clones" not in _by(computer.report()["limits"]["folders"], "folder_id")
    # The person took the folder out of the app.
    (computer.state / PICKED_FOLDERS_FILE).write_text("[]")
    assert computer.refusal() == "folder_not_allowed"


def test_a_folder_that_a_link_replaced_is_refused(computer: Computer, tmp_path: Path) -> None:
    """The check looks at the disk again."""
    computer.project.rmdir()
    computer.project.symlink_to(tmp_path)
    assert computer.refusal() == "folder_not_allowed"


def test_refused_modes(computer: Computer) -> None:
    """A mode above the limit is refused, and full access has its own switch."""
    assert computer.refusal(permission_mode="full_access") == "full_access_off"
    computer.limit(max_mode="supervised")
    assert computer.refusal(permission_mode="auto_accept_edits") == "mode_above_limit"
    computer.limit(full_access=True)
    assert capabilities.resolve(computer.read(), computer.body(permission_mode="full_access")).mode == "full_access"


def test_refused_accounts(computer: Computer) -> None:
    """A paused account, an account of another CLI and an account for a model without one are refused."""
    work = _account_id(computer, "Work")
    assert computer.refusal(model="codex-cli/m1", account_id=work) == "account_paused"
    assert computer.refusal(model="claude-code/m1", account_id=work) == "account_not_found"
    assert computer.refusal(account_id=work) == "account_not_found"
    assert computer.refusal(model="codex-cli/m1", account_id="a" * 32) == "account_not_found"
    (computer.state / "cli-accounts" / "accounts.json").write_text("broken")
    assert computer.refusal(model="codex-cli/m1") == "account_not_found"


def test_refused_clis(computer: Computer) -> None:
    """A missing CLI and a sign-in that is gone are refused. An unknown sign-in can try, but not with Antigravity."""
    assert capabilities.resolve(computer.read(), computer.body(model="muse/m1")).account is None
    registry._signed_out.add(("muse", "first"))
    assert computer.refusal(model="muse/m1") == "cli_signed_out"
    assert computer.refusal(model="codex-cli/m1", signed_in=lambda *_: False) == "cli_signed_out"
    assert computer.refusal(model="antigravity/default") == "cli_signed_out"
    antigravity_sign_in.SIGN_IN.opened()
    assert capabilities.resolve(computer.read(), computer.body(model="antigravity/default"))
    choices = computer.read()
    off = replace(choices, clis=tuple(replace(cli, enabled=False) for cli in choices.clis))
    with pytest.raises(ChoiceError) as caught:
        capabilities.resolve(off, computer.body(model="codex-cli/m1"))
    assert caught.value.reason == "model_not_found"


def test_refused_models_and_options(computer: Computer) -> None:
    """A model and an option must be in the report, and the key of a model must work."""
    assert computer.refusal(model="openrouter/b/unknown") == "model_not_found"
    assert computer.refusal(model="anthropic/direct") == "model_not_found"
    assert computer.refusal(effort="max") == "model_not_found"
    assert computer.refusal(fast=True) == "model_not_found"
    assert computer.refusal(plan_mode=True) == "model_not_found"
    registry._last_models["muse"] = [ProviderModel("m1", "M", modes=(ChatMode.SUPERVISED,))]
    assert computer.refusal(model="muse/m1") == "model_not_found"
    with Session(computer.engine) as session, session.begin():
        session.query(BillingProviderKeyModel).filter_by(provider="lab").update({"status": "invalid"})
    assert computer.refusal(model="lab::openai/local-1") == "key_not_working"


# --- Repositories ---


def test_repositories_need_their_own_entry(computer: Computer) -> None:
    """Without the entry for the clones there is no repository, and an old id does not work."""
    computer.clone("owner/repo")
    assert computer.report()["repositories"] == []
    old = {"repository_id": "c" * 33, "branch": "main"}
    assert computer.refusal(folder_id=None, repository=old) == "repository_not_allowed"


def test_repositories_and_branches(computer: Computer) -> None:
    """A clone has the branch that it is on. Another repository has the branches of the user's chats."""
    computer.approve_clones()
    computer.clone("owner/repo", "ref: refs/heads/feat/one\n")
    computer.clone("owner/detached", "0" * 40)
    computer.chat("Owner/Repo", "main")
    computer.chat("owner/later", "dev", "chat-2")
    computer.chat("owner/no-branch", None, "chat-3")
    rows = _by(computer.report()["repositories"], "name")
    assert {name: row["branches"] for name, row in rows.items()} == {"owner/later": ["dev"], "Owner/Repo": ["feat/one"]}
    assert not any("default_branch" in row for row in rows.values())
    wanted = {"repository_id": rows["owner/later"]["repository_id"], "branch": "dev"}
    choice = capabilities.resolve(computer.read(), computer.body(folder_id=None, repository=wanted))
    assert (choice.repository, choice.branch) == ("owner/later", "dev")
    assert choice.folder == str(computer.state / "clones" / "owner" / "later")
    limits = policy.read_limits(computer.engine, USER)
    for repository_id, folder in ((wanted["repository_id"], choice.folder), ("c" * 33, None)):
        found = capabilities.repository_folder(
            computer.engine, limits, repository_id, computer_id=COMPUTER, secret=TEST_SECRET
        )
        assert found == folder
    assert computer.refusal(folder_id=None, repository={**wanted, "branch": "main"}) == "branch_not_found"


def _hide(computer: Computer, chat_id: str) -> None:
    """Take a chat out of the phone.

    Args:
        computer: The computer.
        chat_id: The chat.
    """
    with Session(computer.engine) as session, session.begin():
        session.add(RemoteControlChatModel(conversation_id=chat_id, username=USER, allowed=False))


@pytest.mark.parametrize("cloned", [True, False])
def test_a_repository_of_a_hidden_chat_is_not_told(computer: Computer, cloned: bool) -> None:
    """A repository whose only chats are hidden is not in the report, and an old id does not start a chat."""
    computer.approve_clones()
    if cloned:
        computer.clone("owner/secret")
        computer.clone("owner/extra")
    computer.chat("Owner/Secret", "main")
    with Session(computer.engine) as session, session.begin():
        row = session.get_one(AgentConversationModel, "chat-1")
        row.extra_repositories = [{"repository": "owner/extra", "repo_branch": None}]
    before = computer.report()["repositories"]
    assert [row["name"] for row in before] == (["owner/extra", "Owner/Secret"] if cloned else ["Owner/Secret"])
    _hide(computer, "chat-1")
    assert computer.report()["repositories"] == []
    old = {"repository_id": before[-1]["repository_id"], "branch": "main"}
    assert computer.refusal(folder_id=None, repository=old) == "repository_not_allowed"
    limits = policy.read_limits(computer.engine, USER)
    found = capabilities.repository_folder(
        computer.engine, limits, old["repository_id"], computer_id=COMPUTER, secret=TEST_SECRET
    )
    assert found is None
    # One chat that the phone may see is enough.
    computer.chat("owner/secret", "main", "chat-2")
    assert [row["name"] for row in computer.report()["repositories"]] == ["owner/secret"]


def test_the_entry_for_the_clones_covers_a_clone_with_no_chat(computer: Computer) -> None:
    """The person approved all repositories that Skynet clones, and hid no chat of this one."""
    computer.approve_clones()
    computer.clone("owner/alone")
    computer.limit(all_chats=False)
    assert [row["name"] for row in computer.report()["repositories"]] == ["owner/alone"]


# --- The start ---


class Desk:
    """The chat side of a start: it stores a chat and counts what ran."""

    def __init__(self, computer: Computer) -> None:
        """Keep the computer.

        Args:
            computer: The computer.
        """
        self.computer = computer
        self.started: list[NewChat] = []
        self.synced = 0
        self.on_sync: Callable[[], None] = lambda: None
        self.error: Exception | None = None
        self.cloned: list[str | None] = []
        self.has_branch = True
        self.steps: list[str] = []

    async def start(self, chat: NewChat) -> None:
        """Store the chat as the chat route does.

        Args:
            chat: The start.
        """
        await asyncio.sleep(0.02)
        if self.error:
            raise self.error
        self.started.append(chat)
        self.computer.chat("owner/any", "main", chat.chat_id)

    def sync(self) -> None:
        """Count a key sync."""
        self.synced += 1
        self.on_sync()

    async def run(self, body: dict[str, Any], phone: str = PHONE) -> Any:
        """Run a start.

        Args:
            body: The body.
            phone: The phone.

        Returns:
            The result, which the contract takes.
        """
        steps = Steps(
            read=self.computer.read,
            is_stored=lambda chat_id: new_chat.is_stored(self.computer.engine, USER, chat_id),
            sync_keys=self.sync,
            start=self.start,
            signed_in=capabilities.known_sign_in,
            clone=lambda choice: self.cloned.append(choice.repository),
            check_limits=lambda: None,
            has_branch=lambda _choice: self.has_branch,
            tell=self.steps.append,
        )
        result = await new_chat.start_chat(USER, phone, body, steps)
        if result.code == Code.OK:
            _check(dict(result.body), COMMANDS["new_chat.start"].result)
        return result


@pytest.fixture
def desk(computer: Computer) -> Desk:
    """Make the chat side.

    Args:
        computer: The computer.

    Returns:
        The chat side.
    """
    return Desk(computer)


async def test_one_turn_id_starts_one_chat(desk: Desk) -> None:
    """Two copies at the same time and one after a restart give the same chat. Another phone gets its own."""
    body = desk.computer.body()
    first, second = await asyncio.gather(desk.run(body), desk.run(body))
    new_chat._starts.clear()
    third = await desk.run(body)
    assert first.body == second.body == third.body
    assert len(desk.started) == 1
    assert (desk.started[0].chat_id, desk.started[0].turn_id) == (first.body["chat_id"], first.body["turn_id"])
    assert (await desk.run(body, "phone-2")).body["chat_id"] != first.body["chat_id"]


async def test_the_keys_sync_before_a_turn_on_a_key(desk: Desk) -> None:
    """A CLI chat and a credit chat need no sync. A key that is new on the phone works after it."""
    for turn, model in enumerate(("codex-cli/m1", "openrouter/a/managed")):
        await desk.run(desk.computer.body(model=model, client_turn_id=f"a{turn}"))
    assert desk.synced == 0
    await desk.run(desk.computer.body(model="lab::openai/local-1", client_turn_id="b"))
    assert desk.synced == 1

    def arrive() -> None:
        """Bring the new key and its model."""
        desk.computer.add_key("fresh", "verified", "Fresh")
        desk.computer.menu.append(
            CatalogModel(value="fresh::openai/x", label="x", provider="fresh", byok_provider="fresh", available=True)
        )

    desk.on_sync = arrive
    assert (await desk.run(desk.computer.body(model="fresh::openai/x", client_turn_id="c"))).code == Code.OK
    assert [chat.choice.model.paid_by for chat in desk.started] == ["cli_plan", "skynet_credit", "own_key", "own_key"]


async def test_the_sync_waits_for_another_one(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sync that runs already ends before the turn starts."""
    monkeypatch.setattr(byok_sync, "sync_keys", lambda *_: False)
    monkeypatch.setattr(byok_sync, "_running", True)
    wait = asyncio.create_task(asyncio.to_thread(new_chat.sync_keys, computer.engine, USER))
    await asyncio.sleep(0.15)
    assert not wait.done()
    monkeypatch.setattr(byok_sync, "_running", False)
    await asyncio.wait_for(wait, 5)


async def test_a_refused_start_does_no_work(desk: Desk) -> None:
    """The phone gets the code and the text, and the same turn id can start a chat later."""
    refused = await desk.run(desk.computer.body(permission_mode="full_access"))
    assert (refused.code, refused.reason) == (Code.NOT_ALLOWED, "full_access_off")
    assert refused.message == capabilities.REFUSALS["full_access_off"]
    assert not desk.started
    assert (await desk.run(desk.computer.body(text="Another text"))).code == Code.OK


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (DomainError("billing.insufficient_funds", status=402), "no_credit"),
        (DomainError("agent.media.changed", status=409), "start_failed"),
        (RepoFetchError("/Users/MARKER/clones"), "repository_not_allowed"),
        (RuntimeError("/Users/MARKER/clones"), "start_failed"),
        (LimitError("folder"), "folder_not_allowed"),
    ],
)
async def test_a_failed_start_has_no_private_text(desk: Desk, error: Exception, reason: str) -> None:
    """The text of an error stays on the computer."""
    desk.error = error
    result = await desk.run(desk.computer.body())
    assert (result.code, result.reason) == (Code.FAILED, reason)
    assert "MARKER" not in result.message
    # The log keeps only a fixed text, and ``command.status`` gives it again.
    assert isinstance(result.message, FixedText)
    # The id is free again.
    desk.error = None
    assert (await desk.run(desk.computer.body())).code == Code.OK
    assert result.message


@pytest.mark.parametrize("is_readable", [True, False])
async def test_a_failed_start_that_can_have_a_chat_is_not_a_refusal(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, is_readable: bool
) -> None:
    """The phone learns that the end is not sure, and the same id then gives the chat that stayed."""
    body = desk.computer.body()
    chat_id, _ = new_chat.ids_for(USER, PHONE, body["client_turn_id"])
    is_stored = new_chat.is_stored
    is_down = False

    async def store_and_fail(chat: NewChat) -> None:
        """Store the chat and fail, as an outage after the commit does.

        Args:
            chat: The start.

        Raises:
            RuntimeError: Always.
        """
        nonlocal is_down
        desk.computer.chat("owner/any", "main", chat.chat_id)
        is_down = not is_readable
        raise RuntimeError("the start failed")

    def read(*args: Any) -> bool:
        """Read the chat when the database answers.

        Args:
            *args: The arguments of ``is_stored``.

        Returns:
            Whether the chat is there.

        Raises:
            ConnectionError: The database does not answer.
        """
        if is_down:
            raise ConnectionError("the read failed")
        return is_stored(*args)

    monkeypatch.setattr(desk, "start", store_and_fail)
    monkeypatch.setattr(new_chat, "is_stored", read)
    with pytest.raises(RuntimeError if is_readable else ConnectionError):
        await desk.run(body)
    is_down = False
    again = await desk.run(body)
    assert (again.code, again.body["chat_id"]) == (Code.OK, chat_id)


async def test_a_repository_is_cloned_first(desk: Desk) -> None:
    """The clone is there before the chat starts, and the chat names the repository."""
    desk.computer.approve_clones()
    desk.computer.chat("owner/later", "dev")
    row = desk.computer.report()["repositories"][0]
    wanted = {"repository_id": row["repository_id"], "branch": "dev"}
    assert (await desk.run(desk.computer.body(folder_id=None, repository=wanted))).code == Code.OK
    assert desk.cloned == ["owner/later"]
    request = GeneralistAgentRequest(**desk.started[0].request_fields())
    assert request.workspace is not None
    assert (request.workspace.repository, request.workspace.repo_branch) == ("owner/later", "dev")


async def test_a_missing_branch_does_no_work(desk: Desk) -> None:
    """GitHub deleted the branch that an earlier chat had. The phone hears it before a clone, and can try again."""
    desk.computer.approve_clones()
    desk.computer.chat("owner/later", "dev")
    row = desk.computer.report()["repositories"][0]
    body = desk.computer.body(folder_id=None, repository={"repository_id": row["repository_id"], "branch": "dev"})
    desk.has_branch = False
    result = await desk.run(body)
    assert (result.code, result.reason) == (Code.FAILED, "branch_not_found")
    assert (desk.cloned, desk.started, desk.steps) == ([], [], [])
    desk.has_branch = True
    assert (await desk.run(body)).code == Code.OK
    assert desk.steps == ["clone", "start"]


async def test_a_chat_in_a_present_clone_has_no_clone_step(desk: Desk) -> None:
    """The phone hears only of work that is there."""
    desk.computer.approve_clones()
    desk.computer.clone("owner/repo")
    row = desk.computer.report()["repositories"][0]
    desk.has_branch = False
    wanted = {"repository_id": row["repository_id"], "branch": "main"}
    assert (await desk.run(desk.computer.body(folder_id=None, repository=wanted))).code == Code.OK
    assert (desk.steps, desk.cloned) == (["start"], [])


@pytest.mark.parametrize("ends", ["before_the_look", "during_the_wait"])
async def test_a_clone_of_another_start_on_another_branch_is_refused(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """Two starts can choose two branches of a repository with no clone. The second one gets the clone of the first."""
    desk.computer.approve_clones()
    desk.computer.chat("owner/later", "dev")
    desk.computer.chat("owner/later", "main", "chat-2")
    row = desk.computer.report()["repositories"][0]

    def other_start(*_: object) -> bool:
        """End the clone of the other start, on its branch."""
        desk.computer.clone("owner/later", "ref: refs/heads/dev\n")
        return ends == "before_the_look"

    monkeypatch.setattr(new_chat, "_has_clone", other_start)
    body = desk.computer.body(folder_id=None, repository={"repository_id": row["repository_id"], "branch": "main"})
    result = await desk.run(body)
    assert (result.code, result.reason, desk.started) == (Code.FAILED, "branch_not_found", [])


async def test_a_clone_folder_that_a_link_took_over_starts_no_chat(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The look at the clone is the careful one of ``clones.py``, and it does not run on the event loop."""
    desk.computer.approve_clones()
    desk.computer.clone("owner/repo")
    row = desk.computer.report()["repositories"][0]
    asked: list[tuple[str, bool]] = []

    def existing(_state: str, repository: str) -> None:
        """Refuse the folder, as for a link to a server."""
        asked.append((repository, threading.current_thread() is threading.main_thread()))

    monkeypatch.setattr(new_chat, "existing_clone", existing)
    wanted = {"repository_id": row["repository_id"], "branch": "main"}
    await desk.run(desk.computer.body(folder_id=None, repository=wanted))
    assert (asked, desk.cloned) == ([("owner/repo", False)], ["owner/repo"])


def test_the_branch_is_asked_at_github(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the exact branch counts, because git also lists a longer name that ends the same."""
    computer.approve_clones()
    computer.chat("owner/later", "dev")
    row = computer.report()["repositories"][0]
    body = computer.body(folder_id=None, repository={"repository_id": row["repository_id"], "branch": "dev"})
    choice = capabilities.resolve(computer.read(), body)
    monkeypatch.setattr(git_access, "method_for", lambda _provider: "ssh")
    answers = [[("a" * 40, "refs/heads/dev")], [("a" * 40, "refs/heads/x/refs/heads/dev")], []]
    monkeypatch.setattr(git_access, "_ls_remote", lambda *_: answers.pop(0))
    assert [new_chat.has_branch(choice) for _ in range(3)] == [True, False, False]


async def test_the_request_of_the_chat_route(desk: Desk) -> None:
    """The route gets the same fields as from the desktop window, with the sandbox setting of the desk."""
    command_sandbox.remember(True)
    body = desk.computer.body(model="codex-cli/m1", effort="low", media_ids=["file-1"], plan_mode=True)
    await desk.run(body)
    request = GeneralistAgentRequest(**desk.started[0].request_fields())
    assert request.conversation_id is None
    assert request.persist
    assert request.command_sandbox
    assert request.workspace is not None
    assert request.workspace.repo_path == str(desk.computer.project)
    assert (request.model, request.cli_account, request.trust_mode) == ("codex-cli/m1", "first", "auto")
    assert (request.reasoning_effort, request.interaction_mode, request.media_ids) == ("low", "plan", ["file-1"])
    assert (request.locale, request.timezone) == ("he", "Asia/Jerusalem")


def test_the_live_sign_in_wins_over_an_old_answer(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """A person who signed in after the last list can start. Without an answer the old one counts."""
    account = cli_accounts.accounts("codex-cli")[0]
    registry._signed_out.add(("codex-cli", "first"))
    answers = iter((True, None))
    monkeypatch.setattr(cli_accounts, "signed_in", lambda *_: next(answers))
    assert new_chat.ask_sign_in("codex-cli", account) is True
    assert new_chat.ask_sign_in("codex-cli", account) is False
    assert new_chat.ask_sign_in("muse", None) is None


def test_registry_agents_that_the_user_added_are_there(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent of the ACP registry is there only when the user added or installed it."""

    class Agent(acp_registry.RegistryProviderFactory):
        """A registry agent with no catalog."""

        capabilities = frozenset()

        def __init__(self, name: str, installed: bool) -> None:
            """Build the agent.

            Args:
                name: Its registry id.
                installed: Whether Skynet installed it.
            """
            self.provider_id, self.label, self.binary, self._there = f"acp:{name}", name, name, installed

        def installed_any_version(self) -> bool:
            """Return the fixed state."""
            return self._there

    agents = {agent.provider_id: agent for agent in (Agent("here", True), Agent("gone", False))}
    monkeypatch.setattr(registry, "PROVIDERS", {**registry.PROVIDERS, **agents})
    clis = _by(computer.report()["clis"], "cli_id")
    assert clis["acp:here"]["installed"]
    assert "acp:gone" not in clis


# --- Through the bridge ---

world = test_remote_bridge.world
_stub_module = test_remote_bridge.stub_module


@pytest.fixture(autouse=True)
def _real_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the bridge of these tests the real handler of the group. The other groups stay not built.

    Args:
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(
        test_remote_bridge, "stub_module", lambda name: new_chat if name == "new_chat" else _stub_module(name)
    )


class PhoneWorld:
    """A computer with its real bridge, and one phone that starts chats on it."""

    def __init__(self, world: World, phone: FakePhone) -> None:
        """Keep both sides.

        Args:
            world: The computer.
            phone: The phone.
        """
        self.world, self.phone = world, phone

    async def report(self) -> dict[str, Any]:
        """Ask for the report.

        Returns:
            The report.
        """
        answer = await self.phone.ask("new_chat.capabilities")
        assert answer["code"] == "ok"
        _check(answer["body"], CAPABILITIES)
        return answer["body"]

    async def body(self, **values: Any) -> dict[str, Any]:
        """Make the body of a start from the ids of the report.

        Args:
            **values: Other values. ``None`` leaves a field out.

        Returns:
            The body.
        """
        folder = (await self.report())["limits"]["folders"][0]["folder_id"]
        body = {
            "client_turn_id": "turn-1", "text": "Hello", "model": "fake/m1", "fast": False, "plan_mode": False,
            "permission_mode": "supervised", "language": "en", "time_zone": "UTC", "folder_id": folder, **values,
        }  # fmt: skip
        return {name: value for name, value in body.items() if value is not None}

    async def refusal(self, **values: Any) -> tuple[str, str]:
        """Send a start that the computer refuses.

        Args:
            **values: As :meth:`body`.

        Returns:
            The code and the reason.
        """
        answer = await self.phone.ask("new_chat.start", await self.body(**values))
        assert answer["body"] == {}
        assert self.new_chats() == []
        assert self.world.calls == []
        return answer["code"], answer["reason"]

    async def restart(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Restart the backend, and connect the phone again.

        Args:
            monkeypatch: Pytest monkeypatch.
        """
        world = self.world
        await world.bridge.stop()
        monkeypatch.setattr(command_log, "_RUN_ID", "after-the-restart")
        new_chat._starts.clear()
        second = Bridge(world.engine, world.store, world.relay, first_delay=0.01)
        second.attach_agent(world.bridge._agent_routes())
        await second.start()
        world.bridge = second
        await until(lambda: second.connection == "online")
        await self.phone.connect()

    async def opened(self, chat_id: str) -> dict[str, Any]:
        """Open a chat on the phone.

        Args:
            chat_id: The chat.

        Returns:
            The answer.
        """
        return await self.phone.ask("chats.open", chat=chat_id)

    def new_chats(self) -> list[AgentConversationModel]:
        """Return the chats that a phone started."""
        old = {test_remote_bridge.CHAT, test_remote_bridge.OUTSIDE, test_remote_bridge.TAKEN, "earlier"}
        return [row for row in self.world.rows(AgentConversationModel) if row.id not in old]

    async def finished(self, chat_id: str) -> None:
        """Wait until the first turn of a chat is over.

        Args:
            chat_id: The chat.
        """
        await until(lambda: len(self.world.messages(chat_id)) == 2)
        await until(lambda: not test_remote_bridge.live_turns.running(chat_id))

    def add(self, *rows: Any) -> None:
        """Store rows.

        Args:
            *rows: The rows.
        """
        with Session(self.world.engine) as session, session.begin():
            session.add_all(rows)

    def add_key(self, provider: str) -> None:
        """Save a working key with an own endpoint.

        Args:
            provider: Its provider.
        """
        key = SyncedKey(provider, provider, None, "https://203.0.113.7/v1", {}, FAKE_KEY, "verified", False)
        ProviderKeyVault(engine=self.world.engine).store_synced_key(
            USER, key, key_id=None, hosted_key_id=provider, digest="d", hosted_account="a"
        )

    async def approve_clones(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        """Approve the clones with one repository of an earlier chat, and clone without git.

        Args:
            monkeypatch: Pytest monkeypatch.

        Returns:
            The repository as a start names it.
        """
        clones = Path(settings.local_state_dir) / "clones"
        clones.mkdir()

        def clone(_state: str, repository: str, branch: str | None) -> tuple[Path, bool]:
            """Make the clone."""
            git = clones / repository.lower() / ".git"
            git.mkdir(parents=True)
            (git / "HEAD").write_text(f"ref: refs/heads/{branch}")
            return git.parent, True

        monkeypatch.setattr(workspace, "ensure_clone", clone)
        monkeypatch.setattr(new_chat, "has_branch", lambda _choice: True)
        self.add(
            RemoteControlFolderModel(username=USER, path=str(clones.resolve()), kind="clones"),
            AgentConversationModel(
                id="earlier", username=USER, title="Earlier", repo_provider="github", repository="Owner/Repo",
                repo_branch="dev",
            ),
        )  # fmt: skip
        await asyncio.to_thread(self.world.bridge.limits_changed)
        [row] = (await self.report())["repositories"]
        assert (row["name"], row["branches"]) == ("Owner/Repo", ["dev"])
        return {"repository_id": row["repository_id"], "branch": "dev"}


@pytest.fixture
def picked(world: World) -> None:
    """Let the app know the project folder.

    Args:
        world: The computer.
    """
    state = Path(settings.local_state_dir)
    state.mkdir(exist_ok=True)
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(world.project)]))


@pytest.fixture
async def phoned(world: World, picked: None, monkeypatch: pytest.MonkeyPatch) -> PhoneWorld:
    """Give the computer of the bridge tests a CLI, Codex accounts, a key and Skynet credit, and connect a phone.

    Args:
        world: The computer.
        picked: The folder of the app.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The computer and the phone.
    """
    model = ProviderModel("m1", "Model 1")
    codex = importlib.import_module("core.local.chat_providers.codex").PROVIDER
    monkeypatch.setitem(registry.PROVIDERS, "codex-cli", codex)
    monkeypatch.setattr(registry, "_installed", {"fake": True, "codex-cli": True})
    monkeypatch.setattr(registry, "_last_models", {"fake": [model]})
    monkeypatch.setattr(
        registry, "_account_rows", {("codex-cli", "first"): registry._menu_rows(codex, None, [model], {})}
    )
    monkeypatch.setattr(registry, "_signed_out", set())
    monkeypatch.setattr(registry, "_answered", {("fake", ""), ("codex-cli", "first")})
    paused = CliAccount("a" * 32, "codex-cli", "Work", paused=True)
    cli_accounts._write({"codex-cli": [CliAccount("first", "codex-cli", "", default=True), paused], "claude-code": []})
    menu = [row for row in MENU if row.value in ("openrouter/a/managed", "lab::openai/local-1")]
    monkeypatch.setattr(bridge_module, "key_and_managed_models", lambda *_: list(menu))
    monkeypatch.setattr(new_chat.byok_sync, "sync_keys", lambda *_: False)
    # The turn itself looks for the program of the fake CLI, also with a login shell.
    monkeypatch.setattr(cli_commands, "find_cli", lambda _name: None)
    made = PhoneWorld(world, await world.phone())
    made.add_key("lab")
    return made


async def test_the_bridge_gives_the_report(phoned: PhoneWorld) -> None:
    """The phone gets the choices of this computer, and the group counts as built."""
    made = await phoned.report()
    assert [cli["cli_id"] for cli in made["clis"]] == ["fake", "codex-cli"]
    assert made["computer"]["computer_id"] == phoned.phone.session._values.computer_id
    assert [folder["name"] for folder in made["limits"]["folders"]] == ["project"]
    assert {"group": "new_chat", "state": "allowed"} in made["limits"]["groups"]
    assert str(phoned.world.project) not in json.dumps(made)


async def test_a_start_in_a_folder(phoned: PhoneWorld) -> None:
    """The chat has the ids of the answer, the folder and the text. The log has where it works, and no text."""
    answer = await phoned.phone.ask("new_chat.start", await phoned.body(text=test_remote_bridge.MARKER))
    assert (answer["code"], answer["message"]) == ("ok", "")
    chat_id = answer["body"]["chat_id"]
    turn = await until(lambda: phoned.world.calls)
    assert len(turn) == 1
    await phoned.finished(chat_id)
    [row] = phoned.new_chats()
    assert (row.id, row.username, row.repo_provider, row.repo_path) == (
        chat_id,
        USER,
        "local",
        str(phoned.world.project),
    )
    log = next(row for row in phoned.world.rows(RemoteControlCommandModel) if row.command == "new_chat.start")
    assert log.detail == {"mode": "supervised", "folder": str(phoned.world.project)}
    assert log.ids == answer["body"]
    # The phone can open its new chat.
    assert (await phoned.phone.ask("chats.open", chat=chat_id))["code"] == "ok"


async def test_a_start_in_a_repository(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """The clone is made, and the chat has the repository and the branch."""
    wanted = await phoned.approve_clones(monkeypatch)
    answer = await phoned.phone.ask("new_chat.start", await phoned.body(folder_id=None, repository=wanted))
    assert (answer["code"], answer["reason"]) == ("ok", "")
    await phoned.finished(answer["body"]["chat_id"])
    [row] = phoned.new_chats()
    assert (row.repo_provider, row.repository, row.repo_branch) == ("github", "Owner/Repo", "dev")
    log = next(row for row in phoned.world.rows(RemoteControlCommandModel) if row.command == "new_chat.start")
    assert log.detail is not None
    assert log.detail["branch"] == "dev"


async def test_a_repeat_through_the_bridge(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second command, a second session and a restart of the backend give the first chat again."""
    world, phone = phoned.world, phoned.phone
    body = await phoned.body()
    first = (await phone.ask("new_chat.start", body))["body"]
    assert (await phone.ask("new_chat.start", body))["body"] == first
    await phone.connect()
    assert (await phone.ask("new_chat.start", {**body, "text": "Other"}))["body"] == first
    await phoned.finished(first["chat_id"])
    await phoned.restart(monkeypatch)
    assert (await phone.ask("new_chat.start", body))["body"] == first
    assert (len(phoned.new_chats()), len(world.calls), len(world.messages(first["chat_id"]))) == (1, 1, 2)


async def test_a_started_chat_stays_on_the_phone_with_all_chats_off(
    phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone can open its chat, also after a restart, and its repository stays until the person takes it out."""
    world, phone = phoned.world, phoned.phone
    clones = Path(settings.local_state_dir) / "clones"
    git = clones / "owner" / "repo" / ".git"
    git.mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main")
    phoned.add(RemoteControlFolderModel(username=USER, path=str(clones.resolve()), kind="clones"))
    await world.change(all_chats=False)

    async def names() -> list[str]:
        """Return the repositories of the report."""
        return [row["name"] for row in (await phoned.report())["repositories"]]

    [repository] = (await phoned.report())["repositories"]
    wanted = {"repository_id": repository["repository_id"], "branch": "main"}
    body = await phoned.body(folder_id=None, repository=wanted)
    first = await phone.ask("new_chat.start", body)
    assert first["code"] == "ok"
    chat_id = first["body"]["chat_id"]
    assert (await phoned.opened(chat_id))["code"] == "ok"
    await phoned.finished(chat_id)
    # Only the chat of the phone is there. The old ones stay hidden.
    assert [chat["chat_id"] for chat in (await phone.ask("chats.list"))["body"]["chats"]] == [chat_id]
    assert await names() == ["owner/repo"]
    assert (await phone.ask("new_chat.start", body))["body"] == first["body"]
    await phoned.restart(monkeypatch)
    assert (await phone.ask("new_chat.start", body))["body"] == first["body"]
    assert (await phoned.opened(chat_id))["code"] == "ok"
    assert await names() == ["owner/repo"]
    # The person takes it out. A repeat of the start does not put it back.
    await asyncio.to_thread(policy.set_chat, world.engine, USER, chat_id, False)
    await asyncio.to_thread(world.bridge.limits_changed)
    assert (await phoned.opened(chat_id))["code"] == "not_allowed"
    assert await names() == []
    again = await phone.ask("new_chat.start", body)
    assert (again["code"], again["reason"]) == ("failed", "repository_not_allowed")
    assert (await phoned.opened(chat_id))["code"] == "not_allowed"
    assert (len(phoned.new_chats()), len(world.calls)) == (1, 1)


async def test_a_repeat_does_not_put_a_chat_back(phoned: PhoneWorld) -> None:
    """The person took the chat out. A repeat of its start is refused, and the phone does not see the chat again."""
    body = await phoned.body()
    first = await phoned.phone.ask("new_chat.start", body)
    chat_id = first["body"]["chat_id"]
    await phoned.finished(chat_id)
    await asyncio.to_thread(policy.set_chat, phoned.world.engine, USER, chat_id, False)
    await asyncio.to_thread(phoned.world.bridge.limits_changed)
    repeat = await phoned.phone.ask("new_chat.start", body)
    assert (repeat["code"], repeat["body"]) == ("not_allowed", {})
    assert (await phoned.opened(chat_id))["code"] == "not_allowed"


async def test_a_chat_shows_the_model_of_the_report(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """A private value has the same id and label in a chat as in the report. Before a report it is left out."""
    value = "fake/data/MARKER/x.gguf"
    registry._last_models["fake"] = [ProviderModel(value.removeprefix("fake/"), "data/MARKER/x.gguf")]
    message = AgentMessageModel(conversation_id=test_remote_bridge.CHAT, role="assistant", content="ok", model=value)
    user = AgentMessageModel(
        conversation_id=test_remote_bridge.CHAT, role="user", content="hi",
        router_metadata={"turn_settings": TurnSettings(model=value).stored()},
    )  # fmt: skip
    phoned.add(user, message)
    before = (await phoned.opened(test_remote_bridge.CHAT))["body"]
    assert "model" not in before["chat"]
    [model] = [row for row in (await phoned.report())["models"] if row.get("cli_id") == "fake"]
    after = (await phoned.opened(test_remote_bridge.CHAT))["body"]
    assert (after["chat"]["model"], after["chat"]["model_label"]) == (model["model"], "x.gguf")
    assert json.loads(after["messages"][-1]["data"])["model"] == model["model"]
    assert "MARKER" not in json.dumps([before, after])
    # A start fills the memory of a new process too.
    await phoned.restart(monkeypatch)
    handler = phoned.world.bridge.handlers["new_chat"]
    assert handler.shown_model(value) is None
    folder = phoned.phone.ready["limits"]["folders"][0]["folder_id"]
    monkeypatch.setattr(phoned, "report", None)
    body = {
        "client_turn_id": "t", "text": "Hi", "model": model["model"], "fast": False, "plan_mode": False,
        "permission_mode": "supervised", "language": "en", "time_zone": "UTC", "folder_id": folder,
    }  # fmt: skip
    started = await phoned.phone.ask("new_chat.start", body)
    assert started["code"] == "ok"
    await phoned.finished(started["body"]["chat_id"])
    assert handler.shown_model(value) == (model["model"], "x.gguf")


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("claude-code/opus", ("claude-code/opus", "opus")),
        ("gpt-5.5", ("gpt-5.5", "gpt-5.5")),
        ("openrouter/a/managed", ("openrouter/a/managed", "managed")),
        # This key can have an own endpoint, and then its names can be paths.
        ("openrouter::openrouter/a/keyed", None),
        ("lab::openai/data/x.gguf", None),
        ("pi/big[1m]", None),
        (f"lab::openai/{FAKE_KEY}", None),
        ("", None),
    ],
)
def test_an_unknown_model_shows_only_a_plain_name(value: str, shown: tuple[str, str] | None) -> None:
    """The memory does not have it, so only its form counts."""
    services: Any = None
    assert new_chat.Handler(services).shown_model(value) == shown


async def test_two_phones_with_one_turn_id_get_two_chats(phoned: PhoneWorld) -> None:
    """The id of a start belongs to its phone."""
    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)]
    other = await phoned.world.phone(FakePhone(phoned.world.relay, "Other", *keys))
    body = await phoned.body()
    first, second = await asyncio.gather(phoned.phone.ask("new_chat.start", body), other.ask("new_chat.start", body))
    assert (first["code"], second["code"]) == ("ok", "ok")
    assert first["body"]["chat_id"] != second["body"]["chat_id"]


async def test_each_refusal_reaches_the_phone(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each code that the phone knows comes with the code of the contract, and nothing starts."""
    names = {row["name"]: row["account_id"] for row in (await phoned.report())["accounts"]}
    wanted = await phoned.approve_clones(monkeypatch)
    codex = {"model": "codex-cli/m1"}
    assert await phoned.refusal(folder_id="unknown") == ("failed", "folder_not_allowed")
    unknown = {"repository_id": "unknown", "branch": "dev"}
    assert await phoned.refusal(folder_id=None, repository=unknown) == ("failed", "repository_not_allowed")
    branch = {**wanted, "branch": "main"}
    assert await phoned.refusal(folder_id=None, repository=branch) == ("failed", "branch_not_found")
    assert await phoned.refusal(model="fake/gone") == ("failed", "model_not_found")
    assert await phoned.refusal(**codex, account_id="unknown") == ("failed", "account_not_found")
    assert await phoned.refusal(**codex, account_id=names["Work"]) == ("failed", "account_paused")
    monkeypatch.setattr(cli_accounts, "signed_in", lambda *_: False)
    assert await phoned.refusal(**codex) == ("failed", "cli_signed_out")
    assert await phoned.refusal(permission_mode="auto") == ("not_allowed", "mode_above_limit")
    assert await phoned.refusal(permission_mode="full_access") == ("not_allowed", "full_access_off")

    def empty(*_args: Any, **_kwargs: Any) -> None:
        """Say that the wallet is empty."""
        raise DomainError("billing.insufficient_funds", status=402)

    monkeypatch.setattr(test_remote_bridge.agent_mod, "enforce_llm_balance", empty)
    assert await phoned.refusal(model="openrouter/a/managed") == ("failed", "no_credit")
    with Session(phoned.world.engine) as session, session.begin():
        session.query(BillingProviderKeyModel).update({"status": "invalid"})
    assert await phoned.refusal(model="lab::openai/local-1") == ("failed", "key_not_working")


@pytest.mark.parametrize("limit", ["mode", "folder"])
async def test_a_limit_that_falls_before_the_store_wins(
    phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """A limit that goes down after the first checks refuses the start, and no chat stays."""
    await phoned.world.change(max_mode="auto")
    body = await phoned.body(permission_mode="auto")
    find = test_remote_bridge.agent_mod.cli_accounts.subagent_picks

    def lower(folder: Path) -> dict[str, str]:
        """Change the limit between the check and the store."""
        with Session(phoned.world.engine) as session, session.begin():
            if limit == "mode":
                session.get_one(RemoteControlLimitsModel, USER).max_mode = "supervised"
            else:
                session.query(RemoteControlFolderModel).delete()
        return find(folder)

    monkeypatch.setattr(test_remote_bridge.agent_mod.cli_accounts, "subagent_picks", lower)
    answer = await phoned.phone.ask("new_chat.start", body)
    expected = ("not_allowed", "mode_above_limit") if limit == "mode" else ("failed", "folder_not_allowed")
    assert (answer["code"], answer["reason"]) == expected
    assert (phoned.new_chats(), phoned.world.calls) == ([], [])


@pytest.mark.parametrize("change", ["phone", "clones", "off"])
async def test_a_limit_that_falls_before_the_clone_stops_it(
    phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The computer asks the limits directly before it clones, and does not hold back changes during the clone."""
    wanted = await phoned.approve_clones(monkeypatch)
    body = await phoned.body(folder_id=None, repository=wanted)
    cloned: list[bool] = []
    choose = new_chat._choose

    def lower(*arguments: Any) -> Any:
        """Change a limit after the choices are checked."""
        choice = choose(*arguments)
        with Session(phoned.world.engine) as session, session.begin():
            if change == "phone":
                session.query(RemoteControlPhoneModel).delete()
            elif change == "clones":
                session.query(RemoteControlFolderModel).filter_by(kind="clones").delete()
            else:
                session.get_one(RemoteControlLimitsModel, USER).enabled = False
        return choice

    monkeypatch.setattr(new_chat, "_choose", lower)
    monkeypatch.setattr(workspace, "ensure_clone", lambda *_: cloned.append(True))
    phoned.phone.command("new_chat.start", body)
    log = await until(
        lambda: [
            row
            for row in phoned.world.rows(RemoteControlCommandModel)
            if row.result and row.command == "new_chat.start"
        ]
    )
    assert log[0].result == ("failed" if change == "clones" else "not_allowed")
    assert cloned == []
    assert phoned.new_chats() == []


async def test_a_limit_can_change_during_the_clone(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """A long clone does not hold the switch of the person, and the chat then does not start."""
    wanted = await phoned.approve_clones(monkeypatch)
    body = await phoned.body(folder_id=None, repository=wanted)
    cloning, go_on = threading.Event(), threading.Event()

    def clone(*_args: Any) -> None:
        """Clone for a long time."""
        cloning.set()
        assert go_on.wait(10)

    monkeypatch.setattr(workspace, "ensure_clone", clone)
    phoned.phone.command("new_chat.start", body)
    await asyncio.to_thread(cloning.wait, 10)
    try:
        await asyncio.wait_for(phoned.world.change(enabled=False), 5)
    finally:
        go_on.set()
    await until(
        lambda: [
            row
            for row in phoned.world.rows(RemoteControlCommandModel)
            if row.result and row.command == "new_chat.start"
        ]
    )
    assert (phoned.new_chats(), phoned.world.calls) == ([], [])


async def test_who_pays_through_the_bridge(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn of a CLI has no route of Skynet, credit runs managed, and a key runs on the key after a sync."""
    # With a key from the `.env` of a developer, the catalog asks OpenRouter for its models.
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    synced: list[int] = []
    monkeypatch.setattr(new_chat.byok_sync, "sync_keys", lambda *_: synced.append(len(phoned.world.calls)))
    monkeypatch.setattr(test_remote_bridge.agent_mod, "enforce_llm_balance", lambda *_a, **_k: None)
    # The limits of a model of a key come from the list of its endpoint.
    monkeypatch.setattr(billing, "_live_model_index", lambda *_: None)
    # A chat on credit asks a model on the internet for its title.
    monkeypatch.setattr(test_remote_bridge.agent_mod, "write_chat_title", lambda *_a, **_k: None)
    for turn, model in enumerate(("fake/m1", "openrouter/a/managed", "lab::openai/local-1")):
        answer = await phoned.phone.ask("new_chat.start", await phoned.body(model=model, client_turn_id=f"t{turn}"))
        assert (model, answer["code"], answer["reason"]) == (model, "ok", "")
        await phoned.finished(answer["body"]["chat_id"])
    cli, credit, key = (call["model_config"] for call in phoned.world.calls)
    assert (cli.name, cli.extra) == ("fake/m1", {})
    assert (credit.name, credit.token_source) == ("openrouter/a/managed", "managed")
    assert (key.name, key.token_source, key.byok_provider) == ("openai/local-1", "byok", "lab")
    assert key.extra["api_key"] == FAKE_KEY
    # One sync, before the third turn.
    assert synced == [2]


async def test_a_slow_clone_shows_its_state(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone sees the step, ``command.status`` says ``running``, and other commands of the group do not wait."""
    wanted = await phoned.approve_clones(monkeypatch)
    phone = phoned.phone
    clone, go_on = workspace.ensure_clone, threading.Event()

    def slow(*arguments: Any) -> Any:
        """Clone when the test says so."""
        assert go_on.wait(10)
        return clone(*arguments)

    monkeypatch.setattr(workspace, "ensure_clone", slow)
    monkeypatch.setattr(new_chat, "_TELL_SECONDS", 0.05)
    command_id = phone.command("new_chat.start", await phoned.body(folder_id=None, repository=wanted))
    try:
        for _ in range(2):
            # The step comes again and again, also for a phone that came back.
            told = await phone.event("new_chat.progress")
            assert (told["client_turn_id"], told["step"]) == ("turn-1", "clone")
        assert (await phone.ask("command.status", {"command_id": command_id}))["body"] == {"state": "running"}
        assert (await phoned.report())["models"]
        assert phoned.new_chats() == []
    finally:
        go_on.set()
    answer = await phone.result(command_id)
    assert answer["code"] == "ok"
    assert [event["step"] for event in phone.events if event["type"] == "new_chat.progress"][-1] == "start"
    status = (await phone.ask("command.status", {"command_id": command_id}))["body"]
    assert (status["state"], status["ids"]) == ("done", answer["body"])
    await phoned.finished(answer["body"]["chat_id"])


async def test_a_failed_clone_leaves_the_next_try_free(phoned: PhoneWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """The phone gets a fixed reason, also from the log, and the same id then starts one chat."""
    wanted = await phoned.approve_clones(monkeypatch)
    phone = phoned.phone
    clone = workspace.ensure_clone

    def fail(*_args: Any) -> None:
        """Fail as git does."""
        raise RepoFetchError("/Users/MARKER/clones failed")

    monkeypatch.setattr(workspace, "ensure_clone", fail)
    body = await phoned.body(folder_id=None, repository=wanted)
    command_id = phone.command("new_chat.start", body)
    refused = await phone.result(command_id)
    assert (refused["code"], refused["reason"]) == ("failed", "repository_not_allowed")
    status = (await phone.ask("command.status", {"command_id": command_id}))["body"]
    assert (status["reason"], status["message"]) == (refused["reason"], refused["message"])
    assert "MARKER" not in json.dumps([refused, status])
    monkeypatch.setattr(workspace, "ensure_clone", clone)
    answer = await phone.ask("new_chat.start", {**body, "text": "Again"})
    assert answer["code"] == "ok"
    await phoned.finished(answer["body"]["chat_id"])
    assert len(phoned.new_chats()) == 1


async def test_the_first_message_carries_files(phoned: PhoneWorld) -> None:
    """The files that this phone sent go into the message of the new chat. Another file starts nothing."""
    body = await phoned.body(media_ids=["file-1"])
    refused = await phoned.phone.ask("new_chat.start", body)
    assert (refused["code"], refused["reason"]) == ("failed", "unknown_file")
    assert phoned.new_chats() == []
    phoned.add(
        ChatMediaModel(
            id="file-1", username=USER, filename="a.png", mime_type="image/png", kind="image", data=b"x",
            byte_size=1,
        )
    )  # fmt: skip
    files = phoned.world.bridge.handlers["attachments"]
    test_remote_bridge.replace_part(files, "is_own_file", lambda phone_id, _media: phone_id == phoned.phone.id)
    answer = await phoned.phone.ask("new_chat.start", body)
    assert (answer["code"], answer["reason"]) == ("ok", "")
    await phoned.finished(answer["body"]["chat_id"])
    metadata = phoned.world.messages(answer["body"]["chat_id"])[0].router_metadata or {}
    assert [item["name"] for item in metadata["media"]] == ["a.png"]
