"""Tests for the public address of the CLI-control MCP server.

Two hosted processes with one fake Redis run on loopback ports, and the Mac's
connector opens a real WebSocket to the first. Agents call the second, so each
test also covers the hand-off between processes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fakeredis
import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from ...config import settings
from ...local import hosted_link
from ...storage.models import Base, DesktopLinkModel, DesktopTokenModel
from .. import cli_mcp_tunnel, mcp_relay
from ..auth import hash_api_token
from ..cli_mcp_tunnel import PUBLIC_BASE_KEY, TunnelConnector
from ..desktop_auth import ACCESS_TOKEN_PREFIX

SECRET = "Bearer agent-secret-token"
BODY = "private-body-text"


def _add_link(engine: Any, name: str, *, kind: str = "desktop", scopes: str = "sync connectors") -> str:
    """Store a live link with its tokens.

    Args:
        engine: The hosted database.
        name: The link's id and the end of its token.
        kind: ``desktop`` or ``phone``.
        scopes: The link's scopes.

    Returns:
        The access token.
    """
    later = datetime.now(UTC) + timedelta(hours=1)
    token = f"{ACCESS_TOKEN_PREFIX}{name}"
    with Session(engine) as session:
        session.add(
            DesktopLinkModel(
                id=name,
                username=f"{name}@example.test",
                device_name="Mac",
                scopes=scopes,
                absolute_expires_at=later,
                client_kind=kind,
            )
        )
        session.add(DesktopTokenModel(token_hash=hash_api_token(token), link_id=name, kind="access", expires_at=later))
        session.add(DesktopTokenModel(token_hash=f"refresh-{name}", link_id=name, kind="refresh", expires_at=later))
        session.commit()
    return token


@asynccontextmanager
async def _server(app: FastAPI) -> AsyncGenerator[str]:
    """Run an app on a free loopback port.

    Args:
        app: The app.

    Yields:
        Its origin.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started:  # noqa: ASYNC110 - uvicorn has no event for it
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


async def _until(check: Callable[[], Any], seconds: float = 5.0) -> None:
    """Wait for a condition.

    Args:
        check: The condition.
        seconds: The longest wait.
    """
    async with asyncio.timeout(seconds):
        while not check():  # noqa: ASYNC110 - the state is a plain attribute
            await asyncio.sleep(0.01)


def _mac_app(calls: list[dict[str, Any]]) -> FastAPI:
    """Build the Mac's app: fake MCP and OAuth routes, and routes that must stay private.

    Args:
        calls: Gets one row for each request.

    Returns:
        The app.
    """
    app = FastAPI()
    app.state.cancelled = 0

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def anything(path: str, request: Request) -> Any:
        """Record the request and answer as the ``mode`` query says."""
        body = await request.body()
        calls.append(
            {
                "path": "/" + path,
                "headers": dict(request.headers),
                "base": request.scope.get(PUBLIC_BASE_KEY),
                "client": request.client.host if request.client else None,
                "body": body.decode(),
            }
        )
        mode = request.query_params.get("mode")
        if mode == "html":
            return HTMLResponse("<script>1</script>")
        if mode == "evil-redirect":
            return RedirectResponse("https://evil.test/", 302)
        if mode == "consent":
            return RedirectResponse("http://127.0.0.1:3000/mcp/authorize?x=1", 302)
        if mode == "big":
            return JSONResponse("x" * 5000)
        if mode == "stream":

            async def events() -> AsyncIterator[str]:
                """Send one event at once and hold the stream open."""
                try:
                    yield "data: one\n\n"
                    await asyncio.Event().wait()
                finally:
                    app.state.cancelled += 1

            return StreamingResponse(events(), media_type="text/event-stream")
        answer = JSONResponse({"path": "/" + path}, status_code=401 if mode == "401" else 200)
        answer.headers["www-authenticate"] = "Bearer x"
        answer.set_cookie("session", "secret")
        return answer

    return app


@pytest.fixture
async def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    """Run two hosted processes and one Mac with the switch on.

    Yields:
        The parts of the test world.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'hosted.db'}")
    Base.metadata.create_all(engine)
    token = _add_link(engine, "mac-1")
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("test-secret"))
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    limiter = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(mcp_relay, "shared_redis_client", lambda: limiter)
    monkeypatch.setattr(mcp_relay, "_HEARTBEAT_SECONDS", 0.1)
    monkeypatch.setattr(cli_mcp_tunnel, "_SIGN_IN_CHECK_SECONDS", 0.05)
    linked = {"yes": True}
    monkeypatch.setattr(hosted_link, "link_status", lambda *_args: object() if linked["yes"] else None)
    monkeypatch.setattr(hosted_link, "access_token", lambda *_args: token)
    monkeypatch.setattr(hosted_link, "refresh_after", lambda *_args, **_kwargs: token)
    redis = fakeredis.FakeServer()
    store = SimpleNamespace(engine=engine)
    async with AsyncExitStack() as stack:
        origins = []
        for _ in range(2):
            app = FastAPI()
            app.state.job_store = store
            mcp_relay.mount_relay(
                app, job_store=store, redis=fakeredis.FakeAsyncRedis(server=redis, decode_responses=True)
            )
            origins.append(await stack.enter_async_context(_server(app)))
        monkeypatch.setattr(settings, "hosted_api_url", origins[0])
        calls: list[dict[str, Any]] = []
        mac = _mac_app(calls)
        cli_mcp_tunnel.set_tunnel_enabled(True)
        connector = TunnelConnector(mac, store)
        monkeypatch.setattr(cli_mcp_tunnel, "_connector", connector)
        connector.start()
        stack.push_async_callback(connector.stop)
        await _until(lambda: connector.state == "connected")
        mac_path = f"/mac/{mcp_relay.mac_id_of('mac-1')}"
        async with httpx.AsyncClient(base_url=origins[1]) as agent:
            yield SimpleNamespace(
                agent=agent,
                calls=calls,
                connector=connector,
                engine=engine,
                linked=linked,
                mac=mac,
                origins=origins,
                path=mac_path,
                token=token,
                limiter=limiter,
                redis=redis,
            )


async def test_request_reaches_the_mac_with_the_public_mark(world: SimpleNamespace) -> None:
    """The Mac gets the request with its public base, and without cookies or forwarded headers."""
    answer = await world.agent.post(
        f"{world.path}/cli-mcp",
        content=BODY,
        headers={
            "authorization": SECRET,
            "cookie": "a=b",
            "x-forwarded-for": "127.0.0.1",
            PUBLIC_BASE_KEY: "https://forged.test",
        },
    )
    assert answer.status_code == 200
    assert answer.json() == {"path": "/cli-mcp"}
    call = world.calls[0]
    assert call["base"] == f"{world.origins[0]}{world.path}" == cli_mcp_tunnel.public_base()
    assert call["client"] == "relay:127.0.0.1"
    assert call["body"] == BODY
    assert call["headers"]["authorization"] == SECRET
    assert call["headers"]["host"] == "127.0.0.1"
    assert not {"cookie", "x-forwarded-for", PUBLIC_BASE_KEY} & set(call["headers"])
    assert "set-cookie" not in answer.headers
    assert answer.headers["x-content-type-options"] == "nosniff"


async def test_a_local_request_has_no_public_mark(world: SimpleNamespace) -> None:
    """No header of a direct request to the Mac can set the mark."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=world.mac), base_url="http://127.0.0.1") as client:
        await client.get("/cli-mcp", headers={PUBLIC_BASE_KEY: "https://forged.test"})
    assert world.calls[0]["base"] is None


async def test_unauthorized_answer_keeps_its_challenge(world: SimpleNamespace) -> None:
    """The agent sees the Mac's own 401 and its challenge."""
    answer = await world.agent.get(f"{world.path}/cli-mcp?mode=401")
    assert answer.status_code == 401
    assert answer.headers["www-authenticate"] == "Bearer x"


@pytest.mark.parametrize(
    ("public", "local"),
    [
        ("/.well-known/oauth-protected-resource{mac}/cli-mcp", "/.well-known/oauth-protected-resource/cli-mcp"),
        ("/.well-known/oauth-authorization-server{mac}", "/.well-known/oauth-authorization-server"),
        ("{mac}/.well-known/oauth-authorization-server", "/.well-known/oauth-authorization-server"),
        ("{mac}/oauth/authorize", "/oauth/authorize"),
    ],
)
async def test_oauth_paths_pass(world: SimpleNamespace, public: str, local: str) -> None:
    """The OAuth paths reach their own route on the Mac."""
    assert (await world.agent.get(public.format(mac=world.path))).json() == {"path": local}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/oauth/consent"),
        ("POST", "/oauth/consent/describe"),
        ("GET", "/"),
        ("GET", "/remote-mcp"),
        ("POST", "/mcp"),
        ("PUT", "/local/cli-mcp/tunnel"),
        ("POST", "/auth/local-login"),
        ("GET", "/cli-mcp/"),
        ("GET", "/cli-mcp/../local/cli-mcp"),
        ("GET", "/cli-mcp%2F..%2Flocal"),
        ("GET", "/cli-mcp%0A"),
        ("GET", "//cli-mcp"),
        ("GET", "/.well-known/oauth-protected-resource"),
        ("GET", "/.well-known/oauth-protected-resource/remote-mcp"),
        ("PUT", "/cli-mcp"),
        ("GET", "/oauth/token"),
    ],
)
async def test_other_paths_never_reach_the_mac(world: SimpleNamespace, method: str, path: str) -> None:
    """The relay refuses each path and method that is not on the list."""
    answer = await world.agent.request(method, httpx.URL(f"{world.origins[1]}{world.path}{path}"))
    assert answer.status_code in {404, 405}
    assert world.calls == []


@pytest.mark.parametrize(
    ("method", "path"), [("POST", "/oauth/consent"), ("GET", "/local/cli-mcp"), ("PUT", "/cli-mcp")]
)
async def test_the_mac_checks_the_path_itself(world: SimpleNamespace, method: str, path: str) -> None:
    """The Mac refuses a wrong path also when the hosted relay sends it."""
    sent: list[dict[str, Any]] = []

    async def send(text: str) -> None:
        """Record a frame."""
        sent.append(json.loads(text))

    frame = {"id": "x", "method": method, "path": path, "query": "", "headers": [], "body": "", "caller": "a"}
    await world.connector._answer(SimpleNamespace(send=send), frame)
    assert sent == [{"t": "fail", "id": "x"}]
    assert world.calls == []


async def test_stream_arrives_while_open_and_stops_when_the_agent_leaves(world: SimpleNamespace) -> None:
    """An event arrives before the stream ends, and a closed agent ends the work on the Mac."""
    async with world.agent.stream("GET", f"{world.path}/cli-mcp?mode=stream") as answer:
        assert answer.headers["content-type"].startswith("text/event-stream")
        assert await anext(answer.aiter_text()) == "data: one\n\n"
    await _until(lambda: world.mac.state.cancelled == 1)


@pytest.mark.parametrize("mode", ["html", "evil-redirect"])
async def test_a_mac_cannot_serve_pages_or_open_redirects(world: SimpleNamespace, mode: str) -> None:
    """A reply that would misuse the API's domain is refused."""
    answer = await world.agent.get(f"{world.path}/oauth/authorize?mode={mode}")
    assert answer.status_code == 504
    assert answer.json() == {"error": "bad_reply"}


async def test_consent_redirect_goes_to_the_users_own_computer(world: SimpleNamespace) -> None:
    """The redirect to the local consent page passes."""
    answer = await world.agent.get(f"{world.path}/oauth/authorize?mode=consent")
    assert answer.status_code == 302
    assert answer.headers["location"] == "http://127.0.0.1:3000/mcp/authorize?x=1"


@pytest.mark.parametrize(
    "url",
    ["https://evil.test", "//evil.test", "http://localhost@evil.test", "http://evil.test\\@localhost", "javascript:1"],
)
def test_only_loopback_redirects(url: str) -> None:
    """Each trick to leave the computer is refused."""
    assert not mcp_relay._is_loopback(url)


async def test_size_limits(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A large body, query or reply is refused."""
    large = await world.agent.post(f"{world.path}/cli-mcp", content=b"x" * (mcp_relay.MAX_BODY_BYTES + 1))
    assert large.status_code == 413
    assert (await world.agent.get(f"{world.path}/cli-mcp?q={'x' * 5000}")).status_code == 414
    assert world.calls == []
    monkeypatch.setattr(mcp_relay, "MAX_REPLY_BYTES", 1000)
    # The start of the reply can arrive first; then the connection breaks and the reply is not complete.
    try:
        answer = await world.agent.get(f"{world.path}/cli-mcp?mode=big")
        assert answer.status_code == 504
    except httpx.RemoteProtocolError:
        pass


async def test_no_reply_in_time(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The total time limit also ends an open stream."""
    monkeypatch.setattr(mcp_relay, "TOTAL_SECONDS", 0.3)
    with pytest.raises(httpx.RemoteProtocolError):
        await world.agent.get(f"{world.path}/cli-mcp?mode=stream")
    await _until(lambda: world.mac.state.cancelled == 1)


async def test_open_request_limits(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """One caller cannot use all the open requests, and a finished request frees its place."""
    monkeypatch.setattr(mcp_relay, "_MAX_OPEN_PER_CALLER", 1)
    async with world.agent.stream("GET", f"{world.path}/cli-mcp?mode=stream") as answer:
        assert answer.status_code == 200
        refused = await world.agent.get(f"{world.path}/cli-mcp")
        assert (refused.status_code, refused.json()) == (429, {"error": "too_many_open_requests"})
    await _until(lambda: world.mac.state.cancelled == 1)
    assert (await world.agent.get(f"{world.path}/cli-mcp")).status_code == 200


@pytest.mark.parametrize("limit", ["_CALLER_REQUESTS_PER_MINUTE", "_MAC_REQUESTS_PER_MINUTE"])
async def test_rate_limits(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    """The caller and the Mac each have a rate limit."""
    monkeypatch.setattr(mcp_relay, limit, 1)
    assert (await world.agent.get(f"{world.path}/cli-mcp")).status_code == 200
    refused = await world.agent.get(f"{world.path}/cli-mcp")
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0
    assert len(world.calls) == 1


async def test_switch_off_closes_the_address(world: SimpleNamespace) -> None:
    """Off ends open streams and the address, and on brings the same address back."""
    async with world.agent.stream("GET", f"{world.path}/cli-mcp?mode=stream") as answer:
        assert answer.status_code == 200
        cli_mcp_tunnel.set_tunnel_enabled(False)
        assert cli_mcp_tunnel.public_base() is None
        await _until(lambda: world.connector.state == "off" and world.mac.state.cancelled == 1)
    world.calls.clear()
    assert (await world.agent.get(f"{world.path}/cli-mcp")).status_code == 503
    assert world.calls == []
    cli_mcp_tunnel.set_tunnel_enabled(True)
    await _until(lambda: world.connector.state == "connected")
    assert (await world.agent.get(f"{world.path}/cli-mcp")).status_code == 200


async def test_sign_out_on_the_mac_closes_the_address(world: SimpleNamespace) -> None:
    """The Mac closes the connection when its account goes."""
    world.linked["yes"] = False
    await _until(lambda: world.connector.state == "off")
    assert (await world.agent.get(f"{world.path}/cli-mcp")).status_code == 503
    assert world.calls == []


async def test_revoke_on_hosted_closes_the_address(world: SimpleNamespace) -> None:
    """A link that the user removes on the website stops the next request."""
    with Session(world.engine) as session:
        link = session.get(DesktopLinkModel, "mac-1")
        assert link is not None
        link.revoked_at = datetime.now(UTC)
        session.commit()
    assert (await world.agent.get(f"{world.path}/cli-mcp")).status_code == 503
    assert world.calls == []
    await _until(lambda: world.connector.state == "error")


async def test_another_link_gets_another_address(world: SimpleNamespace) -> None:
    """A second Mac cannot choose or take the address of the first."""
    token = _add_link(world.engine, "mac-2")
    url = world.origins[1].replace("http", "ws") + f"/mac/connect?id={mcp_relay.mac_id_of('mac-1')}"
    async with connect(url, additional_headers={"Authorization": f"Bearer {token}"}) as other:
        assert json.loads(await other.recv())["id"] == mcp_relay.mac_id_of("mac-2")
        assert (await world.agent.get(f"{world.path}/cli-mcp")).status_code == 200
        assert len(world.calls) == 1


async def test_a_mac_cannot_answer_a_request_of_another(world: SimpleNamespace) -> None:
    """A frame with an id that this connection did not get is dropped."""
    token = _add_link(world.engine, "mac-2")
    url = world.origins[1].replace("http", "ws") + "/mac/connect"
    async with (
        connect(url, additional_headers={"Authorization": f"Bearer {token}"}) as other,
        world.agent.stream("GET", f"{world.path}/cli-mcp?mode=stream") as answer,
    ):
        assert answer.status_code == 200
        await other.recv()
        relay_frame = {"t": "body", "id": "0" * 32, "n": 1, "data": "eA=="}
        await other.send(json.dumps(relay_frame))
        await other.send(json.dumps({"t": "wrong"}))
        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(other.recv(), 3)


async def test_the_newest_connection_of_a_link_wins(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second connection with the same link closes the first."""
    url = world.origins[1].replace("http", "ws") + "/mac/connect"
    monkeypatch.setattr(cli_mcp_tunnel.random, "uniform", lambda *_args: 30.0)
    async with connect(url, additional_headers={"Authorization": f"Bearer {world.token}"}) as newer:
        assert json.loads(await newer.recv())["id"] == mcp_relay.mac_id_of("mac-1")
        await _until(lambda: world.connector.state == "error")


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Bearer {ACCESS_TOKEN_PREFIX}unknown"},
        {"Authorization": f"Bearer {ACCESS_TOKEN_PREFIX}phone"},
        {"Authorization": f"Bearer {ACCESS_TOKEN_PREFIX}narrow"},
        {"Authorization": f"Bearer {ACCESS_TOKEN_PREFIX}mac-1", "Origin": "https://evil.test"},
    ],
)
async def test_only_a_signed_in_mac_can_register(world: SimpleNamespace, headers: dict[str, str]) -> None:
    """No token, a wrong token, a phone, a missing scope and a browser are refused."""
    _add_link(world.engine, "phone", kind="phone", scopes="connectors remote")
    _add_link(world.engine, "narrow", scopes="identity")
    with pytest.raises(InvalidStatus):
        async with connect(world.origins[0].replace("http", "ws") + "/mac/connect", additional_headers=headers):
            pass
    assert world.connector.state == "connected"


async def test_nothing_is_stored_or_logged(world: SimpleNamespace, caplog: pytest.LogCaptureFixture) -> None:
    """No body, token or header stays in Redis or goes to a log, also at the debug level."""
    caplog.set_level(logging.DEBUG)
    names = {"core.api.mcp_relay", "core.api.cli_mcp_tunnel", "core.api.cli_mcp_tunnel.socket"}
    await world.agent.post(f"{world.path}/cli-mcp?mode=html", content=BODY, headers={"authorization": SECRET})
    await world.agent.post(f"{world.path}/cli-mcp", content=BODY, headers={"authorization": SECRET})
    text = "\n".join(record.getMessage() for record in caplog.records if record.name in names)
    assert BODY not in text
    assert "agent-secret-token" not in text
    assert world.token not in text
    limits = [str(key) for key in world.limiter.keys("*")]
    assert limits
    assert "agent-secret-token" not in "".join(limits)
    # Only the record of the connection is in Redis.
    stored = fakeredis.FakeRedis(server=world.redis, decode_responses=True)
    key = f"skynet:mcp-relay:{mcp_relay.mac_id_of('mac-1')}"
    assert stored.keys("*") == [key]
    assert set(json.loads(str(stored.get(key)))) == {"process", "connection", "link"}


async def test_reconnect_waits_grow(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Each failure in a row makes the wait longer, up to a minute."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(hosted_link, "link_status", lambda *_args: object())
    cli_mcp_tunnel.set_tunnel_enabled(True)
    connector = TunnelConnector(FastAPI(), SimpleNamespace(engine=None))
    longest: list[float] = []

    async def fail() -> None:
        """Fail to connect."""
        raise OSError("no network")

    async def no_wait(_seconds: float | None) -> None:
        """Return control without a wait."""
        await asyncio.sleep(0)

    def uniform(_low: float, high: float) -> float:
        """Record the longest wait."""
        longest.append(high)
        return high

    monkeypatch.setattr(connector, "_session", fail)
    monkeypatch.setattr(connector, "_wait_for_change", no_wait)
    monkeypatch.setattr(cli_mcp_tunnel.random, "uniform", uniform)
    connector.start()
    await _until(lambda: len(longest) >= 8)
    await connector.stop()
    assert longest[:8] == [2, 4, 8, 16, 32, 60, 60, 60]


async def test_status(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The status follows the connection, the account and the hosted relay."""

    async def status() -> dict[str, Any]:
        """Read the status as a sync route does, off the event loop."""
        return await asyncio.to_thread(cli_mcp_tunnel.tunnel_status)

    assert await status() == {"available": True, "enabled": True, "state": "connected", "message": None}
    cli_mcp_tunnel.set_tunnel_enabled(False)
    await _until(lambda: world.connector.state == "off")
    # The real probe asks the test's own hosted process.
    monkeypatch.setattr(
        hosted_link, "_client", lambda timeout: httpx.Client(base_url=world.origins[0], timeout=timeout)
    )
    assert await status() == {"available": True, "enabled": False, "state": "off", "message": None}
    world.linked["yes"] = False
    assert (await status())["available"] is False


def test_off_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The hosted relay needs its setting, Redis and the secret, and never runs on a Mac. The Mac's switch starts off."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "redis_url", "redis://test")
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("x"))
    monkeypatch.delenv(mcp_relay.ENABLED_ENV, raising=False)
    assert not mcp_relay.relay_enabled()
    monkeypatch.setenv(mcp_relay.ENABLED_ENV, "1")
    assert mcp_relay.relay_enabled()
    monkeypatch.setattr(settings, "redis_url", "")
    assert not mcp_relay.relay_enabled()
    monkeypatch.setattr(settings, "redis_url", "redis://test")
    monkeypatch.setattr(settings, "local_mode", True)
    assert not mcp_relay.relay_enabled()
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(cli_mcp_tunnel, "_connector", None)
    assert cli_mcp_tunnel.tunnel_status() == {"available": False, "enabled": False, "state": "off", "message": None}
