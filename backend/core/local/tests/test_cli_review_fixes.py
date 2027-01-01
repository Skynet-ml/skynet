"""Tests for the refused CLI settings, the MCP form answers and the Antigravity sign-in gate."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.routers.local_runtime import create_local_runtime_router
from core.api.tests.conftest import bypass_auth
from core.config import settings
from core.local import cli_secrets, cli_session, cli_settings
from core.local.chat_providers import antigravity_sign_in, opencode, registry
from core.local.chat_providers.base import ChatMode, McpEndpoint, SessionConfig, TurnCompleted
from core.local.chat_providers.elicitation import elicitation_input

_ROUTE = "/local/host-cli/providers"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Serve the Mac app's provider routes on an empty state folder.

    Args:
        tmp_path: Holds the state folder.
        monkeypatch: Sets local mode and leaves the registry agents out.

    Returns:
        A signed-in client.
    """

    async def no_agents() -> list[Any]:
        """List no registry agent."""
        return []

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(registry.acp_registry, "refresh_providers", no_agents)
    app = FastAPI()
    app.include_router(create_local_runtime_router())
    bypass_auth(app)
    return TestClient(app)


@pytest.mark.parametrize(
    "url",
    ["http://[::1", "http://127.0.0.1:99999", "http://127.0.0.1:port", "http://1.2.3.999", "ftp://127.0.0.1"],
)
def test_a_bad_server_url_is_refused_and_an_old_one_is_left_out(client: TestClient, url: str) -> None:
    """A URL that no client can open gives 422, and one that is already in the file reaches no CLI.

    Args:
        client: The routes.
        url: The bad URL.
    """
    answer = client.put(f"{_ROUTE}/opencode/settings", json={"values": {"serverUrl": url}})
    assert (answer.status_code, answer.json()["detail"]) == (422, {"code": "url", "name": "serverUrl"})
    cli_settings._save({"opencode": {"values": {"serverUrl": url}}})
    assert cli_settings.value_for("opencode", "serverUrl") is None


@pytest.fixture
def text_server() -> Iterator[str]:
    """Run a server that answers each request with text that is not JSON.

    Yields:
        Its URL.
    """

    class Handler(BaseHTTPRequestHandler):
        """Answers ``pong``."""

        def do_GET(self) -> None:
            """Send the text."""
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"pong")

        def do_POST(self) -> None:
            """Send the text."""
            self.do_GET()

        def log_message(self, format: str, *args: Any) -> None:
            """Print nothing.

            Args:
                format: The log format.
                *args: Its values.
            """

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


async def test_a_server_that_sends_no_json_is_an_opencode_error(
    client: TestClient, tmp_path: Path, text_server: str
) -> None:
    """The model list is empty, and the turn ends with an error that names the request.

    Args:
        client: Sets the state folder.
        tmp_path: The chat's folder.
        text_server: The server's URL.
    """
    cli_settings.save_settings("opencode", {"values": {"serverUrl": text_server}})
    assert await opencode.OpenCodeSession().list_models() == []
    session = opencode.OpenCodeSession()
    mcp = McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="t")
    config = SessionConfig(model="opencode/big-pickle", cwd=tmp_path, mode=ChatMode.SUPERVISED, mcp=mcp)
    try:
        events = [event async for event in session.run_turn(config, "hi")]
    finally:
        await session.close()
    end = events[-1]
    assert isinstance(end, TurnCompleted)
    assert end.stop_reason == "error"
    assert "is not JSON" in str(end.error)


class _Secrets:
    """A Keychain that only counts its changes."""

    changes: list[str]

    def __init__(self, _state_dir: str) -> None:
        """Bind to no folder.

        Args:
            _state_dir: Not used.
        """

    def save(self, account: str, _value: str) -> None:
        """Count a write.

        Args:
            account: The secret's name.
            _value: Not used.
        """
        self.changes.append(account)

    def delete(self, account: str) -> None:
        """Count a removal.

        Args:
            account: The secret's name.
        """
        self.changes.append(account)


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Put a fake Keychain behind the settings.

    Args:
        monkeypatch: Replaces the store.

    Returns:
        The names of the secrets that changed.
    """
    monkeypatch.setattr(_Secrets, "changes", [], raising=False)
    monkeypatch.setattr(cli_settings, "SecretStore", _Secrets)
    return _Secrets.changes


@pytest.mark.parametrize("damage", ["cut", "not_utf8", "other_shape", "bad_entry", "no_access"])
def test_a_settings_file_that_does_not_read_is_never_written_over(
    client: TestClient, secrets: list[str], damage: str
) -> None:
    """A save and a removal give 409 and change no file, no secret and no provider.

    Args:
        client: The routes.
        secrets: The secrets that changed.
        damage: What is wrong with the file.
    """
    cli_settings.save_settings("claude-code", {"env": {"FOO": "1"}})
    cli_settings.save_settings("opencode", {"values": {"serverPassword": "p"}})
    secrets.clear()
    path = cli_settings._path()
    assert path is not None
    whole = path.read_bytes()
    path.write_bytes(
        {
            "cut": whole[:-3],
            "not_utf8": whole + b"\xff",
            "other_shape": b"[]",
            "bad_entry": json.dumps({"providers": {"claude-code": "x", "opencode": {}}}).encode(),
            "no_access": whole,
        }[damage]
    )
    before = path.read_bytes()
    if damage == "no_access":
        path.chmod(0)
    saved = client.put(f"{_ROUTE}/opencode/settings", json={"values": {"serverPassword": None}})
    removed = client.delete(f"{_ROUTE}/opencode")
    path.chmod(0o600)
    for answer in (saved, removed):
        assert (answer.status_code, answer.json()["detail"]) == (409, {"code": "file", "name": str(path)})
    assert (path.read_bytes(), secrets) == (before, [])


@pytest.mark.parametrize("name", ["OPENCODE_AUTH_CONTENT", "OPENAI_API_KEY"])
def test_a_variable_that_holds_a_credential_is_refused(client: TestClient, name: str) -> None:
    """A sign-in in the settings file would lie there in clear text, and would beat every account's own sign-in."""
    with pytest.raises(cli_settings.CliSettingsError) as refused:
        cli_settings.save_settings("opencode", {"env": {name: "{}"}})
    assert refused.value.code == "env_credential"
    assert cli_settings.user_env("opencode") == {}


def test_a_credential_can_be_a_place_in_a_password_manager(client: TestClient) -> None:
    """The place is no secret: it is saved and shown, and a CLI never starts with its text or without the variable."""
    place = {"provider": "work", "reference": "op://Work/api/key"}
    url = f"{_ROUTE}/opencode/settings"
    answer = client.put(url, json={"env": {"PLAIN": "1", "OPENAI_API_KEY": place}})
    assert answer.status_code == 200
    rows = [{"name": "PLAIN", "value": "1"}, {"name": "OPENAI_API_KEY", "value": place}]
    assert answer.json()["env"] == client.get(url).json()["env"] == rows
    assert cli_settings.plain_env("opencode") == cli_settings.known_env("opencode") == {"PLAIN": "1"}
    with pytest.raises(cli_secrets.UnreadableSecretError, match="OPENAI_API_KEY"):
        cli_settings.user_env("opencode")
    assert cli_settings.env_references("opencode") == {"OPENAI_API_KEY": place}


@pytest.mark.parametrize(
    ("name", "place", "code"),
    [
        ("OPENAI_API_KEY", {"provider": "work", "reference": "made-up-key"}, "env_reference"),
        ("OPENAI_API_KEY", {"reference": "op://Work/api/key"}, "env_reference"),
        ("PATH", {"provider": "work", "reference": "op://Work/api/key"}, "env_reserved"),
    ],
)
def test_a_bad_place_is_refused_and_its_text_does_not_come_back(
    client: TestClient, name: str, place: dict[str, str], code: str
) -> None:
    """A key that the user pastes as a place is not saved and not in the answer, and a reserved name stays refused."""
    answer = client.put(f"{_ROUTE}/opencode/settings", json={"env": {name: place}})
    assert (answer.status_code, answer.json()["detail"]) == (422, {"code": code, "name": name})
    assert "made-up-key" not in answer.text
    assert cli_settings.env_references("opencode") == {}


def test_a_removal_with_no_settings_file_works(client: TestClient) -> None:
    """A missing file means that nothing was saved, so the provider goes back to its default.

    Args:
        client: The routes.
    """
    assert client.delete(f"{_ROUTE}/opencode").status_code == 200


def test_a_refused_removal_keeps_the_provider(client: TestClient) -> None:
    """The user's choice for the provider stays when its settings cannot be removed.

    Args:
        client: The routes.
    """
    client.put(f"{_ROUTE}/opencode", json={"enabled": True, "label": "Work"})
    path = cli_settings._path()
    assert path is not None
    path.write_text("{")
    assert client.delete(f"{_ROUTE}/opencode").status_code == 409
    rows = client.get(_ROUTE).json()["providers"]
    assert next(row["label"] for row in rows if row["id"] == "opencode") == "Work"


@pytest.mark.parametrize(
    ("required", "answers", "result"),
    [
        ([], {"note": [], "count": []}, {"action": "accept", "content": {}}),
        ([], {"note": [" "], "count": [""]}, {"action": "accept", "content": {}}),
        ([], {}, {"action": "cancel"}),
        ([], {"$action": ["decline"]}, {"action": "decline"}),
        (["note"], {"note": [], "count": []}, {"action": "cancel"}),
        ([], {"note": ["a"], "count": ["3"]}, {"action": "accept", "content": {"note": "a", "count": 3}}),
        ([], {"note": ["a"], "count": []}, {"action": "accept", "content": {"note": "a"}}),
        ([], {"note": ["a"], "count": ["three"]}, {"action": "cancel"}),
    ],
)
def test_an_mcp_form_answer_is_what_the_user_sent(
    required: list[str], answers: dict[str, list[str]], result: dict[str, Any]
) -> None:
    """A submit of blank optional fields accepts; a number that does not read is not dropped.

    Args:
        required: The form's required fields.
        answers: What the card sent.
        result: What the MCP server gets.
    """
    fields = {"note": {"type": "string"}, "count": {"type": "integer"}}
    form = elicitation_input({"message": "Why", "requestedSchema": {"properties": fields, "required": required}})
    assert form is not None
    assert form.respond(answers) == result


@pytest.mark.parametrize(
    ("values", "opened", "signed_in"),
    [
        ({}, False, True),
        ({"signInType": "oauth-business"}, False, False),
        ({"signInType": "oauth-business"}, True, True),
        ({"signInType": "gemini-api-key"}, False, False),
        ({"signInType": "agent-platform"}, False, False),
        ({"signInType": "agent-platform", "gcpProject": "p", "gcpLocation": "global"}, False, True),
    ],
)
def test_an_old_google_token_signs_in_only_the_personal_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, values: dict[str, str], opened: bool, signed_in: bool
) -> None:
    """A run must not start agy for a method that nobody signed in with, because agy then opens a browser.

    Args:
        tmp_path: Holds the state folder with a token file of the personal account.
        monkeypatch: Sets the state folder and a sign-in state with nothing known.
        values: The saved Antigravity settings.
        opened: Whether a session of this method opened in this app run.
        signed_in: What the run's sign-in check says.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(antigravity_sign_in, "SIGN_IN", antigravity_sign_in.SignIn())
    token = tmp_path / "chat-providers/antigravity/antigravity-acp/antigravity-oauth-token"
    token.parent.mkdir(parents=True)
    token.write_text("fake")
    assert cli_session._agy_token() == token
    cli_settings._save({"antigravity": {"values": values}})
    if opened:
        antigravity_sign_in.SIGN_IN.opened()
    assert cli_session.chat_sign_in("antigravity") is signed_in


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "github_token", "DB_PASSWORD"])
def test_a_key_in_the_environment_of_a_cli_is_refused(client: TestClient, name: str) -> None:
    """A variable that looks like a credential gives 422, and none of the change is saved.

    Args:
        client: The routes.
        name: The name of the variable.
    """
    route = f"{_ROUTE}/claude-code/settings"
    answer = client.put(route, json={"env": {"FOO": "1", name: "x"}})
    assert (answer.status_code, answer.json()["detail"]) == (422, {"code": "env_credential", "name": name})
    assert client.get(route).json()["env"] == []


@pytest.mark.parametrize(
    ("flags", "blocked"),
    [
        ("--fallback-model sonnet --strict-mcp-config --disallowedTools WebSearch", None),
        ("--tools Bash,Read --system-prompt-file /tmp/p.md --chrome", None),
        ("--output-format text", "--output-format"),
        ("--resume abc", "--resume"),
        ("--dangerously-skip-permissions", "--dangerously-skip-permissions"),
        ("--permission-mode=bypassPermissions", "--permission-mode"),
        ("--allowedTools Bash", "--allowedTools"),
    ],
)
def test_claude_refuses_only_the_flags_that_skynet_needs(client: TestClient, flags: str, blocked: str | None) -> None:
    """A flag that Skynet never sends passes; one that holds the connection or the permissions gives 422.

    Args:
        client: The routes.
        flags: The launch flags that the user typed.
        blocked: The refused flag, or ``None``.
    """
    answer = client.put(f"{_ROUTE}/claude-code/settings", json={"values": {"launchFlags": flags}})
    if blocked is None:
        assert answer.status_code == 200
        assert cli_settings.launch_flags("claude-code") == flags.split()
    else:
        assert (answer.status_code, answer.json()["detail"]) == (422, {"code": "flag_blocked", "name": blocked})
