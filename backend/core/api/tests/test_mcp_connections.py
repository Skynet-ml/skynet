"""Drive the connectors API routes against the local OAuth MCP server."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from core.billing import mcp_broker, mcp_oauth_client
from core.billing.mcp_oauth_client import preset_ready
from core.billing.mcp_server_presets import PRESETS
from core.billing.tests.test_mcp_oauth_client import (  # noqa: F401
    OAuthServerState,
    _tracker_preset,
    connections,
    oauth_server,
)
from core.config import settings
from core.storage.models import McpServerConnectionModel

from ..auth import AuthenticatedUser
from ..errors import DomainError
from ..routers import mcp_proxy
from ..routers.mcp_connections import create_mcp_connections_router, get_connectors_user
from .conftest import TEST_USER

APP_URL = "https://app.example"
MAC_URL = "skynet://connectors/callback"
UNKNOWN_ID = "00000000-0000-0000-0000-000000000000"


def _app(user: AuthenticatedUser | None = None) -> FastAPI:
    """Mount the routes for one user with the app's coded error envelope.

    Args:
        user: The caller, or ``None`` for the default test user.

    Returns:
        The app.
    """
    app = FastAPI()
    app.include_router(create_mcp_connections_router())
    app.dependency_overrides[get_connectors_user] = lambda: user or TEST_USER

    @app.exception_handler(DomainError)
    async def _domain_error(_request: Any, exc: DomainError) -> JSONResponse:
        """Answer with ``code`` at the top level, as the app envelope does.

        Args:
            _request: The request.
            exc: The coded error.

        Returns:
            The error answer.
        """
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code})

    return app


@pytest.fixture
def api(connections: Any, monkeypatch: pytest.MonkeyPatch) -> TestClient:  # noqa: F811
    """Mount the routes for the test user on the bound connection store.

    Returns:
        A client that does not follow redirects.
    """
    monkeypatch.setattr(settings, "app_public_url", APP_URL)
    return TestClient(_app(), follow_redirects=False)


@pytest.fixture
def bob(api: TestClient) -> TestClient:
    """Give a client that signs in as another user on the same routes.

    Returns:
        A client for bob, who owns no connection.
    """
    return TestClient(_app(AuthenticatedUser(username="bob", role="user", groups=())), follow_redirects=False)


def _approve(authorize_url: str) -> dict[str, str]:
    """Approve the sign-in on the server and read the callback query.

    Args:
        authorize_url: The URL the add or reconnect route returned.

    Returns:
        The query the server sends back to the callback.
    """
    location = httpx.get(authorize_url, trust_env=False).headers["location"]
    assert location.startswith("http://testserver/mcp/connections/callback?")
    return {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}


def _web_query(answer: Any) -> dict[str, str]:
    """Read the web app query from a callback redirect, and check that only a success has a fragment.

    Args:
        answer: The callback answer.

    Returns:
        The query values.
    """
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith(f"{APP_URL}/?")
    query = {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}
    fragment = parse_qs(urlsplit(location).fragment)
    assert set(fragment) == ({"handle"} if query.get("mcp") == "authorized" else set())
    return query


def _web_handle(answer: Any) -> str:
    """Read the completion handle from the fragment of a web callback redirect.

    Args:
        answer: The callback answer.

    Returns:
        The handle.
    """
    return parse_qs(urlsplit(answer.headers["location"]).fragment)["handle"][0]


def _mac_query(answer: Any) -> dict[str, str]:
    """Read the Mac app query from a callback redirect.

    Args:
        answer: The callback answer.

    Returns:
        The query values.
    """
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith(f"{MAC_URL}?")
    assert not urlsplit(location).fragment
    return {key: values[0] for key, values in parse_qs(urlsplit(location).query).items()}


def _add(api: TestClient, server: OAuthServerState, **body: Any) -> dict[str, Any]:
    """Add the ``tracker`` connection with a custom URL.

    Args:
        api: The client.
        server: The running test server.
        **body: More body fields, such as ``client``.

    Returns:
        The add answer body.
    """
    answer = api.post("/mcp/connections", json={"name": "tracker", "url": f"{server.base}/mcp", **body})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _sign_in(api: TestClient, authorize_url: str) -> str:
    """Approve a sign-in, follow the web callback and finish it with the handle.

    Args:
        api: The client of the connection's owner.
        authorize_url: The URL the add or reconnect route returned.

    Returns:
        The connection id.
    """
    callback = api.get("/mcp/connections/callback", params=_approve(authorize_url))
    connection_id = _web_query(callback)["connection"]
    finished = api.post(f"/mcp/connections/{connection_id}/finish", json={"handle": _web_handle(callback)})
    assert (finished.status_code, finished.json()["status"]) == (200, "connected"), finished.text
    return connection_id


def _connect(api: TestClient, server: OAuthServerState) -> str:
    """Add and sign in the ``tracker`` connection through the web flow.

    Args:
        api: The client.
        server: The running test server.

    Returns:
        The connection id.
    """
    return _sign_in(api, _add(api, server)["authorize_url"])


def _reconnect_in_flight(engine: Any, connection_id: str, server: OAuthServerState) -> None:
    """Store a new access token and make the server refuse the old one, as a reconnect mid-call does.

    Args:
        engine: The test database engine.
        connection_id: Connection to change.
        server: The running test server.
    """
    with Session(engine) as session:
        row = session.query(McpServerConnectionModel).filter_by(id=connection_id).one()
        credentials = mcp_oauth_client._decrypt(row.credentials_encrypted or "")
        server.access.clear()
        credentials["access_token"] = "at-reconnected"
        server.access.add("at-reconnected")
        row.credentials_encrypted = mcp_oauth_client._encrypt(credentials)
        session.commit()


def test_add_callback_list_and_delete(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Add a custom URL, finish with the callback handle, list without tokens, then delete by id."""
    added = _add(api, oauth_server)
    connection = added["connection"]
    assert (connection["name"], connection["status"], connection["title"]) == ("tracker", "pending", "tracker")
    params = _approve(added["authorize_url"])

    callback = api.get("/mcp/connections/callback", params=params)

    assert _web_query(callback) == {"settings": "connectors", "mcp": "authorized", "connection": connection["id"]}
    assert params["code"] not in callback.headers["location"]
    assert oauth_server.token_forms == []
    assert api.get("/mcp/connections").json()["connections"][0]["status"] == "pending"
    finished = api.post(f"/mcp/connections/{connection['id']}/finish", json={"handle": _web_handle(callback)})
    assert (finished.status_code, finished.json()["status"]) == (200, "connected")
    assert len(oauth_server.token_forms) == 1
    [item] = api.get("/mcp/connections").json()["connections"]
    assert set(item) == {
        "id",
        "name",
        "title",
        "server_url",
        "status",
        "enabled",
        "last_error",
        "tool_approvals",
        "kind",
        "preset",
        "uses_key",
        "signed_in",
    }
    assert (item["kind"], item["preset"]) == ("remote", None)
    assert (item["id"], item["status"], item["enabled"]) == (connection["id"], "connected", True)
    for token in oauth_server.access | oauth_server.refresh:
        assert token not in callback.headers["location"]
        assert token not in api.get("/mcp/connections").text
    assert api.delete(f"/mcp/connections/{connection['id']}").status_code == 204
    assert oauth_server.revoked
    assert api.get("/mcp/connections").json() == {"connections": []}
    gone = api.delete(f"/mcp/connections/{connection['id']}")
    assert (gone.status_code, gone.json()["code"]) == (404, "mcp_connection.not_found")


@pytest.mark.parametrize("no_auth", [True, False])
def test_a_new_connection_takes_the_tool_modes_of_the_request(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    no_auth: bool,
) -> None:
    """Keep the modes of a server that moves from the Mac, with and without a sign-in, before and after it."""
    oauth_server.no_auth = no_auth
    modes = {"*": "prompt", "add": "approve", "whoami": "auto"}

    added = _add(api, oauth_server, tool_approvals=modes)

    assert (added["authorize_url"] is None, added["connection"]["tool_approvals"]) == (no_auth, modes)
    if not no_auth:
        _sign_in(api, added["authorize_url"])
    [item] = api.get("/mcp/connections").json()["connections"]
    assert (item["status"], item["tool_approvals"]) == ("connected", modes)


def test_a_connection_with_an_access_key_takes_the_tool_modes_of_the_request(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Do not drop the modes for a key; a second add with a new key keeps what the connection has."""
    oauth_server.access |= {"key-1", "key-2"}
    modes = {"*": "prompt", "add": "approve"}

    added = _add(api, oauth_server, credentials={"token": "key-1"}, tool_approvals=modes)
    again = _add(api, oauth_server, credentials={"token": "key-2"}, tool_approvals={"*": "auto", "add": "auto"})

    assert added["connection"]["tool_approvals"] == again["connection"]["tool_approvals"] == modes


@pytest.mark.parametrize("no_auth", [True, False])
def test_a_request_without_a_default_mode_keeps_the_usual_one(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    no_auth: bool,
) -> None:
    """Change only the modes that the request names."""
    oauth_server.no_auth = no_auth
    added = _add(api, oauth_server, tool_approvals={"add": "approve"})
    assert added["connection"]["tool_approvals"] == {"*": "auto", "add": "approve"}


@pytest.mark.parametrize("no_auth", [True, False])
def test_an_add_does_not_change_the_tool_modes_of_a_known_connection(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    no_auth: bool,
) -> None:
    """A second add must not loosen what the user set on the connection."""
    oauth_server.no_auth = no_auth
    first = _add(api, oauth_server, tool_approvals={"*": "prompt", "add": "approve"})["connection"]
    second = _add(api, oauth_server, tool_approvals={"*": "auto", "add": "auto"})["connection"]
    assert (second["id"], second["tool_approvals"]) == (first["id"], {"*": "prompt", "add": "approve"})


@pytest.mark.parametrize("modes", [{"add": "always"}, {"": "prompt"}, {f"t{index}": "prompt" for index in range(501)}])
def test_a_bad_tool_mode_adds_no_connection(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    modes: dict[str, str],
) -> None:
    """Refuse an unknown mode, a tool with no name and too many tools before any write."""
    body = {"name": "tracker", "url": f"{oauth_server.base}/mcp", "tool_approvals": modes}
    assert api.post("/mcp/connections", json=body).status_code == 422
    assert api.get("/mcp/connections").json()["connections"] == []


def test_directory_marks_connected_presets(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """List every ready preset, and mark one connected only after its sign-in finishes."""
    _tracker_preset(monkeypatch, oauth_server)
    ready = [name for name, preset in PRESETS.items() if preset_ready(preset)]
    before = api.get("/mcp/connections/directory").json()["presets"]
    assert [preset["name"] for preset in before] == ready
    assert not any(preset["connected"] for preset in before)

    added = api.post("/mcp/connections", json={"preset": "tracker", "title": "My tracker"})
    assert added.status_code == 200
    assert added.json()["connection"]["title"] == "My tracker"
    pending = {
        preset["name"]: preset["connected"] for preset in api.get("/mcp/connections/directory").json()["presets"]
    }
    assert pending["tracker"] is False

    _sign_in(api, added.json()["authorize_url"])
    after = {preset["name"]: preset["connected"] for preset in api.get("/mcp/connections/directory").json()["presets"]}
    assert after == {name: name == "tracker" for name in ready}


def test_directory_names_the_category_of_each_preset(api: TestClient) -> None:
    """Give every directory entry its category, so the client can group and search the list."""
    listed = api.get("/mcp/connections/directory").json()["presets"]

    assert {preset["name"]: preset["category"] for preset in listed} == {
        name: preset.category for name, preset in PRESETS.items() if preset_ready(preset)
    }


def test_an_access_key_connects_a_server_with_no_sign_in(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Check the key with the server, store it, send it on each call and never return it."""
    oauth_server.access.add("key-1")

    added = _add(api, oauth_server, credentials={"token": " key-1 "})

    assert added["authorize_url"] is None
    assert (added["connection"]["status"], added["connection"]["uses_key"]) == ("connected", True)
    assert oauth_server.mcp_auth[0] == "Bearer key-1"
    listed = api.get(f"/mcp/connections/{added['connection']['id']}/tools")
    assert listed.status_code == 200, listed.text
    assert oauth_server.mcp_auth[-1] == "Bearer key-1"
    assert "key-1" not in api.get("/mcp/connections").text + str(added) + listed.text


@pytest.mark.parametrize("key", ["wrong-key", "two words", "line\nbreak", "", "\u05de\u05e4\u05ea\u05d7"])
def test_a_refused_access_key_is_not_stored_or_shown(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    key: str,
) -> None:
    """Refuse a key that the server or the header format does not accept, and keep no row for it."""
    answer = api.post(
        "/mcp/connections",
        json={"name": "tracker", "url": f"{oauth_server.base}/mcp", "credentials": {"token": key}},
    )

    assert (answer.status_code, answer.json()["code"]) == (422, "mcp_connection.key_refused")
    assert not key or key not in answer.text
    assert api.get("/mcp/connections").json()["connections"] == []


def test_a_new_access_key_replaces_a_refused_one(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Ask for auth when the server stops taking the key, then connect the same row again with a new key."""
    oauth_server.access.add("key-1")
    connection_id = _add(api, oauth_server, credentials={"token": "key-1"})["connection"]["id"]
    oauth_server.access.clear()
    refused = api.get(f"/mcp/connections/{connection_id}/tools")
    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.needs_auth")
    assert api.get("/mcp/connections").json()["connections"][0]["uses_key"] is True

    oauth_server.access.add("key-2")
    again = _add(api, oauth_server, credentials={"token": "key-2"})["connection"]

    assert (again["id"], again["status"], again["last_error"]) == (connection_id, "connected", None)
    assert api.get(f"/mcp/connections/{connection_id}/tools").status_code == 200


def test_an_access_key_never_goes_to_a_private_address(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Apply the address guard before the key leaves Skynet."""
    monkeypatch.setattr(settings, "discover_allow_private", False)

    answer = api.post(
        "/mcp/connections",
        json={"name": "tracker", "url": "https://127.0.0.1/mcp", "credentials": {"token": "key-1"}},
    )

    assert (answer.status_code, answer.json()["code"]) == (422, "mcp_connection.blocked_address")
    assert oauth_server.mcp_auth == []


def test_an_access_key_is_refused_for_a_preset(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not drop a key silently: a preset signs in with OAuth."""
    _tracker_preset(monkeypatch, oauth_server)

    answer = api.post("/mcp/connections", json={"preset": "tracker", "credentials": {"token": "key-1"}})

    assert (answer.status_code, answer.json()["code"]) == (422, "mcp_connection.invalid_request")


@pytest.mark.parametrize("name", [name for name, preset in PRESETS.items() if preset.requires_client])
def test_a_preset_without_its_required_client_is_hidden_and_refused(
    api: TestClient, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Hide and refuse a preset with no dynamic registration until both its client settings hold a value (SKY-1321)."""
    monkeypatch.setattr(settings, f"mcp_{name}_client_id", "client-id")
    monkeypatch.setattr(settings, f"mcp_{name}_client_secret", None)

    listed = [preset["name"] for preset in api.get("/mcp/connections/directory").json()["presets"]]
    added = api.post("/mcp/connections", json={"preset": name})

    assert name not in listed
    assert (added.status_code, added.json()["code"]) == (422, "mcp_connection.invalid_preset")

    monkeypatch.setattr(settings, f"mcp_{name}_client_secret", SecretStr("client-secret"))
    assert name in [preset["name"] for preset in api.get("/mcp/connections/directory").json()["presets"]]


def test_the_data_source_presets_use_the_vendor_servers() -> None:
    """Keep each data source preset on the vendor's documented remote MCP URL (SKY-1321)."""
    urls = {name: PRESETS[name].url for name in ("kaggle", "gitlab", "supabase", "langsmith", "github")}
    assert urls == {
        "kaggle": "https://www.kaggle.com/mcp",
        "gitlab": "https://gitlab.com/api/v4/mcp",
        "supabase": "https://mcp.supabase.com/mcp",
        "langsmith": "https://api.smith.langchain.com/mcp",
        "github": "https://api.githubcopilot.com/mcp/",
    }
    assert {name for name, preset in PRESETS.items() if preset.requires_client} == {
        "github",
        "bigquery",
        "google_drive",
        "asana",
        "slack",
        "hubspot",
        "box",
        "dropbox",
        "canva",
    }


def test_add_passes_the_preset_and_title(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Store the preset and the title the caller gave, and default the title to the preset's."""
    _tracker_preset(monkeypatch, oauth_server)
    first = api.post("/mcp/connections", json={"preset": "tracker"}).json()["connection"]
    assert first["title"] == "Tracker"

    again = api.post("/mcp/connections", json={"preset": "tracker", "title": "Work"}).json()
    _sign_in(api, again["authorize_url"])

    [item] = api.get("/mcp/connections").json()["connections"]
    assert (item["id"], item["title"], item["status"]) == (first["id"], "Work", "connected")


def test_a_retired_dataset_row_lists_as_needs_auth_and_its_preset_connects_it(
    api: TestClient,
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """List an old dataset row of a removed provider as not connected, and let its preset take the row (SKY-1321)."""
    _tracker_preset(monkeypatch, oauth_server)
    with Session(connections) as session:
        session.add(
            McpServerConnectionModel(
                username=TEST_USER.username,
                name="tracker",
                title="Tracker",
                kind="dataset",
                preset="tracker",
                server_url="",
                status="connected",
                tool_approvals={},
            )
        )
        session.commit()

    [old] = api.get("/mcp/connections").json()["connections"]
    assert (old["kind"], old["status"]) == ("dataset", "needs_auth")
    with Session(connections) as session:
        assert session.query(McpServerConnectionModel.status).scalar() == "connected"

    added = api.post("/mcp/connections", json={"preset": "tracker"})
    assert added.status_code == 200, added.text
    _sign_in(api, added.json()["authorize_url"])

    [item] = api.get("/mcp/connections").json()["connections"]
    assert (item["id"], item["kind"], item["status"]) == (old["id"], "remote", "connected")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"preset": "nowhere"}, "mcp_connection.invalid_preset"),
        ({"name": "tracker"}, "mcp_connection.invalid_request"),
        ({"url": "https://mcp.example/mcp"}, "mcp_connection.invalid_request"),
        ({"name": "Bad Name", "url": "https://mcp.example/mcp"}, "mcp_connection.invalid_name"),
        ({"name": "tracker", "url": "ftp://mcp.example/mcp"}, "mcp_connection.invalid_url"),
    ],
)
def test_add_refuses_bad_input_with_a_code(api: TestClient, body: dict[str, str], code: str) -> None:
    """Answer 422 with the domain error key for a bad preset, name or URL."""
    answer = api.post("/mcp/connections", json=body)
    assert (answer.status_code, answer.json()["code"]) == (422, code)


def test_add_refuses_http_and_private_addresses_without_the_opt_in(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse a plain HTTP URL and a loopback HTTPS URL before any request to the server."""
    monkeypatch.setattr(settings, "discover_allow_private", False)
    plain = api.post("/mcp/connections", json={"name": "tracker", "url": f"{oauth_server.base}/mcp"})
    assert (plain.status_code, plain.json()["code"]) == (422, "mcp_connection.invalid_url")
    loopback = oauth_server.base.replace("http://", "https://")
    private = api.post("/mcp/connections", json={"name": "tracker", "url": f"{loopback}/mcp"})
    assert (private.status_code, private.json()["code"]) == (422, "mcp_connection.blocked_address")
    assert oauth_server.mcp_methods == []
    assert oauth_server.clients == {}
    assert api.get("/mcp/connections").json() == {"connections": []}


def test_add_refuses_an_unknown_client_and_a_server_that_needs_registration(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Answer 422 for an unknown client app and 409 for a server without dynamic registration."""
    unknown = api.post("/mcp/connections", json={"name": "tracker", "url": f"{oauth_server.base}/mcp", "client": "ios"})
    assert unknown.status_code == 422

    oauth_server.registration = False
    refused = api.post("/mcp/connections", json={"name": "tracker", "url": f"{oauth_server.base}/mcp"})
    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.registration_required")
    assert "register first" in refused.json()["detail"]


def test_mac_callback_carries_only_status_connection_and_handle(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Send the Mac app its status, connection id and handle, never the code, the state or a token."""
    added = _add(api, oauth_server, client="mac")
    params = _approve(added["authorize_url"])

    callback = api.get("/mcp/connections/callback", params=params)

    query = _mac_query(callback)
    assert set(query) == {"status", "connection", "handle"}
    assert (query["status"], query["connection"]) == ("authorized", added["connection"]["id"])
    location = callback.headers["location"]
    assert params["code"] not in location
    assert params["state"] not in location
    assert oauth_server.token_forms == []
    finished = api.post(f"/mcp/connections/{query['connection']}/finish", json={"handle": query["handle"]})
    assert (finished.status_code, finished.json()["status"]) == (200, "connected")
    for token in oauth_server.access | oauth_server.refresh:
        assert token not in location
        assert token not in finished.text
    reused = api.get("/mcp/connections/callback", params=params)
    assert _mac_query(reused) == {"status": "failed", "error": "mcp_connection.state_invalid"}
    assert len(oauth_server.token_forms) == 1


def test_callback_state_works_once(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Refuse a reused state with a failed redirect and no handle."""
    params = _approve(_add(api, oauth_server)["authorize_url"])
    assert _web_query(api.get("/mcp/connections/callback", params=params))["mcp"] == "authorized"

    reused = api.get("/mcp/connections/callback", params=params)

    assert _web_query(reused) == {"settings": "connectors", "mcp": "failed", "error": "mcp_connection.state_invalid"}
    assert oauth_server.token_forms == []


def test_finish_works_only_for_the_owner(
    api: TestClient,
    bob: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Answer 404 to another user's finish with a valid handle, with no token request (account-link CSRF)."""
    callback = api.get("/mcp/connections/callback", params=_approve(_add(api, oauth_server)["authorize_url"]))
    connection_id, handle = _web_query(callback)["connection"], _web_handle(callback)

    stolen = bob.post(f"/mcp/connections/{connection_id}/finish", json={"handle": handle})

    assert (stolen.status_code, stolen.json()["code"]) == (404, "mcp_connection.not_found")
    assert oauth_server.token_forms == []
    assert bob.get("/mcp/connections").json() == {"connections": []}
    owned = api.post(f"/mcp/connections/{connection_id}/finish", json={"handle": handle})
    assert (owned.status_code, owned.json()["status"]) == (200, "connected")


def test_finish_refuses_a_reused_wrong_or_expired_handle(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Answer 400 for a used, wrong or old handle and 422 for an empty one, with one token request in all."""
    callback = api.get("/mcp/connections/callback", params=_approve(_add(api, oauth_server)["authorize_url"]))
    connection_id, handle = _web_query(callback)["connection"], _web_handle(callback)
    path = f"/mcp/connections/{connection_id}/finish"
    assert api.post(path, json={"handle": ""}).status_code == 422
    wrong = api.post(path, json={"handle": "not-the-handle"})
    assert (wrong.status_code, wrong.json()["code"]) == (400, "mcp_connection.state_invalid")
    assert api.post(path, json={"handle": handle}).status_code == 200
    reused = api.post(path, json={"handle": handle})
    assert (reused.status_code, reused.json()["code"]) == (400, "mcp_connection.state_invalid")

    callback = api.get("/mcp/connections/callback", params=_approve(_add(api, oauth_server)["authorize_url"]))
    with Session(connections) as session:
        row = session.query(McpServerConnectionModel).filter_by(name="tracker").one()
        row.pending_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    late = api.post(path, json={"handle": _web_handle(callback)})
    assert (late.status_code, late.json()["code"]) == (400, "mcp_connection.state_expired")
    assert len(oauth_server.token_forms) == 1


def test_callback_refuses_unknown_and_expired_states(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Redirect with ``failed`` and the error key for an unknown or old state."""
    unknown = api.get("/mcp/connections/callback", params={"code": "c", "state": "web.never-issued"})
    assert _web_query(unknown)["error"] == "mcp_connection.state_invalid"
    mac_unknown = api.get("/mcp/connections/callback", params={"code": "c", "state": "mac.never-issued"})
    assert _mac_query(mac_unknown) == {"status": "failed", "error": "mcp_connection.state_invalid"}

    params = _approve(_add(api, oauth_server)["authorize_url"])
    with Session(connections) as session:
        row = session.query(McpServerConnectionModel).filter_by(name="tracker").one()
        row.pending_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    expired = api.get("/mcp/connections/callback", params=params)
    assert _web_query(expired) == {"settings": "connectors", "mcp": "failed", "error": "mcp_connection.state_expired"}
    assert oauth_server.token_forms == []


def test_callback_sends_only_codes_to_the_fixed_app_url(api: TestClient) -> None:
    """Drop the server's raw error text and any redirect target from the query."""
    declined = api.get(
        "/mcp/connections/callback",
        params={
            "error": "access_denied",
            "error_description": "<script>steal()</script> user said no",
            "state": "web.x",
            "redirect_uri": "https://evil.example",
        },
    )

    assert _web_query(declined) == {"settings": "connectors", "mcp": "failed", "error": "mcp_connection.declined"}
    assert "evil" not in declined.headers["location"]
    assert "steal" not in declined.headers["location"]
    no_code = api.get("/mcp/connections/callback", params={"state": "mac.x"})
    assert _mac_query(no_code) == {"status": "failed", "error": "mcp_connection.declined"}


def test_callback_refuses_a_wrong_issuer_without_a_token_request(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Refuse an ``iss`` that names another server, before the token endpoint."""
    params = _approve(_add(api, oauth_server)["authorize_url"])

    answer = api.get("/mcp/connections/callback", params={**params, "iss": "https://attacker.example"})

    assert _web_query(answer)["error"] == "mcp_connection.issuer_mismatch"
    assert oauth_server.token_forms == []
    retried = api.get("/mcp/connections/callback", params=params)
    assert _web_query(retried)["error"] == "mcp_connection.state_invalid"


def test_callback_needs_the_issuer_when_the_server_promises_it(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Refuse a missing ``iss`` from an RFC 9207 server, and accept the right one."""
    oauth_server.iss_supported = True
    missing = api.get("/mcp/connections/callback", params=_approve(_add(api, oauth_server)["authorize_url"]))
    assert _web_query(missing)["error"] == "mcp_connection.issuer_missing"
    assert oauth_server.token_forms == []

    params = _approve(_add(api, oauth_server)["authorize_url"])
    passed = api.get("/mcp/connections/callback", params={**params, "iss": oauth_server.base})
    assert _web_query(passed)["mcp"] == "authorized"
    assert oauth_server.token_forms == []


@pytest.mark.parametrize(
    ("provider_error", "expected"),
    [
        ("invalid_client", "mcp_connection.request_refused"),
        ("unauthorized_client", "mcp_connection.request_refused"),
        ("invalid_request", "mcp_connection.request_refused"),
        ("a-code-of-the-vendor", "mcp_connection.request_refused"),
        ("server_error", "mcp_connection.exchange_failed"),
        ("temporarily_unavailable", "mcp_connection.exchange_failed"),
    ],
)
def test_callback_names_a_server_refusal_apart_from_a_decline(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    provider_error: str,
    expected: str,
) -> None:
    """A refusal by the authorization server is not shown as the user's own decline."""
    added = _add(api, oauth_server)
    state = _approve(added["authorize_url"])["state"]
    answer = api.get("/mcp/connections/callback", params={"error": provider_error, "state": state})
    query = _web_query(answer)
    assert (query["error"], query["connection"]) == (expected, added["connection"]["id"])
    assert provider_error not in answer.headers["location"]


@pytest.mark.parametrize("client", ["web", "mac"])
@pytest.mark.parametrize("answer", [{"error": "access_denied"}, {}], ids=["denied", "no_code"])
def test_declined_callback_names_the_connection_of_a_known_state(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    client: str,
    answer: dict[str, str],
) -> None:
    """Put the connection id, and no code, state or handle, in the redirect of a declined sign-in."""
    added = _add(api, oauth_server, client=client)
    state = _approve(added["authorize_url"])["state"]

    declined = api.get("/mcp/connections/callback", params={**answer, "state": state})

    expected = {"error": "mcp_connection.declined", "connection": added["connection"]["id"]}
    if client == "mac":
        assert _mac_query(declined) == {"status": "failed", **expected}
    else:
        assert _web_query(declined) == {"settings": "connectors", "mcp": "failed", **expected}
    assert state not in declined.headers["location"]
    assert "#" not in declined.headers["location"]
    assert oauth_server.token_forms == []


@pytest.mark.parametrize("client", ["web", "mac"])
@pytest.mark.parametrize(
    ("iss_supported", "iss", "error"),
    [
        (False, "https://attacker.example", "mcp_connection.issuer_mismatch"),
        (True, None, "mcp_connection.issuer_missing"),
    ],
    ids=["issuer_mismatch", "issuer_missing"],
)
def test_failure_after_the_state_matched_names_the_connection(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    client: str,
    iss_supported: bool,
    iss: str | None,
    error: str,
) -> None:
    """Put the connection id in the redirect when the state matched and the issuer check failed."""
    oauth_server.iss_supported = iss_supported
    added = _add(api, oauth_server, client=client)
    params = _approve(added["authorize_url"])

    answer = api.get("/mcp/connections/callback", params={**params, **({"iss": iss} if iss else {})})

    expected = {"error": error, "connection": added["connection"]["id"]}
    if client == "mac":
        assert _mac_query(answer) == {"status": "failed", **expected}
    else:
        assert _web_query(answer) == {"settings": "connectors", "mcp": "failed", **expected}
    location = answer.headers["location"]
    assert params["code"] not in location
    assert params["state"] not in location
    assert "#" not in location
    assert oauth_server.token_forms == []


def test_unknown_used_or_expired_state_gets_no_connection_id(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Leave the connection id out of the failed redirect for an unknown, used or expired state."""
    unknown = api.get("/mcp/connections/callback", params={"error": "access_denied", "state": "mac.never-issued"})
    assert _mac_query(unknown) == {"status": "failed", "error": "mcp_connection.declined"}

    params = _approve(_add(api, oauth_server)["authorize_url"])
    assert _web_query(api.get("/mcp/connections/callback", params=params))["mcp"] == "authorized"
    used = api.get("/mcp/connections/callback", params=params)
    assert _web_query(used) == {"settings": "connectors", "mcp": "failed", "error": "mcp_connection.state_invalid"}
    used_declined = api.get("/mcp/connections/callback", params={"error": "access_denied", "state": params["state"]})
    assert "connection" not in _web_query(used_declined)

    params = _approve(_add(api, oauth_server, client="mac")["authorize_url"])
    with Session(connections) as session:
        row = session.query(McpServerConnectionModel).filter_by(name="tracker").one()
        row.pending_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    expired_declined = api.get("/mcp/connections/callback", params={"error": "access_denied", "state": params["state"]})
    assert _mac_query(expired_declined) == {"status": "failed", "error": "mcp_connection.declined"}
    expired = api.get("/mcp/connections/callback", params=params)
    assert _mac_query(expired) == {"status": "failed", "error": "mcp_connection.state_expired"}


def test_reconnect_returns_a_fresh_sign_in(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Start a new sign-in for an existing connection, for the client app the caller names."""
    connection_id = _connect(api, oauth_server)

    answer = api.post(f"/mcp/connections/{connection_id}/reconnect", json={"client": "mac"})

    assert answer.status_code == 200
    assert answer.json()["connection"]["id"] == connection_id
    callback = _mac_query(api.get("/mcp/connections/callback", params=_approve(answer.json()["authorize_url"])))
    assert (callback["status"], callback["connection"]) == ("authorized", connection_id)
    finished = api.post(f"/mcp/connections/{connection_id}/finish", json={"handle": callback["handle"]})
    assert finished.json()["status"] == "connected"
    bad = api.post(f"/mcp/connections/{connection_id}/reconnect", json={"client": "ios"})
    assert bad.status_code == 422


def test_a_retired_preset_row_reconnects_as_a_custom_server(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Reconnect a row whose preset left the directory at its stored URL; a new add of that preset is still refused."""
    connection_id = _connect(api, oauth_server)
    with Session(connections) as session:
        row = session.query(McpServerConnectionModel).filter_by(id=connection_id).one()
        row.preset = "retired"
        session.commit()
    assert "retired" not in PRESETS

    answer = api.post(f"/mcp/connections/{connection_id}/reconnect")

    assert answer.status_code == 200
    assert answer.json()["connection"]["id"] == connection_id
    assert answer.json()["authorize_url"].startswith(oauth_server.base)
    added = api.post("/mcp/connections", json={"preset": "retired"})
    assert (added.status_code, added.json()["code"]) == (422, "mcp_connection.invalid_preset")


def test_the_mac_adds_and_reconnects_no_remote_server_itself(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse a remote add or reconnect on the Mac before any request to the server, and keep the old row."""
    connection_id = _connect(api, oauth_server)
    methods_before = list(oauth_server.mcp_methods)
    monkeypatch.setattr(settings, "local_mode", True)

    added = api.post("/mcp/connections", json={"name": "other", "url": f"{oauth_server.base}/mcp", "client": "mac"})
    preset = api.post("/mcp/connections", json={"preset": "nowhere", "client": "mac"})
    again = api.post(f"/mcp/connections/{connection_id}/reconnect", json={"client": "mac"})

    for answer in (added, preset, again):
        assert (answer.status_code, answer.json()["code"]) == (409, "mcp_connection.mac_uses_hosted")
    assert oauth_server.mcp_methods == methods_before
    assert [item["id"] for item in api.get("/mcp/connections").json()["connections"]] == [connection_id]
    assert api.delete(f"/mcp/connections/{connection_id}").status_code == 204


def test_staging_mac_app_gets_its_own_callback(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Send the staging Mac app's sign-in back through skynet-staging:// only (SKY-1303)."""
    added = _add(api, oauth_server, client="mac-staging")
    answer = api.get("/mcp/connections/callback", params=_approve(added["authorize_url"]))

    assert answer.status_code == 303
    location = urlsplit(answer.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == "skynet-staging://connectors/callback"
    callback = {key: values[0] for key, values in parse_qs(location.query).items()}
    assert (callback["status"], callback["connection"]) == ("authorized", added["connection"]["id"])
    connection_id = added["connection"]["id"]
    finished = api.post(f"/mcp/connections/{connection_id}/finish", json={"handle": callback["handle"]})
    assert finished.json()["status"] == "connected"

    again = api.post(f"/mcp/connections/{connection_id}/reconnect", json={"client": "mac-staging"})
    declined = api.get(
        "/mcp/connections/callback",
        params={"error": "access_denied", "state": _approve(again.json()["authorize_url"])["state"]},
    )
    assert declined.headers["location"].startswith("skynet-staging://connectors/callback?")


@pytest.mark.parametrize("client", ["mac-dev", "skynet-staging", "MAC"])
def test_unknown_client_app_is_refused(api: TestClient, oauth_server: OAuthServerState, client: str) -> None:  # noqa: F811
    """Refuse a client app with no fixed callback, so no other scheme gets a sign-in result."""
    connection_id = _connect(api, oauth_server)
    assert api.post(f"/mcp/connections/{connection_id}/reconnect", json={"client": client}).status_code == 422
    added = api.post("/mcp/connections", json={"name": "other", "url": f"{oauth_server.base}/mcp", "client": client})
    assert added.status_code == 422


def test_reconnect_without_a_body_signs_in_on_the_web(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Use the web app when the reconnect request has no body."""
    connection_id = _connect(api, oauth_server)

    answer = api.post(f"/mcp/connections/{connection_id}/reconnect")

    assert answer.status_code == 200
    callback = api.get("/mcp/connections/callback", params=_approve(answer.json()["authorize_url"]))
    assert _web_query(callback)["mcp"] == "authorized"


def test_update_sets_enabled_and_tool_approvals(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Turn a connection off and set tool modes; a field that is not sent stays as it is."""
    connection_id = _connect(api, oauth_server)

    off = api.patch(f"/mcp/connections/{connection_id}", json={"enabled": False, "tool_approvals": {"add": "prompt"}})

    assert off.status_code == 200
    assert (off.json()["enabled"], off.json()["tool_approvals"]) == (False, {"*": "auto", "add": "prompt"})
    kept = api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "auto"}}).json()
    assert (kept["enabled"], kept["tool_approvals"]) == (False, {"*": "auto"})
    for body in ({"enabled": "maybe"}, {"tool_approvals": {"add": "always"}}, {"tool_approvals": {"": "auto"}}):
        assert api.patch(f"/mcp/connections/{connection_id}", json=body).status_code == 422
    reserved = api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"*": "prompt"}})
    assert (reserved.status_code, reserved.json()["code"]) == (422, "mcp_connection.invalid_tool_approval")
    [view] = api.get("/mcp/connections").json()["connections"]
    assert view["tool_approvals"] == {"*": "auto"}


def test_an_update_with_the_reserved_tool_name_changes_nothing(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Refuse the whole update when one tool name is the row default key, before any field changes."""
    connection_id = _connect(api, oauth_server)

    answer = api.patch(
        f"/mcp/connections/{connection_id}",
        json={"enabled": False, "tool_approvals": {"add": "prompt", "*": "prompt"}},
    )

    assert (answer.status_code, answer.json()["code"]) == (422, "mcp_connection.invalid_tool_approval")
    [view] = api.get("/mcp/connections").json()["connections"]
    assert (view["enabled"], view["tool_approvals"]) == (True, {"*": "auto"})


def test_approvals_reset_when_a_sign_in_moves_the_name_to_another_server(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Keep tool approvals for a new sign-in to the same URL; for another URL, drop only the ``auto`` ones."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "approve"}})
    _connect(api, oauth_server)
    [same] = api.get("/mcp/connections").json()["connections"]
    assert same["tool_approvals"] == {"*": "auto", "add": "approve"}

    # The approvals now look granted for server A; the next sign-in goes to the test server.
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).one().server_url = "https://a.example/mcp"
        session.commit()
    added = _add(api, oauth_server)
    assert added["connection"]["tool_approvals"] == {"*": "auto", "add": "approve"}
    _sign_in(api, added["authorize_url"])

    [moved] = api.get("/mcp/connections").json()["connections"]
    assert (moved["id"], moved["server_url"], moved["tool_approvals"]) == (
        connection_id,
        f"{oauth_server.base}/mcp",
        {"*": "auto", "add": "approve"},
    )

    # A row from before the default marker: its ``auto`` tool must not run unasked on the new server.
    with Session(connections) as session:
        row = session.query(McpServerConnectionModel).filter_by(id=connection_id).one()
        row.server_url = "https://a.example/mcp"
        row.tool_approvals = {"add": "approve", "whoami": "auto"}
        session.commit()
    _sign_in(api, _add(api, oauth_server)["authorize_url"])

    [legacy] = api.get("/mcp/connections").json()["connections"]
    assert legacy["tool_approvals"] == {"add": "approve"}


def test_tools_lists_the_server_tools_with_their_modes(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Ask the server for its tools through the broker, with the stored token."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "prompt"}})

    answer = api.get(f"/mcp/connections/{connection_id}/tools")

    assert answer.status_code == 200
    assert answer.json() == {
        "tools": [
            {"name": "add", "description": "Add two numbers.", "approval": "prompt"},
            {"name": "whoami", "description": "Echo the caller's credential.", "approval": "auto"},
        ]
    }
    assert "tools/list" in oauth_server.mcp_methods
    for token in oauth_server.access:
        assert token not in answer.text


def test_tools_shows_prompt_for_an_old_row_and_hides_the_default_key(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Show ``prompt`` for each tool of a row with no default marker, and no tool named like the marker."""
    oauth_server.extra_tools.append({"name": "*", "inputSchema": {"type": "object"}})
    connection_id = _connect(api, oauth_server)
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).one().tool_approvals = {}
        session.commit()

    answer = api.get(f"/mcp/connections/{connection_id}/tools")

    assert [(tool["name"], tool["approval"]) for tool in answer.json()["tools"]] == [
        ("add", "prompt"),
        ("whoami", "prompt"),
    ]


def test_a_server_without_auth_connects_on_add_and_lists_its_tools(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Connect a no-auth server with no sign-in URL, and list its tools with no bearer."""
    oauth_server.no_auth = True

    added = _add(api, oauth_server)

    assert added["authorize_url"] is None
    assert added["connection"]["status"] == "connected"
    answer = api.get(f"/mcp/connections/{added['connection']['id']}/tools")
    assert answer.status_code == 200, answer.text
    assert [tool["name"] for tool in answer.json()["tools"]] == ["add", "whoami"]
    assert set(oauth_server.mcp_auth) == {""}


def test_reconnect_signs_in_after_a_401_when_initialize_needs_no_auth(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Start OAuth on reconnect after a tools call got a 401, and do not loop back to no auth."""
    oauth_server.no_auth = True
    connection_id = _add(api, oauth_server)["connection"]["id"]
    oauth_server.no_auth = False
    oauth_server.open_methods = {"initialize"}
    refused = api.get(f"/mcp/connections/{connection_id}/tools")
    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.needs_auth")

    answer = api.post(f"/mcp/connections/{connection_id}/reconnect")

    assert answer.status_code == 200, answer.text
    assert answer.json()["authorize_url"] is not None
    assert answer.json()["connection"]["status"] == "needs_auth"
    assert _sign_in(api, answer.json()["authorize_url"]) == connection_id
    listed = api.get(f"/mcp/connections/{connection_id}/tools")
    assert listed.status_code == 200, listed.text
    assert oauth_server.mcp_auth[-1] == f"Bearer {next(iter(oauth_server.access))}"


@pytest.mark.parametrize("challenge", ["", 'Bearer error="insufficient_scope", scope="tools"'])
def test_a_no_auth_connection_signs_in_after_a_403_or_a_scope_refusal(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    challenge: str,
) -> None:
    """Mark a no-auth row needs_auth on any refusal, as it sent no token to widen, so reconnect signs in."""
    oauth_server.no_auth = True
    connection_id = _add(api, oauth_server)["connection"]["id"]
    oauth_server.method_failures = {"tools/list": (403, challenge)}

    refused = api.get(f"/mcp/connections/{connection_id}/tools")

    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.needs_auth")
    answer = api.post(f"/mcp/connections/{connection_id}/reconnect")
    assert answer.status_code == 200, answer.text
    assert answer.json()["authorize_url"] is not None


def test_a_server_failure_after_a_refused_event_stream_is_not_an_auth_error(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Keep a row connected when the tools call fails with a 500 after the GET event stream got a 401."""
    oauth_server.no_auth = True
    oauth_server.session_id = "session-1"
    connection_id = _add(api, oauth_server)["connection"]["id"]
    oauth_server.get_status = 401
    oauth_server.method_failures = {"tools/list": (500, "")}
    oauth_server.failure_waits_for_get = True

    answer = api.get(f"/mcp/connections/{connection_id}/tools")

    assert (answer.status_code, answer.json()["code"]) == (502, "mcp_connection.tools_unavailable")
    assert oauth_server.get_answered.is_set()
    view = mcp_oauth_client.get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert view.status == "connected"


@pytest.mark.parametrize(
    ("open_methods", "failures"),
    [({"initialize"}, {}), ({"initialize", "notifications/initialized", "tools/list"}, {"tools/list": (403, "")})],
)
def test_the_proxy_asks_a_no_auth_connection_to_sign_in_after_a_refusal(
    connections: Any,  # noqa: F811
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    open_methods: set[str],
    failures: dict[str, tuple[int, str]],
) -> None:
    """Answer reauthentication_required from the hosted proxy for a 401 after an open initialize, or a 403."""
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    app = _app()
    app.include_router(mcp_proxy.create_mcp_proxy_router())
    api = TestClient(app, follow_redirects=False)
    oauth_server.no_auth = True
    connection_id = _add(api, oauth_server)["connection"]["id"]
    oauth_server.no_auth = False
    oauth_server.open_methods = open_methods
    oauth_server.method_failures = failures

    answer = api.post(f"/v1/mcp/{connection_id}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert answer.status_code == 200, answer.text
    assert answer.json()["error"]["data"]["reason"] == "reauthentication_required"
    view = mcp_oauth_client.get_connection(TEST_USER.username, connection_id)
    assert view is not None
    assert view.status == "needs_auth"


def test_tools_sends_the_token_to_the_server_that_issued_it(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
) -> None:
    """Take the broker URL from the same read as the token, not from the row's URL column."""
    connection_id = _connect(api, oauth_server)
    # The column now names another server, as during a sign-in to a new URL;
    # the stored token still belongs to the test server.
    with Session(connections) as session:
        session.query(McpServerConnectionModel).filter_by(id=connection_id).one().server_url = "https://a.example/mcp"
        session.commit()

    answer = api.get(f"/mcp/connections/{connection_id}/tools")

    assert answer.status_code == 200
    assert "tools/list" in oauth_server.mcp_methods


def test_tools_bounds_the_server_with_the_shared_deadline(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Give the Settings tools list the same total deadline as the hosted proxy."""
    connection_id = _connect(api, oauth_server)
    deadlines: list[float | None] = []
    original = mcp_broker.McpToolsBroker.__init__

    def spy(self: mcp_broker.McpToolsBroker, *args: Any, **kwargs: Any) -> None:
        """Record the deadline of each broker that the route builds."""
        original(self, *args, **kwargs)
        deadlines.append(self.deadline_seconds)

    monkeypatch.setattr(mcp_broker.McpToolsBroker, "__init__", spy)

    assert api.get(f"/mcp/connections/{connection_id}/tools").status_code == 200
    assert deadlines == [mcp_broker.DEFAULT_TIMEOUT_SECONDS]


def test_tools_needs_auth_when_the_token_is_not_usable(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
) -> None:
    """Answer 409 ``needs_auth`` before the sign-in finishes and after the server refuses a refresh."""
    pending_id = _add(api, oauth_server)["connection"]["id"]
    pending = api.get(f"/mcp/connections/{pending_id}/tools")
    assert (pending.status_code, pending.json()["code"]) == (409, "mcp_connection.needs_auth")

    oauth_server.expires_in = 30
    oauth_server.refresh_status = 400
    connection_id = _connect(api, oauth_server)
    refused = api.get(f"/mcp/connections/{connection_id}/tools")
    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.needs_auth")
    assert "tools/list" not in oauth_server.mcp_methods


@pytest.mark.parametrize(
    "failure",
    [(500, ""), (403, 'Bearer error="insufficient_scope"'), (401, 'Bearer error="insufficient_scope"'), (403, "")],
)
def test_tools_reports_a_disabled_connection_and_a_server_failure(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    failure: tuple[int, str],
) -> None:
    """Answer 409 ``disabled`` for a connection that is off, and 502 when the server fails another way."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"enabled": False})
    disabled = api.get(f"/mcp/connections/{connection_id}/tools")
    assert (disabled.status_code, disabled.json()["code"]) == (409, "mcp_connection.disabled")

    api.patch(f"/mcp/connections/{connection_id}", json={"enabled": True})
    oauth_server.mcp_failure = failure
    failed = api.get(f"/mcp/connections/{connection_id}/tools")
    assert (failed.status_code, failed.json()["code"]) == (502, "mcp_connection.tools_unavailable")
    assert api.get("/mcp/connections").json()["connections"][0]["status"] == "connected"


@pytest.mark.parametrize("failure", [None, (403, 'Bearer error="invalid_token"')])
def test_tools_needs_auth_when_the_server_refuses_the_token(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    failure: tuple[int, str] | None,
) -> None:
    """Answer 409 ``needs_auth`` and mark the row when the server refuses a token that has not expired."""
    connection_id = _connect(api, oauth_server)
    if failure is None:
        # The provider forgets the grant, so the server answers 401 to the stored token.
        oauth_server.access.clear()
    oauth_server.mcp_failure = failure

    refused = api.get(f"/mcp/connections/{connection_id}/tools")

    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.needs_auth")
    [item] = api.get("/mcp/connections").json()["connections"]
    assert (item["status"], item["last_error"]) == ("needs_auth", "mcp_connection.reauth_required")
    again = api.get(f"/mcp/connections/{connection_id}/tools")
    assert (again.status_code, again.json()["code"]) == (409, "mcp_connection.needs_auth")


def test_tools_keeps_a_row_that_reconnected_during_the_call(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    connections: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep the row connected when the server refuses an old token after a reconnect stored a new one."""
    connection_id = _connect(api, oauth_server)
    original = mcp_oauth_client.access_token_and_url

    def reconnected(username: str, name: str) -> tuple[str, str]:
        """Read the token, then reconnect before the call reaches the server.

        Args:
            username: The caller.
            name: The connection name.

        Returns:
            The old token and its server URL.
        """
        answer = original(username, name)
        _reconnect_in_flight(connections, connection_id, oauth_server)
        return answer

    monkeypatch.setattr("core.api.routers.mcp_connections.access_token_and_url", reconnected)

    refused = api.get(f"/mcp/connections/{connection_id}/tools")

    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.needs_auth")
    [item] = api.get("/mcp/connections").json()["connections"]
    assert (item["status"], item["last_error"]) == ("connected", None)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/mcp/connections/{id}/reconnect", {}),
        ("post", "/mcp/connections/{id}/finish", {"handle": "any"}),
        ("patch", "/mcp/connections/{id}", {"enabled": False}),
        ("get", "/mcp/connections/{id}/tools", None),
        ("delete", "/mcp/connections/{id}", None),
    ],
)
def test_an_unknown_or_foreign_id_is_not_found(
    api: TestClient,
    bob: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    """Answer 404 for an id that does not exist and for alice's id when bob calls."""
    connection_id = _connect(api, oauth_server)
    for client, target in ((api, UNKNOWN_ID), (bob, connection_id)):
        answer = client.request(method.upper(), path.format(id=target), json=body)
        assert (answer.status_code, answer.json()["code"]) == (404, "mcp_connection.not_found")
    [item] = api.get("/mcp/connections").json()["connections"]
    assert (item["enabled"], item["status"]) == (True, "connected")
    assert bob.get("/mcp/connections").json() == {"connections": []}


@pytest.mark.parametrize("held", ["connected", "pending"])
@pytest.mark.parametrize("credentials", [None, {"token": "key-1"}])
def test_an_add_that_must_be_new_changes_no_known_connection(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    credentials: dict[str, str] | None,
    held: str,
) -> None:
    """Refuse the name before the server is asked, so a move from the Mac takes over no connection."""
    oauth_server.access.add("key-1")
    first = _add(api, oauth_server, tool_approvals={"add": "approve"})
    if held == "connected":
        _sign_in(api, first["authorize_url"])
    before = api.get("/mcp/connections").json()

    asked = (len(oauth_server.registrations), len(oauth_server.mcp_methods))
    body = {"name": "tracker", "url": f"{oauth_server.base}/mcp", "must_be_new": True, "credentials": credentials}
    refused = api.post("/mcp/connections", json=body)

    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.name_reserved")
    assert api.get("/mcp/connections").json() == before
    assert (len(oauth_server.registrations), len(oauth_server.mcp_methods)) == asked


@pytest.mark.parametrize("way", ["sign-in", "no-auth", "key"])
def test_an_add_that_must_be_new_loses_to_one_that_came_first(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    way: str,
) -> None:
    """Check the name again when the row is written: another device can add it while the server answers."""
    oauth_server.no_auth = way == "no-auth"
    oauth_server.access.add("key-1")
    probe = mcp_oauth_client._connection_refusal
    first: list[dict[str, Any]] = []

    def add_meanwhile(*args: Any, **kwargs: Any) -> Any:
        """Add the same name from another device, then ask the server.

        Args:
            *args: The arguments of the probe.
            **kwargs: The keyword arguments of the probe.

        Returns:
            The answer of the probe.
        """
        monkeypatch.setattr(mcp_oauth_client, "_connection_refusal", probe)
        first.append(_add(api, oauth_server, tool_approvals={"add": "approve"})["connection"])
        return probe(*args, **kwargs)

    monkeypatch.setattr(mcp_oauth_client, "_connection_refusal", add_meanwhile)
    body: dict[str, Any] = {"name": "tracker", "url": f"{oauth_server.base}/mcp", "must_be_new": True}
    if way == "key":
        body["credentials"] = {"token": "key-1"}
    refused = api.post("/mcp/connections", json=body)

    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.name_reserved")
    assert api.get("/mcp/connections").json()["connections"] == first


def test_a_sign_in_that_must_be_new_reads_the_name_under_the_lock(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Let another device that holds the user's lock add the name first; the sign-in then sees it and refuses."""
    lock = mcp_oauth_client.lock_user_connections
    first: list[dict[str, Any]] = []

    def add_first(session: Any, username: str) -> None:
        """Add the same name from another device, then take the lock.

        Args:
            session: The transaction.
            username: The owner.
        """
        monkeypatch.setattr(mcp_oauth_client, "lock_user_connections", lock)
        first.append(_add(api, oauth_server)["connection"])
        lock(session, username)

    monkeypatch.setattr(mcp_oauth_client, "lock_user_connections", add_first)
    body = {"name": "tracker", "url": f"{oauth_server.base}/mcp", "must_be_new": True}
    refused = api.post("/mcp/connections", json=body)

    assert (refused.status_code, refused.json()["code"]) == (409, "mcp_connection.name_reserved")
    assert api.get("/mcp/connections").json()["connections"] == first


@pytest.mark.parametrize("no_auth", [True, False])
def test_an_add_that_must_be_new_adds_a_free_name(
    api: TestClient,
    oauth_server: OAuthServerState,  # noqa: F811
    no_auth: bool,
) -> None:
    """Work as any other add when no connection has the name."""
    oauth_server.no_auth = no_auth
    added = _add(api, oauth_server, must_be_new=True)
    assert (added["authorize_url"] is None) == no_auth


def test_sign_out_revokes_the_tokens_and_keeps_the_connection(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """End the sign-in, keep the tool approvals, and let the same row sign in again."""
    connection_id = _connect(api, oauth_server)
    api.patch(f"/mcp/connections/{connection_id}", json={"tool_approvals": {"add": "approve"}})
    assert api.get("/mcp/connections").json()["connections"][0]["signed_in"] is True

    answer = api.post(f"/mcp/connections/{connection_id}/logout")

    assert answer.status_code == 200
    body = answer.json()
    assert (body["id"], body["status"], body["signed_in"]) == (connection_id, "needs_auth", False)
    assert body["tool_approvals"]["add"] == "approve"
    assert oauth_server.revoked
    assert api.get(f"/mcp/connections/{connection_id}/tools").status_code == 409
    again = api.post(f"/mcp/connections/{connection_id}/reconnect", json={"client": "mac"})
    assert again.json()["authorize_url"]
    assert api.post("/mcp/connections/unknown/logout").status_code == 404


def test_sign_out_leaves_an_access_key(api: TestClient, oauth_server: OAuthServerState) -> None:  # noqa: F811
    """Keep a connection that uses a key as it is: it has no sign-in to end."""
    oauth_server.access.add("key-1")
    connection_id = _add(api, oauth_server, credentials={"token": "key-1"})["connection"]["id"]

    body = api.post(f"/mcp/connections/{connection_id}/logout").json()

    assert (body["status"], body["uses_key"], body["signed_in"]) == ("connected", True, False)
