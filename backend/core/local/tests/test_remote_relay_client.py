"""Tests for the HTTP client of the relay, with a fake server (SKY-1706)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from ...config import settings
from ...remote_control.pairing import (
    PairedPhone,
    canonical,
    computer_id_for,
    public_key_bytes,
    read_base64,
    to_base64,
    verify_signature,
)
from ..remote import relay_client
from ..remote.relay import PairingText, PhonePresence, PhoneText, RelayError, RemovedPhones, SessionWanted
from ..remote.relay_client import MAX_EVENT_BYTES, HostedRelay, read_events, read_frame

PHONE = "a" * 32
_KEY = ec.generate_private_key(ec.SECP256R1())


async def chunks(parts: Iterable[bytes]) -> AsyncIterator[bytes]:
    """Give the bytes of a stream.

    Args:
        parts: The parts.

    Yields:
        Each part.
    """
    for part in parts:
        yield part


class Server:
    """A fake server that keeps each request."""

    def __init__(self) -> None:
        """Start with no request."""
        self.requests: list[tuple[str, str, Any, httpx.Headers]] = []
        self.stream = b""
        self.answer: Callable[[httpx.Request], httpx.Response] | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer a request.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body, request.headers))
        if self.answer is not None:
            return self.answer(request)
        if request.url.path.endswith("/challenge"):
            return httpx.Response(200, json={"challenge": to_base64(b"n" * 32)})
        if request.url.path.endswith("/events"):
            return httpx.Response(200, content=self.stream)
        return httpx.Response(204)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    """Give the client a fake server, key and token.

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        The server.
    """
    monkeypatch.setattr(settings, "hosted_api_url", "https://api.example.test")
    monkeypatch.setattr(relay_client.computer_key, "signing_key", lambda *_: _KEY)
    fake_link = SimpleNamespace(access_token=lambda *_: "old", refresh_after=lambda *_a, stale_access_token: "new")
    monkeypatch.setattr(relay_client, "hosted_link", fake_link)
    return Server()


def client(server: Server) -> HostedRelay:
    """Build the client.

    Args:
        server: The fake server.

    Returns:
        The client.
    """
    no_database: Any = None
    return HostedRelay(no_database, "user", make_transport=lambda: httpx.MockTransport(server.handle))


async def test_the_computer_proves_its_key_and_reads_the_stream(server: Server) -> None:
    """It signs the challenge with its own label, reads each frame, and continues after the last id."""
    server.stream = (
        b': hello\n\nevent: removed\ndata: {"phone_ids": []}\n\nid: 7\nevent: session\ndata: {"phone_id": "'
        + PHONE.encode()
        + b'"}\n\nevent: later\ndata: {}\n\n'
    )
    relay = client(server)
    for _ in range(2):
        assert [frame async for frame in relay.frames()] == [RemovedPhones(()), SessionWanted(PHONE)]
    register = next(body for _method, path, body, _ in server.requests if path == "/remote-control/computers")
    key = public_key_bytes(_KEY)
    signed = canonical("skynet-remote/register", b"n" * 32, computer_id_for(key), key)
    verify_signature(key, read_base64(register["signature"]), signed)
    resumed = [headers.get("last-event-id") for _m, path, _b, headers in server.requests if path.endswith("/events")]
    assert resumed == [None, "7"]


async def test_what_goes_out(server: Server) -> None:
    """Each call goes to the path of this computer with the desktop token."""
    relay = client(server)
    await relay.post("b-1", "phone", PHONE, ["one", "two"])
    await relay.add_phone(PairedPhone(PHONE, "Phone", "account", b"d", b"c"))
    await relay.close_pairing("../x")
    method, path, body, headers = server.requests[0]
    assert (method, path) == ("POST", f"/remote-control/computers/{computer_id_for(public_key_bytes(_KEY))}/messages")
    assert body == {"batch_id": "b-1", "phone_id": PHONE, "messages": ["one", "two"]}
    assert headers["authorization"] == "Bearer old"
    assert "account" not in server.requests[1][2]
    assert server.requests[2][1].endswith("/pairings/../x")


async def test_a_refused_token_is_renewed_one_time(server: Server) -> None:
    """After ``desktop.token_expired`` the call goes out with a new token, and a second refusal is an error."""
    server.answer = lambda request: httpx.Response(
        204 if request.headers["authorization"] == "Bearer new" else 401, json={"code": "desktop.token_expired"}
    )
    await client(server).keep_phones([PHONE])
    assert len(server.requests) == 2
    server.answer = lambda _request: httpx.Response(401, json={"code": "desktop.token_expired"})
    with pytest.raises(RelayError) as refused:
        await client(server).keep_phones([PHONE])
    assert (refused.value.code, refused.value.final) == ("desktop.token_expired", False)


@pytest.mark.parametrize(
    ("status", "body", "code", "final"),
    [
        (503, {"code": "remote.unavailable"}, "remote.unavailable", False),
        (429, {"code": "remote.limit"}, "remote.limit", False),
        (404, {"code": "remote.not_found"}, "remote.not_found", True),
        (409, {"code": "remote.offline"}, "remote.offline", True),
        (400, {"code": "a text with a marker"}, "http_400", True),
        (500, [], "http_500", False),
    ],
)
async def test_refusals(server: Server, status: int, body: Any, code: str, final: bool) -> None:
    """A refusal has the code of the server, and only the form of a code can go to a log.

    Args:
        server: The fake server.
        status: The status.
        body: The answer.
        code: The expected code.
        final: Whether the same call can never work.
    """
    server.answer = lambda _request: httpx.Response(status, json=body)
    with pytest.raises(RelayError) as refused:
        await client(server).post("b", "phone", PHONE, ["x"])
    assert (refused.value.code, refused.value.final) == (code, final)


async def test_events_in_any_pieces() -> None:
    """The reader joins pieces, and ends the stream for an event that is too large or is not text."""
    data = 'id: 1\nevent: a\ndata: {"x":"שלום"}\ndata: second\r\n\r\n: ping\n\ndata: plain\n\n'.encode()
    expected = [("a", '{"x":"שלום"}\nsecond', "1"), ("message", "plain", None)]
    for size in (1, 7, 1000):
        pieces = [data[start : start + size] for start in range(0, len(data), size)]
        assert [item async for item in read_events(chunks(pieces))] == expected
    many = [b"data: " + b"x" * 60_000 + b"\n"] * 20
    for bad in ([b"x" * (MAX_EVENT_BYTES + 1)], many, [b"data: \xff\n\n"]):
        with pytest.raises(RelayError):
            _ = [item async for item in read_events(chunks(bad))]


def test_frames() -> None:
    """Each frame has its own type. A wrong frame is skipped, and a wrong list of removed phones ends the stream."""
    assert read_frame("message", json.dumps({"phone_id": PHONE, "text": "t"})) == PhoneText(PHONE, "t")
    assert read_frame("pairing", json.dumps({"pairing_id": "p", "text": "t"})) == PairingText("p", "t")
    assert read_frame("presence", json.dumps({"phone_id": PHONE, "connected": 1})) == PhonePresence(PHONE, False)
    wrong = ("", "[]", "null", "{}", '{"phone_id": "../x", "text": "t"}', '{"phone_id": 1, "text": 2}', "[" * 10_000)
    for name in ("message", "pairing", "presence", "session", "other"):
        assert [read_frame(name, data) for data in wrong] == [None] * len(wrong)
    for data in (*wrong, json.dumps({"phone_ids": ["x"]}), json.dumps({"phone_ids": [PHONE] * 1_001})):
        with pytest.raises(RelayError):
            read_frame("removed", data)
