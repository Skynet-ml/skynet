"""Tests for the HTTP client of the relay, with a fake server (SKY-1706)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from ...config import settings
from ...remote_control.pairing import (
    PairedPhone,
    canonical,
    computer_id_for,
    phone_id_for,
    public_key_bytes,
    read_base64,
    to_base64,
    verify_signature,
)
from ...remote_control.protocol import MAX_WIRE_BYTES
from ..remote import relay_client
from ..remote.relay import PairingText, PairingWanted, PhoneText, RelayError, RemovedPhones, SessionWanted
from ..remote.relay_client import MAX_EVENT_BYTES, HostedRelay, read_events, read_frame

PHONE, OTHER = "a" * 32, "b" * 32
_KEY = ec.generate_private_key(ec.SECP256R1())
ID = computer_id_for(public_key_bytes(_KEY))


async def chunks(parts: Iterable[bytes]) -> AsyncIterator[bytes]:
    """Give the bytes of a stream.

    Args:
        parts: The parts.

    Yields:
        Each part.
    """
    for part in parts:
        yield part


# The fields of each body in ``core/api/routers/remote_control.py`` of SKY-1736 and SKY-1700.
FIELDS = {
    "challenge": None,
    "register": {"challenge", "public_key", "signature", "name", "platform"},
    "add": {"phone_link_id", "name", "device_public_key", "command_public_key"},
    "off": None,
    "removed": None,
    "events": {"messages"},
    "message": {"phone_link_id", "message"},
}


class Server:
    """A fake server with the rules of the registry of SKY-1736 and of the relay of SKY-1700. It keeps each request."""

    def __init__(self) -> None:
        """Start with no computer."""
        self.requests: list[tuple[str, str, Any, httpx.Headers]] = []
        self.streams: list[bytes] = []
        self.phones: list[dict[str, Any]] = []
        self.challenge: str | None = None
        self.is_on = False
        self.link_id = "link-1"
        self.computer_link: str | None = None
        # What the server says to each message of a batch, when it is not the normal answer.
        self.results: list[str] = []
        # Stays open after its content, as the real stream does.
        self.is_open = False
        self.answer: Callable[[httpx.Request], httpx.Response | None] = lambda _request: None

    def paths(self, method: str) -> list[str]:
        """Return the paths of the requests with a verb.

        Args:
            method: The verb.

        Returns:
            The paths, in order.
        """
        return [path for verb, path, _body, _headers in self.requests if verb == method]

    async def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer a request.

        Args:
            request: The request.

        Returns:
            The answer.
        """
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body, request.headers))
        return self.answer(request) or self.route(request, body)

    def route(self, request: httpx.Request, body: Any) -> httpx.Response:
        """Do what the server does for a path.

        Args:
            request: The request.
            body: Its JSON.

        Returns:
            The answer.
        """
        call = request.method, request.url.path
        if call == ("GET", "/desktop/v1/whoami"):
            return httpx.Response(200, json={"link_id": self.link_id, "email": "person@example.test"})
        if call == ("POST", "/remote-control/challenge"):
            assert body is FIELDS["challenge"]
            self.challenge = to_base64(uuid4().bytes * 2)
            return httpx.Response(200, json={"challenge": self.challenge, "expires_in": 120})
        if call == ("POST", "/remote-control/computers"):
            return self.register(body)
        place = f"/remote-control/computers/{ID}"
        assert request.url.path.startswith(place)
        if self.computer_link != self.link_id:
            return refusal(404, "remote.computer_not_found")
        rest = request.url.path.removeprefix(place)
        if (request.method, rest) == ("POST", "/off"):
            assert body is FIELDS["off"]
            self.is_on = False
            return httpx.Response(204)
        if (request.method, rest) == ("GET", "/phones"):
            return httpx.Response(200, json=self.phones)
        if (request.method, rest) == ("POST", "/phones"):
            return self.add(body)
        if request.method == "POST" and rest.startswith("/phones/"):
            assert body is FIELDS["removed"]
            pairing_id = rest.removeprefix("/phones/").removesuffix("/removed")
            left = [row for row in self.phones if row["id"] != pairing_id]
            is_known, self.phones = len(left) < len(self.phones), left
            return httpx.Response(204) if is_known else refusal(404, "remote.phone_not_found")
        if (request.method, rest) == ("POST", "/events"):
            assert set(body) == FIELDS["events"]
            assert all(set(message) == FIELDS["message"] for message in body["messages"])
            known = {row["phone_link_id"] for row in self.phones} | {"pairing-link"}
            results = [
                "sent" if message["phone_link_id"] in known else "remote.not_paired" for message in body["messages"]
            ]
            return httpx.Response(200, json={"results": self.results or results})
        assert (request.method, rest) == ("GET", "/commands")
        return httpx.Response(200, content=self.stream(self.streams.pop(0)))

    async def stream(self, content: bytes) -> AsyncIterator[bytes]:
        """Give the content of a stream.

        Args:
            content: The bytes.

        Yields:
            The bytes. An open stream then waits.
        """
        yield content
        if self.is_open:
            await asyncio.Event().wait()

    def register(self, body: Any) -> httpx.Response:
        """Check the proof of the key as the registry does.

        Args:
            body: The body.

        Returns:
            The answer.
        """
        assert set(body) == FIELDS["register"]
        if body["challenge"] != self.challenge:
            return refusal(400, "remote.challenge_invalid")
        self.challenge = None
        key = read_base64(body["public_key"])
        signed = canonical(
            "skynet-remote/server/register", read_base64(body["challenge"]), computer_id_for(key), self.link_id
        )
        verify_signature(key, read_base64(body["signature"]), signed)
        assert body["platform"] in ("mac", "windows")
        assert 0 < len(body["name"]) <= 128
        assert body["name"].isprintable()
        self.is_on, self.computer_link = True, self.link_id
        return httpx.Response(200, json={"id": computer_id_for(key), "name": body["name"], "enabled": True})

    def add(self, body: Any) -> httpx.Response:
        """Store a phone as the registry does.

        Args:
            body: The body.

        Returns:
            The answer.
        """
        assert set(body) == FIELDS["add"]
        assert len(body["phone_link_id"]) <= 40
        keys = read_base64(body["device_public_key"]), read_base64(body["command_public_key"])
        self.phones.append(row(f"rp_{len(self.phones) + 1}", phone_id_for(*keys), phone_link_id=body["phone_link_id"]))
        return httpx.Response(200, json=self.phones[-1])


def refusal(status: int, code: str) -> httpx.Response:
    """Build a refusal of the server.

    Args:
        status: The status.
        code: The code.

    Returns:
        The answer.
    """
    return httpx.Response(status, json={"code": code, "detail": "text"})


def row(pairing_id: str, phone_id: str, *, removed: bool = False, phone_link_id: str = "l") -> dict[str, Any]:
    """Build a phone as the list of the registry has it.

    Args:
        pairing_id: The id of the pairing at the server.
        phone_id: The id of the pairing contract.
        removed: Whether the computer must delete it.
        phone_link_id: The sign-in of the phone.

    Returns:
        The row.
    """
    keys = {"device_public_key": "d", "command_public_key": "c"}
    ids = {"id": pairing_id, "phone_id": phone_id, "phone_link_id": phone_link_id}
    return {**ids, **keys, "name": "Phone", "created_at": "2026-12-27T00:00:00Z", "removed": removed}


def names(phone_id: str | None, link: str = "link") -> dict[str, Any]:
    """Name a phone as the relay does in each event.

    Args:
        phone_id: The id of the pairing contract, or ``None`` for a phone that is not paired.
        link: Its sign-in.

    Returns:
        The fields.
    """
    return {"phone_link_id": link, "pairing_id": phone_id and "rp_1", "phone_id": phone_id}


def event(name: str, data: Any, event_id: str | None = None) -> bytes:
    """Write one event of the stream.

    Args:
        name: Its name.
        data: Its JSON value.
        event_id: Its id.

    Returns:
        The bytes.
    """
    head = f"id: {event_id}\n" if event_id else ""
    return f"{head}event: {name}\ndata: {json.dumps(data)}\n\n".encode()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    """Give the client a fake server, key, token, name and platform.

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        The server.
    """
    monkeypatch.setattr(settings, "hosted_api_url", "https://api.example.test")
    monkeypatch.setattr(relay_client.computer_key, "signing_key", lambda *_: _KEY)
    fake_link = SimpleNamespace(access_token=lambda *_: "old", refresh_after=lambda *_a, stale_access_token: "new")
    monkeypatch.setattr(relay_client, "hosted_link", fake_link)
    monkeypatch.setattr(relay_client, "_mac_name", lambda: "\u202e My\nMac " + "x" * 200)
    monkeypatch.setattr(relay_client.platform, "system", lambda: "Darwin")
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


async def test_the_computer_proves_its_key_one_time_and_reads_the_stream(server: Server) -> None:
    """It signs the challenge with its link, reads each event, and continues after the last id with no new proof."""
    server.phones = [row("rp_1", PHONE, removed=True), row("rp_2", OTHER)]
    connected = event("phone_connected", names(OTHER), "7")
    server.streams = [b": hello\n\n" + event("ready", {}) + connected + event("later", {}), event("removed_phones", {})]
    relay = client(server)
    assert [frame async for frame in relay.frames()] == [RemovedPhones((PHONE,)), SessionWanted(OTHER)]
    assert [frame async for frame in relay.frames()] == [RemovedPhones((PHONE,))]
    assert server.paths("POST").count("/remote-control/challenge") == 1
    resumed = [headers.get("last-event-id") for _m, path, _b, headers in server.requests if path.endswith("/commands")]
    assert resumed == [None, "7"]


async def test_another_link_needs_a_new_proof(server: Server) -> None:
    """After a new sign-in the server does not know the computer on this link, and the next connection proves the key."""
    server.streams = [event("ready", {}), event("ready", {})]
    relay = client(server)
    assert [frame async for frame in relay.frames()] == [RemovedPhones(())]
    server.link_id = "link-2"
    with pytest.raises(RelayError) as refused:
        _ = [frame async for frame in relay.frames()]
    assert refused.value.code == "remote.computer_not_found"
    assert [frame async for frame in relay.frames()] == [RemovedPhones(())]
    assert server.computer_link == "link-2"


async def test_a_lost_place_starts_again_at_the_newest_command(server: Server) -> None:
    """Only ``410`` drops the id. After another error the same place still counts."""
    ready = event("ready", {})
    server.streams = [ready + event("other", {}, "7"), ready]
    relay = client(server)
    _ = [frame async for frame in relay.frames()]
    seen: list[str | None] = []
    for answer in (refusal(503, "remote.unavailable"), refusal(410, "remote.cursor_expired")):

        def refuse(request: httpx.Request, found: httpx.Response = answer) -> httpx.Response | None:
            """Refuse the stream."""
            if not request.url.path.endswith("/commands"):
                return None
            seen.append(request.headers.get("last-event-id"))
            return found

        server.answer = refuse
        with pytest.raises(RelayError) as refused:
            _ = [frame async for frame in relay.frames()]
        assert refused.value.code in ("remote.unavailable", "remote.cursor_expired")
    server.answer = lambda _request: None
    assert [frame async for frame in relay.frames()] == [RemovedPhones(())]
    assert seen == ["7", "7"]
    last = [headers for _m, path, _b, headers in server.requests if path.endswith("/commands")][-1]
    assert "last-event-id" not in last


async def test_a_command_that_the_bridge_did_not_get_comes_again(server: Server) -> None:
    """The bridge can fail at the list of removed phones while the next command waits. That command is not lost."""
    message = event("message", {**names(PHONE), "message": "sealed"}, "7")
    server.streams = [event("ready", {}, "6") + message, event("ready", {}) + message]
    relay = client(server)
    frames = cast(AsyncGenerator[Any], relay.frames())
    assert await anext(frames) == RemovedPhones(())
    await asyncio.sleep(0.05)
    await frames.aclose()
    assert [type(frame) for frame in [frame async for frame in relay.frames()]] == [RemovedPhones, PhoneText]
    resumed = [headers.get("last-event-id") for _m, path, _b, headers in server.requests if path.endswith("/commands")]
    assert resumed == [None, "6"]


async def test_the_server_takes_no_other_system(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Linux no request goes out."""
    monkeypatch.setattr(relay_client.platform, "system", lambda: "Linux")
    with pytest.raises(RelayError) as refused:
        _ = [frame async for frame in client(server).frames()]
    assert (refused.value.code, refused.value.final) == ("unsupported_platform", True)
    assert server.requests == []


async def test_the_computer_stays_online(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty batch goes out again and again while the stream is silent, and the list comes again after a time."""
    monkeypatch.setattr(relay_client, "BEAT_SECONDS", 0.01)
    monkeypatch.setattr(relay_client, "LIST_SECONDS", 0.05)
    server.streams, server.is_open = [event("ready", {})], True
    frames: Any = client(server).frames()
    assert await anext(frames) == RemovedPhones(())
    server.phones = [row("rp_1", PHONE, removed=True)]
    assert await asyncio.wait_for(anext(frames), 5) == RemovedPhones((PHONE,))
    beats = [body for _m, path, body, _h in server.requests if path.endswith("/events")]
    assert len(beats) >= 3
    assert all(body == {"messages": []} for body in beats)
    await frames.aclose()
    count = len(server.requests)
    await asyncio.sleep(0.05)
    assert len(server.requests) == count


def test_the_beat_is_fast_enough() -> None:
    """One lost batch does not make the computer offline after 45 seconds."""
    assert 2 * relay_client.BEAT_SECONDS + 10 < 45


async def test_the_server_ends_the_stream(server: Server) -> None:
    """``closed`` ends the connection with its code, and a wrong list of phones does too."""
    server.streams = [event("ready", {}) + event("closed", {"code": "remote.removed"}) + event("ready", {})]
    with pytest.raises(RelayError) as closed:
        _ = [frame async for frame in client(server).frames()]
    assert closed.value.code == "remote.removed"
    good = row("rp_1", PHONE)
    for phones in (
        {},
        [{}],
        [{**good, "phone_id": "../x"}],
        [{**good, "id": ""}],
        [{**good, "removed": 1}],
        [good] * 1001,
    ):
        server.streams = [event("ready", {})]
        server.answer = lambda request, found=phones: (
            httpx.Response(200, json=found) if request.url.path.endswith("/phones") else None
        )
        with pytest.raises(RelayError) as wrong:
            _ = [frame async for frame in client(server).frames()]
        assert wrong.value.code == "bad_answer"


async def test_what_goes_out(server: Server) -> None:
    """Each call goes to the path of this computer with the desktop token and exactly the fields of the server."""
    server.streams = [event("ready", {})]
    server.phones = [row("rp_0", OTHER, phone_link_id="link-0")]
    relay = client(server)
    _ = [frame async for frame in relay.frames()]
    start = len(server.requests)
    await relay.post("phone", OTHER, ["one", "two"])
    await relay.post("pairing", "pairing-link", ["three"])
    device, command = (public_key_bytes(ec.generate_private_key(ec.SECP256R1())) for _ in range(2))
    phone = PairedPhone(phone_id_for(device, command), "Phone", "account", device, command)
    await relay.add_phone(phone, "phone-link")
    assert server.phones[1]["phone_link_id"] == "phone-link"
    await relay.post("phone", phone.phone_id, ["four"])
    assert server.requests[-1][2] == {"messages": [{"phone_link_id": "phone-link", "message": "four"}]}
    # The id of the server names the pairing in the path, and a phone that stays gets no call.
    await relay.keep_phones([phone.phone_id, OTHER])
    await relay.confirm_removed(["c" * 32])
    assert len(server.requests) == start + 4
    await relay.keep_phones([OTHER])
    assert server.requests[-1][1] == f"/remote-control/computers/{ID}/phones/rp_2/removed"
    await relay.keep_phones([])
    assert server.phones == []
    await relay.turn_off()
    assert (server.is_on, relay._is_proved) == (False, False)
    _method, _path, body, headers = server.requests[start]
    # The relay knows a phone by its sign-in.
    assert body == {"messages": [{"phone_link_id": "link-0", "message": text} for text in ("one", "two")]}
    assert headers["authorization"] == "Bearer old"


async def test_a_list_from_before_a_pairing_keeps_the_new_phone(server: Server) -> None:
    """The server can make its list before it stores the phone, and answer after. A phone that is gone still goes."""
    server.phones = [row("rp_1", OTHER, phone_link_id="link-1")]
    server.streams = [event("ready", {})]
    relay = client(server)
    _ = [frame async for frame in relay.frames()]
    is_asked, go = asyncio.Event(), asyncio.Event()
    call = relay._call

    async def slow(method: str, path: str, body: Any = None) -> Any:
        """Hold the list of phones back after the server made it."""
        answer = await call(method, path, body)
        if method == "GET" and path.endswith("/phones"):
            is_asked.set()
            await go.wait()
        return answer

    relay.__dict__["_call"] = slow
    server.phones = []
    listing = asyncio.create_task(relay._removed())
    await is_asked.wait()
    device, command = (public_key_bytes(ec.generate_private_key(ec.SECP256R1())) for _ in range(2))
    phone = PairedPhone(phone_id_for(device, command), "Phone", "account", device, command)
    await relay.add_phone(phone, "phone-link")
    go.set()
    assert await listing == RemovedPhones(())
    await relay.post("phone", phone.phone_id, ["one"])
    assert list(relay._server_ids) == [phone.phone_id]
    # The next list knows the phone, so now the list decides again.
    server.phones = []
    await relay._removed()
    assert relay._server_ids == {}


async def test_a_removal_that_the_server_does_not_know_is_done(server: Server) -> None:
    """A second confirmation is no error, but another refusal is."""
    server.phones = [row("rp_1", PHONE), row("rp_2", OTHER)]
    server.streams = [event("ready", {})]
    relay = client(server)
    _ = [frame async for frame in relay.frames()]
    server.phones = []
    await relay.keep_phones([OTHER])
    server.answer = lambda _request: refusal(503, "remote.unavailable")
    with pytest.raises(RelayError):
        await relay.keep_phones([])


@pytest.mark.parametrize(
    ("results", "code", "final"),
    [
        (["sent", "repeated"], None, False),
        (["remote.queue_full", "remote.queue_full"], "remote.queue_full", False),
        (["remote.offline", "remote.offline"], "remote.offline", True),
        (["sent", "remote.wrong_device"], "remote.wrong_device", True),
        (["sent"], "bad_answer", False),
        (["sent", "a text with a marker"], "bad_answer", True),
    ],
)
async def test_the_answer_for_each_message(server: Server, results: list[str], code: str | None, final: bool) -> None:
    """A batch arrived when each message did. Only a full mailbox can take the same messages later.

    Args:
        server: The fake server.
        results: What it says to the two messages.
        code: The expected code, or ``None``.
        final: Whether the phone cannot get it any more.
    """
    server.streams, server.phones, server.results = [event("ready", {})], [row("rp_1", PHONE)], results
    relay = client(server)
    _ = [frame async for frame in relay.frames()]
    if code is None:
        await relay.post("phone", PHONE, ["one", "two"])
        return
    with pytest.raises(RelayError) as refused:
        await relay.post("phone", PHONE, ["one", "two"])
    assert (refused.value.code, refused.value.final) == (code, final)


async def test_a_phone_with_no_pairing_at_the_server_gets_nothing(server: Server) -> None:
    """No text goes out for a phone that the server did not name."""
    with pytest.raises(RelayError) as refused:
        await client(server).post("phone", PHONE, ["x"])
    assert (refused.value.code, refused.value.final, server.requests) == ("remote.not_paired", True, [])


async def test_a_computer_that_the_server_has_as_off_proves_its_key_again(server: Server) -> None:
    """Phone control is on here, so the next connection turns it on at the server."""
    server.streams = [event("ready", {}), event("ready", {})]
    relay = client(server)
    _ = [frame async for frame in relay.frames()]
    server.answer = lambda request: (
        refusal(409, "remote.phone_control_off") if request.url.path.endswith("/commands") else None
    )
    with pytest.raises(RelayError):
        _ = [frame async for frame in relay.frames()]
    server.answer = lambda _request: None
    assert [frame async for frame in relay.frames()] == [RemovedPhones(())]
    assert server.paths("POST").count("/remote-control/computers") == 2


async def test_a_large_answer_is_cut_off(server: Server) -> None:
    """The memory for an answer has a limit."""
    server.answer = lambda _request: httpx.Response(200, content=b"x" * (relay_client.MAX_ANSWER_BYTES + 1))
    with pytest.raises(RelayError) as refused:
        await client(server).post("pairing", "pairing-link", ["x"])
    assert refused.value.code == "too_large"


async def test_a_refused_token_is_renewed_one_time(server: Server) -> None:
    """After ``desktop.token_expired`` the call goes out with a new token, and a second refusal is an error."""
    server.answer = lambda request: httpx.Response(
        200 if request.headers["authorization"] == "Bearer new" else 401,
        json={"code": "desktop.token_expired", "results": ["sent"]},
    )
    await client(server).post("pairing", "pairing-link", ["x"])
    assert len(server.requests) == 2
    server.answer = lambda _request: httpx.Response(401, json={"code": "desktop.token_expired"})
    with pytest.raises(RelayError) as refused:
        await client(server).post("pairing", "pairing-link", ["x"])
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
        await client(server).post("pairing", "pairing-link", ["x"])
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
    """Each frame has its own type, a phone with no pairing wants to pair, and a wrong event is skipped."""
    assert read_frame("message", json.dumps({**names(PHONE), "message": "t"})) == PhoneText(PHONE, "t")
    assert read_frame("message", json.dumps({**names(None, "l"), "message": "t"})) == PairingText("l", "t")
    assert read_frame("phone_connected", json.dumps(names(PHONE))) == SessionWanted(PHONE)
    assert read_frame("phone_connected", json.dumps(names(None, "l"))) == PairingWanted("l")
    good = {**names(PHONE), "message": "t"}
    changes = ({"phone_id": "../x"}, {"phone_id": 1}, {"phone_link_id": None}, {"phone_link_id": "x" * 129})
    wrong = ["", "[]", "null", "{}", "[" * 10_000, *(json.dumps({**good, **change}) for change in changes)]
    for name in ("message", "phone_connected", "other"):
        assert [read_frame(name, data) for data in wrong] == [None] * len(wrong)
    assert read_frame("message", json.dumps({**good, "message": "x" * (MAX_WIRE_BYTES + 1)})) is None
    assert read_frame("other", json.dumps(good)) is None
