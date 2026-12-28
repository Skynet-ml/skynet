"""Tests for the direct port of paired phones, with real TLS and a real WebSocket client on loopback.

The last part runs the port with the real bridge, a relay in memory and a scripted phone. The filter for real adapters is tested with adapters that macOS, Windows and
Linux report. The listener gets loopback addresses in place of that filter.
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import importlib
import itertools
import json
import random
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine, Generator
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from core.local import hosted_link
from core.local.remote import bridge as bridge_module
from core.local.remote import local_listener, network_addresses
from core.local.remote.bridge import Bridge
from core.local.remote.local_listener import (
    DirectConnection,
    LocalListener,
    Timing,
    TryLimiter,
    accept_upgrade,
    make_tls,
    new_tls_key,
    verify_answer,
)
from core.local.remote.network_addresses import Adapter, direct_addresses
from core.local.remote.relay import RemovedPhones
from core.local.remote.turns import live_turns
from core.local.tests.fake_phone import FakePhone, base
from core.local.tests.test_remote_bridge import CHAT, USER, World, desk_answers, holding, on_thread, until, world  # noqa: F401
from core.remote_control import pairing
from core.remote_control.pairing import RemoteControlError
from core.remote_control.protocol import COMMANDS, STATUS, Code, Command, Result
from core.remote_control.session import MAX_MESSAGE_WIRE_BYTES
from core.storage.models import RemoteControlCommandModel, RemoteControlPhoneModel

CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "remote-control"
sys.path.insert(0, str(CONTRACT))
try:
    vectors: Any = importlib.import_module("generate_direct_vectors")
finally:
    sys.path.remove(str(CONTRACT))
VECTORS = json.loads((CONTRACT / "vectors" / "direct.json").read_text(encoding="utf-8"))
# A correct body for each command.
BODIES = {
    entry["type"]: json.loads(entry["body"])
    for entry in json.loads((CONTRACT / "vectors" / "protocol.json").read_text(encoding="utf-8"))["commands"]
}

LOOPBACK = "127.0.0.1"


@pytest.fixture(autouse=True)
def no_thread_stays() -> Generator[None]:
    """Fail a test that leaves the thread of a listener.

    Yields:
        Nothing.
    """
    yield
    assert [thread for thread in threading.enumerate() if thread.name == "remote-direct"] == []


FAST = Timing(handshake=2.0, ping=5.0, check=0.05, check_when_off=0.05, addresses=0.05)
only_linux = pytest.mark.skipif(sys.platform != "linux", reason="only Linux has all of 127.0.0.0/8")


# --- The addresses ---

MAC = [
    Adapter("lo0", ("127.0.0.1", "::1", "fe80::1%lo0")),
    Adapter("en0", ("192.168.1.23", "fe80::1c2a:1%en0")),
    Adapter("en7", ("10.0.4.2",)),
    Adapter("en5", ("169.254.10.1",)),
    Adapter("en8", ("100.70.1.1",)),
    Adapter("en9", ("203.0.113.9", "198.18.0.1")),
    Adapter("awdl0", ("fe80::9%awdl0",)),
    Adapter("bridge100", ("192.168.64.1",)),
    Adapter("vmenet0", ()),
    Adapter("vmnet8", ("172.16.20.1",)),
    Adapter("vboxnet0", ("192.168.56.1",)),
    Adapter("feth1234", ("10.147.17.5",)),
    Adapter("ppp0", ("10.8.0.3",)),
    Adapter("ipsec0", ("10.9.0.3",)),
    Adapter("utun3", ("fe80::2%utun3",)),
    Adapter("utun4", ("100.101.102.103", "fd7a:115c:a1e0::1234:5678", "fe80::3%utun4")),
    Adapter("utun5", ("10.6.0.2",)),
    Adapter("utun6", ("100.96.0.5",)),
]
WINDOWS = [
    Adapter("Loopback Pseudo-Interface 1", ("127.0.0.1",), "Software Loopback Interface 1", 24),
    Adapter("Wi-Fi", ("192.168.1.24", "fe80::5"), "Intel(R) Wi-Fi 6E AX211 160MHz", 71, True),
    Adapter("Ethernet", ("10.0.4.3",), "Realtek PCIe GbE Family Controller", 6, True),
    Adapter("Cellular", ("10.44.3.2", "100.72.1.9"), "Snapdragon X55 5G Modem", 243, True),
    Adapter("vEthernet (WSL (Hyper-V firewall))", ("172.28.96.1",), "Hyper-V Virtual Ethernet Adapter", 6),
    Adapter("vEthernet (Default Switch)", ("172.20.0.1",), "Hyper-V Virtual Ethernet Adapter #2", 6),
    Adapter("VMware Network Adapter VMnet8", ("192.168.80.1",), "VMware Virtual Ethernet Adapter for VMnet8", 6),
    Adapter("Ethernet 3", ("192.168.56.1",), "VirtualBox Host-Only Ethernet Adapter", 6),
    Adapter("Ethernet 4", ("10.8.0.6",), "TAP-Windows Adapter V9", 6, True),
    Adapter("Ethernet 5", ("10.20.0.6",), "Cisco AnyConnect Virtual Miniport Adapter", 6, True),
    Adapter("Local Area Connection* 10", ("192.168.137.1",), "Microsoft Wi-Fi Direct Virtual Adapter", 71, True),
    Adapter("Ethernet 6", ("100.80.0.9",), "Intel(R) Ethernet Connection I219-V", 6, True),
    Adapter("Tailscale", ("100.101.102.104", "fd7a:115c:a1e0::9"), "Tailscale Tunnel", 53),
    Adapter("wg0", ("10.7.0.2",), "WireGuard Tunnel", 53),
]
LINUX = [
    Adapter("lo", ("127.0.0.1",)),
    Adapter("wlp2s0", ("192.168.1.25",)),
    Adapter("enp3s0", ("172.16.5.4",)),
    Adapter("eth0", ("10.0.4.5", "172.32.0.1", "198.51.100.7")),
    Adapter("docker0", ("172.17.0.1",)),
    Adapter("br-5f3e1c9a7b21", ("172.18.0.1",)),
    Adapter("veth12ab", ("169.254.3.4",)),
    Adapter("virbr0", ("192.168.122.1",)),
    Adapter("lxdbr0", ("10.55.0.1",)),
    Adapter("cni0", ("10.244.0.1",)),
    Adapter("tun0", ("10.8.0.10",)),
    Adapter("wg0", ("10.7.0.3",)),
    Adapter("wwan0", ("10.65.3.3", "100.90.0.1")),
    Adapter("ztabcdef12", ("10.147.17.9",)),
    Adapter("tailscale0", ("100.101.102.105", "fd7a:115c:a1e0::a", "192.168.9.9")),
]


@pytest.mark.parametrize(
    ("platform", "adapters", "expected"),
    [
        ("darwin", MAC, {"192.168.1.23", "10.0.4.2", "100.101.102.103"}),
        ("win32", WINDOWS, {"192.168.1.24", "10.0.4.3", "100.101.102.104"}),
        ("linux", LINUX, {"192.168.1.25", "172.16.5.4", "10.0.4.5", "100.101.102.105"}),
    ],
)
def test_only_private_addresses_of_real_adapters(platform: str, adapters: list[Adapter], expected: set[str]) -> None:
    """No loopback, link-local, public, container, VM, VPN or mobile address, and 100.64/10 only from Tailscale."""
    assert direct_addresses(adapters, platform) == expected


@pytest.mark.parametrize(
    ("caller", "reached", "expected"),
    [
        ("192.168.1.9", "192.168.1.23", True),
        ("10.200.0.1", "10.0.4.2", True),
        ("172.31.255.255", "192.168.1.23", True),
        ("100.101.102.103", "100.101.102.105", True),
        # A provider can give this range to its own customers, and a router can send them to the computer.
        ("100.80.3.4", "192.168.1.23", False),
        ("192.168.1.9", "100.101.102.105", False),
        ("172.32.0.1", "192.168.1.23", False),
        ("100.128.0.1", "100.101.102.105", False),
        ("203.0.113.5", "192.168.1.23", False),
        ("8.8.8.8", "100.101.102.105", False),
        ("169.254.1.1", "192.168.1.23", False),
        ("127.0.0.1", "192.168.1.23", False),
        ("nonsense", "192.168.1.23", False),
    ],
)
def test_only_private_callers(caller: str, reached: str, expected: bool) -> None:
    """A router can send callers from the internet to a private address, so both must be in one kind of network."""
    assert network_addresses.is_private_caller(caller, reached) is expected


def test_adapters_of_this_computer() -> None:
    """The system gives its adapters, and the filter takes no loopback address."""
    names = [address for adapter in network_addresses.list_adapters() for address in adapter.addresses]
    assert LOOPBACK in names
    assert LOOPBACK not in network_addresses.current_addresses()


def test_windows_row_has_the_size_of_the_system_type() -> None:
    """A wrong size would make Windows write past the end of the row."""
    row = network_addresses._WindowsRow
    assert (ctypes.sizeof(row), row.interface_type.offset, row.flags.offset) == (1352, 1128, 1152)


# --- The proof of the phone ---


def test_vectors_are_what_the_generator_makes() -> None:
    """The file is not old."""
    assert vectors.render() == (CONTRACT / "vectors" / "direct.json").read_text(encoding="utf-8")


def check_vector(wire: str) -> pairing.PairedPhone:
    """Check an answer against the values of the vector file.

    Args:
        wire: The answer.

    Returns:
        The phone.
    """
    tls_key_hash = hashlib.sha256(bytes.fromhex(VECTORS["public_keys"]["tls"])).digest()
    assert tls_key_hash.hex() == VECTORS["tls_hash"]
    challenge = bytes.fromhex(VECTORS["challenge"])
    return verify_answer(wire, challenge, VECTORS["computer_id"], tls_key_hash, [vectors.PHONE])


def test_valid_vector() -> None:
    """The answer of the paired phone is accepted."""
    assert check_vector(VECTORS["answer"]) == vectors.PHONE


@pytest.mark.parametrize("case", VECTORS["invalid"], ids=lambda case: case["name"])
def test_invalid_vector(case: dict[str, str]) -> None:
    """Each wrong answer is refused, and an unknown phone has the code of a wrong signature."""
    with pytest.raises(RemoteControlError) as refused:
        check_vector(case["wire"])
    assert refused.value.code == case["error"]


def test_unknown_phone_costs_a_signature_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """The time of the answer does not tell which phones are paired."""
    checks = []
    verify = local_listener.verify_signature
    monkeypatch.setattr(local_listener, "verify_signature", lambda *values: checks.append(1) or verify(*values))
    for wire in (vectors.answer(vectors.OTHER_KEY), vectors.answer(vectors.OTHER_KEY, vectors.UNKNOWN_PHONE.phone_id)):
        with pytest.raises(RemoteControlError):
            check_vector(wire)
    assert len(checks) == 2


# --- TLS ---


def test_no_clear_key_on_disk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The file has only the encrypted key, and it is gone after the load."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    written = []
    load = ssl.SSLContext.load_cert_chain

    def spy(context: ssl.SSLContext, path: Path, password: bytes) -> None:
        """Record the file, then load it.

        Args:
            context: The TLS context.
            path: The file.
            password: The password of the key.
        """
        written.append((path.read_bytes(), password))
        load(context, path, password=password)

    monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", spy)
    key = new_tls_key()
    make_tls(key)
    [(content, password)] = written
    assert b"BEGIN ENCRYPTED PRIVATE KEY" in content
    assert b"BEGIN PRIVATE KEY" not in content
    assert password not in content
    assert list(tmp_path.iterdir()) == []


def test_certificate_tells_nothing() -> None:
    """Two computers have the same certificate, but for the key and the signature."""
    parsed = [
        x509.load_pem_x509_certificate(local_listener._certificate(vectors.make_test_key(name)))
        for name in ("tls key", "tls key of another computer")
    ]
    first, second = (
        (item.subject, item.issuer, item.serial_number, item.not_valid_before_utc, item.not_valid_after_utc)
        for item in parsed
    )
    assert first == second
    assert first[0].rfc4514_string() == "CN=localhost"
    assert len(parsed[0].extensions) == 0


# --- The WebSocket request ---

GOOD_HEADERS = [
    ("Host", "10.0.0.2:28417"),
    ("Upgrade", "websocket"),
    ("Connection", "keep-alive, Upgrade"),
    ("Sec-WebSocket-Key", base64.b64encode(b"the sample nonce").decode()),
    ("Sec-WebSocket-Version", "13"),
    ("Sec-WebSocket-Extensions", "permessage-deflate"),
]


def head(headers: list[tuple[str, str]], first: str = "GET /direct HTTP/1.1") -> bytes:
    """Build a request.

    Args:
        headers: The names and values.
        first: The request line.

    Returns:
        The bytes.
    """
    return "\r\n".join([first, *(f"{name}: {value}" for name, value in headers), "", ""]).encode("latin-1")


def changed(name: str, value: str | None) -> list[tuple[str, str]]:
    """Replace or remove one good header.

    Args:
        name: The header.
        value: The new value, or ``None`` to remove it.

    Returns:
        The headers.
    """
    new = [] if value is None else [(name, value)]
    return [*(header for header in GOOD_HEADERS if header[0] != name), *new]


def test_good_request_has_no_compression_and_no_name() -> None:
    """The answer has only what the standard needs."""
    assert accept_upgrade(head(GOOD_HEADERS), "10.0.0.2:28417") == (
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\r\n"
    )


@pytest.mark.parametrize(
    "request_head",
    [
        pytest.param(head([*GOOD_HEADERS, ("Origin", "https://example.com")]), id="origin"),
        pytest.param(head([*GOOD_HEADERS, ("oRiGiN", "null")]), id="origin in other letters"),
        pytest.param(head(changed("Host", "example.com:28417")), id="host name"),
        pytest.param(head(changed("Host", "10.0.0.2")), id="host without port"),
        pytest.param(head(changed("Host", "10.0.0.3:28417")), id="other address"),
        pytest.param(head(changed("Host", None)), id="no host"),
        pytest.param(head([*GOOD_HEADERS, ("Host", "10.0.0.2:28417")]), id="host twice"),
        pytest.param(head(GOOD_HEADERS, "GET / HTTP/1.1"), id="other path"),
        pytest.param(head(GOOD_HEADERS, "GET /direct?x=1 HTTP/1.1"), id="query"),
        pytest.param(head(GOOD_HEADERS, "POST /direct HTTP/1.1"), id="post"),
        pytest.param(head(GOOD_HEADERS, "GET /direct HTTP/1.0"), id="old http"),
        pytest.param(head([("Host", "10.0.0.2:28417")]), id="plain http"),
        pytest.param(head(changed("Sec-WebSocket-Version", "8")), id="old version"),
        pytest.param(head(changed("Sec-WebSocket-Key", "dGhl")), id="short key"),
        pytest.param(head([*GOOD_HEADERS, *((f"X-{number}", "1") for number in range(20))]), id="many headers"),
        pytest.param(head([*GOOD_HEADERS, ("Bad name", "1")]), id="bad header name"),
        pytest.param(head([*GOOD_HEADERS, ("X", "\xe9")]), id="not ascii"),
        pytest.param(head([*GOOD_HEADERS, ("X", "a\nOrigin: b")]), id="bare line feed"),
    ],
)
def test_other_request_is_refused(request_head: bytes) -> None:
    """A web page, a changed DNS name and every other request are refused."""
    with pytest.raises(ValueError):
        accept_upgrade(request_head, "10.0.0.2:28417")


# --- The limit for tries ---


def test_five_tries_a_minute() -> None:
    """The sixth try waits, other addresses do not, and a paired phone does not use up tries."""
    now = [0.0]
    tries = TryLimiter(lambda: now[0])
    assert [tries.take("a") for _ in range(6)] == [True] * 5 + [False]
    assert tries.take("b")
    tries.give_back("a")
    assert tries.take("a")
    now[0] = 59.9
    assert not tries.take("a")
    now[0] = 60.0
    assert tries.take("a")


def test_table_of_tries_does_not_grow(monkeypatch: pytest.MonkeyPatch) -> None:
    """Many addresses cannot fill the memory."""
    monkeypatch.setattr(local_listener, "MAX_TRACKED_ADDRESSES", 3)
    tries = TryLimiter(lambda: 0.0)
    for number in range(50):
        tries.take(str(number))
    assert len(tries) == 3


# --- The listener ---


class FakeHost:
    """The rest of the app. It sends each message back."""

    def __init__(self) -> None:
        """Start with phone control on and one paired phone."""
        self.allowed = True
        self.phones = [vectors.PHONE]
        self.key: bytes | None = None
        self.received: list[str] = []
        self.connections: list[DirectConnection] = []
        self.ended = 0

    def is_allowed(self) -> bool:
        """Return the switch."""
        return self.allowed

    def paired_phones(self) -> list[pairing.PairedPhone]:
        """Return the paired phones."""
        return self.phones

    def computer_id(self) -> str:
        """Return the id of the test computer."""
        return vectors.COMPUTER_ID

    def load_tls_key(self) -> bytes | None:
        """Read the key from the fake vault."""
        return self.key

    def store_tls_key(self, key: bytes) -> None:
        """Save the key in the fake vault.

        Args:
            key: The key.
        """
        self.key = key

    async def serve(self, connection: DirectConnection) -> None:
        """Send each message back until the connection ends.

        Args:
            connection: The connection.
        """
        self.connections.append(connection)
        while (text := await connection.receive()) is not None:
            self.received.append(text)
            if text == "bye":
                break
            connection.send(text)
        self.ended += 1


@pytest.fixture
def host() -> FakeHost:
    """Make the fake app.

    Returns:
        The host.
    """
    return FakeHost()


def wait_for(condition: Callable[[], object], seconds: float = 5.0) -> None:
    """Wait until something is true.

    Args:
        condition: What must become true.
        seconds: The longest wait.
    """
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "It did not happen in time"
        time.sleep(0.005)


def on_loopback(host: local_listener.DirectHost, **options: Any) -> LocalListener:
    """Make a listener on loopback that does not run yet.

    Args:
        host: The app.
        **options: Other arguments of the listener.

    Returns:
        The listener.
    """
    # Each look at this clock is a minute later, so the limit for tries acts only in its own test.
    minutes = itertools.count()
    defaults: dict[str, Any] = {
        "addresses": lambda: [LOOPBACK],
        "first_port": random.randrange(20000, 28000),
        "timing": FAST,
        "clock": lambda: next(minutes) * 61.0,
        "is_caller_allowed": lambda _caller, _reached: True,
    }
    return LocalListener(host, **{**defaults, **options})


@contextmanager
def running(host: FakeHost, **options: Any) -> Generator[LocalListener]:
    """Run a listener on loopback.

    Args:
        host: The fake app.
        **options: Other arguments of the listener.

    Yields:
        The listener.
    """
    listener = on_loopback(host, **options)
    listener.start()
    try:
        yield listener
    finally:
        listener.stop()
        assert not listener._thread.is_alive()


def open_route(listener: LocalListener) -> local_listener.DirectRoute:
    """Wait until the port is open.

    Args:
        listener: The listener.

    Returns:
        The route.
    """
    wait_for(lambda: listener.route)
    assert listener.route is not None
    return listener.route


def client_tls() -> ssl.SSLContext:
    """Make the TLS settings of a caller that checks the key later.

    Returns:
        The context.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def dial(listener: LocalListener, address: str = LOOPBACK, **options: Any) -> connect:
    """Open a WebSocket to the listener.

    Args:
        listener: The listener.
        address: The address to use.
        **options: Other arguments of the client.

    Returns:
        The connection, to use with ``async with``.
    """
    port = open_route(listener).port
    return connect(f"wss://{address}:{port}/direct", ssl=client_tls(), max_size=None, **options)


async def prove(client: ClientConnection, **values: Any) -> None:
    """Answer the challenge as the phone does, with the TLS key that the client sees.

    Args:
        client: The connection.
        **values: Values that must be different from the correct ones.
    """
    message = pairing.decode_wire(
        await client.recv(decode=True), "direct.challenge", {"challenge": pairing.read_exact(32)}
    )
    certificate = x509.load_der_x509_certificate(
        client.transport.get_extra_info("ssl_object").getpeercert(binary_form=True)
    )
    seen = certificate.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    await client.send(
        vectors.answer(**{"challenge": message["challenge"], "tls_key_hash": hashlib.sha256(seen).digest(), **values})
    )


def run(work: Coroutine[Any, Any, None]) -> None:
    """Run the client side of a test, for 10 seconds at most.

    Args:
        work: The client.
    """
    asyncio.run(asyncio.wait_for(work, 10))


def raw_call(listener: LocalListener, data: bytes, tls: bool = True, enough: bytes = b"\0") -> bytes:
    """Send bytes and read until the listener ends the connection.

    Args:
        listener: The listener.
        data: The bytes to send.
        tls: Whether to use TLS.
        enough: Stop when this came back.

    Returns:
        All bytes that came back.
    """
    route = open_route(listener)
    received = b""
    with socket.create_connection((LOOPBACK, route.port), timeout=5) as plain:
        caller = client_tls().wrap_socket(plain) if tls else plain
        caller.sendall(data)
        try:
            while enough not in received and (part := caller.recv(4096)):
                received += part
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            caller.close()
    return received


def request_for(listener: LocalListener, headers: list[tuple[str, str]] = GOOD_HEADERS, **options: str) -> bytes:
    """Build a request with the address of the listener.

    Args:
        listener: The listener.
        headers: The headers.
        **options: The request line as ``first``.

    Returns:
        The bytes.
    """
    host_value = f"{LOOPBACK}:{open_route(listener).port}"
    return head([(name, host_value if name == "Host" else value) for name, value in headers], **options)


def test_paired_phone_talks_to_the_host(host: FakeHost) -> None:
    """The phone sees the TLS key of the route, proves its key, and gets no compression."""
    with running(host) as listener:

        async def phone() -> None:
            """Connect, talk and leave."""
            async with dial(listener) as client:
                assert client.response is not None
                assert set(client.response.headers) == {"upgrade", "connection", "sec-websocket-accept"}
                assert client.protocol.extensions == []
                assert client.transport.get_extra_info("ssl_object").version() == "TLSv1.3"
                await prove(client, tls_key_hash=open_route(listener).tls_key_hash)
                for text in ("hello", "שלום"):
                    await client.send(text)
                    assert await client.recv() == text
                await client.send(["in ", "three ", "parts"])
                assert await client.recv() == "in three parts"

        run(phone())
        wait_for(lambda: host.ended == 1)
        assert host.connections[0].phone == vectors.PHONE
        first_key, first_hash = host.key, open_route(listener).tls_key_hash
    with running(host) as listener:
        assert (host.key, open_route(listener).tls_key_hash) == (first_key, first_hash)


def test_host_can_end_the_connection(host: FakeHost) -> None:
    """When the host is done, the phone gets a normal end."""
    with running(host) as listener:

        async def phone() -> None:
            """Ask for the end."""
            async with dial(listener) as client:
                await prove(client)
                await client.send("bye")
                with pytest.raises(ConnectionClosed):
                    await client.recv()
                assert client.close_code == 1000

        run(phone())


async def answer_with(client: ClientConnection, message: Any) -> None:
    """Read the challenge and send something else.

    Args:
        client: The connection.
        message: The message, or its parts.
    """
    await client.recv()
    await client.send(message)


def refused_answer(listener: LocalListener, answer: Callable[[ClientConnection], Coroutine[Any, Any, None]]) -> str:
    """Give a wrong answer and record what the caller can see.

    Args:
        listener: The listener.
        answer: Sends the answer.

    Returns:
        How the connection ended.
    """
    seen = []

    async def caller() -> None:
        """Connect and answer."""
        async with dial(listener) as client:
            await answer(client)
            with pytest.raises(ConnectionClosed) as closed:
                await client.recv()
            seen.append(f"{closed.value.rcvd} {client.close_code} {client.close_reason!r}")

    run(caller())
    return seen[0]


def test_wrong_callers_all_see_the_same(host: FakeHost) -> None:
    """An unknown phone, a wrong key, a removed phone, a large message and nonsense get no reason."""
    host.phones = [vectors.PHONE, vectors.make_phone(vectors.COMMAND_KEY, vectors.OTHER_KEY)]
    with running(host) as listener:
        endings = {
            refused_answer(listener, lambda client: prove(client, key=vectors.OTHER_KEY)),
            refused_answer(
                listener,
                lambda client: prove(client, key=vectors.OTHER_KEY, phone_id=vectors.UNKNOWN_PHONE.phone_id),
            ),
            refused_answer(listener, lambda client: prove(client, challenge=bytes(32))),
            refused_answer(listener, lambda client: prove(client, tls_key_hash=bytes(32))),
            refused_answer(listener, lambda client: answer_with(client, "nonsense")),
            refused_answer(listener, lambda client: answer_with(client, b"binary")),
            refused_answer(listener, lambda client: answer_with(client, "a" * 4097)),
            refused_answer(listener, lambda client: answer_with(client, ["a" * 4000, "a" * 97])),
        }
        host.phones = host.phones[1:]
        endings.add(refused_answer(listener, prove))
    assert endings == {"None 1006 ''"}
    assert host.connections == []


def test_old_answer_does_not_work_again(host: FakeHost) -> None:
    """Each connection has its own challenge."""
    answers: list[Any] = []
    with running(host) as listener:

        async def record() -> None:
            """Answer one time in the correct way and keep the text."""
            async with dial(listener) as client:
                send = client.send

                async def keep(text: Any) -> None:
                    """Keep a message and send it.

                    Args:
                        text: The message.
                    """
                    answers.append(text)
                    await send(text)

                client.send = keep  # ty: ignore[invalid-assignment]
                await prove(client)
                await client.send("hello")
                assert await client.recv() == "hello"

        run(record())
        refused_answer(listener, lambda client: answer_with(client, answers[0]))
    assert len(host.connections) == 1


@pytest.mark.parametrize("name", ["X:", "Connection:", "Connection: a,"])
def test_long_line_of_spaces_takes_no_time(name: str) -> None:
    """An unknown caller cannot keep the process busy with one request.

    Args:
        name: The start of the header line.
    """
    start = time.monotonic()
    for end in ("\x01", "x", ""):
        with pytest.raises(ValueError, match=r"header|request"):
            accept_upgrade(f"GET /direct HTTP/1.1\r\n{name}{' ' * 4000}{end}\r\n\r\n".encode(), "10.0.0.2:28417")
    assert time.monotonic() - start < 0.5


def test_plain_requests_get_nothing(host: FakeHost) -> None:
    """The local API, a page, a web origin and another host name get no byte back."""
    with running(host) as listener:
        for request_head in (
            request_for(listener, [("Host", "x")], first="GET /api/health HTTP/1.1"),
            request_for(listener, first="GET / HTTP/1.1"),
            request_for(listener, [*GOOD_HEADERS, ("Origin", "https://example.com")]),
            head(changed("Host", f"localhost:{open_route(listener).port}")),
            head(GOOD_HEADERS),
            b"x" * 5000,
        ):
            assert raw_call(listener, request_head) == b""
        assert raw_call(listener, request_for(listener), enough=b"HTTP/1.1 101 ")


def test_http_without_tls_gets_no_http(host: FakeHost) -> None:
    """A request with no TLS gets a TLS alert at most: no page and no redirect."""
    with running(host) as listener:
        received = raw_call(listener, request_for(listener), tls=False)
    assert received == b"" or (received[0] == 21 and len(received) == 7)


def test_only_tls_1_3(host: FakeHost) -> None:
    """An older TLS version is refused."""
    with running(host) as listener:
        context = client_tls()
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        address = (LOOPBACK, open_route(listener).port)
        with (
            socket.create_connection(address, timeout=5) as plain,
            pytest.raises((ssl.SSLError, ConnectionError)),
        ):
            context.wrap_socket(plain)


@pytest.mark.parametrize("step", ["tls", "request", "answer"])
def test_slow_caller_is_closed(host: FakeHost, step: str) -> None:
    """One time limit covers all steps, also for a caller that sends one byte at a time."""
    timing = Timing(handshake=0.4, ping=5.0, check=0.05, check_when_off=0.05, addresses=0.05)
    with running(host, timing=timing) as listener:
        port = open_route(listener).port
        start = time.monotonic()
        with socket.create_connection((LOOPBACK, port), timeout=5) as plain:
            caller = plain
            if step != "tls":
                caller = client_tls().wrap_socket(plain)
            if step == "answer":
                caller.sendall(request_for(listener))
                caller.recv(4096)
            caller.settimeout(0.02)
            is_closed = False
            while not is_closed:
                assert time.monotonic() - start < 2
                try:
                    if step == "request":
                        caller.sendall(b"G")
                    is_closed = caller.recv(4096) == b""
                except TimeoutError:
                    continue
                except (ConnectionError, ssl.SSLError):
                    is_closed = True
            caller.close()
        assert time.monotonic() - start >= 0.3
        wait_for(lambda: not listener._unauthenticated)
    assert host.connections == []


@pytest.mark.parametrize("ping", [5.0, 0.0001])
def test_flood_of_pings_before_the_proof_fills_no_memory(
    host: FakeHost, monkeypatch: pytest.MonkeyPatch, ping: float
) -> None:
    """A stranger sends pings and reads no answer. The computer keeps almost nothing for the caller."""
    waiting: list[int] = []
    flush = local_listener.DirectConnection._flush

    def recorded(connection: local_listener.DirectConnection) -> None:
        """Send as usual, and note what waits.

        Args:
            connection: The connection.
        """
        flush(connection)
        waiting.append(connection._transport.get_write_buffer_size())

    monkeypatch.setattr(local_listener.DirectConnection, "_flush", recorded)
    # A client masks its frames; this mask is zero.
    pings = (b"\x89\xfd" + bytes(4) + bytes(125)) * 500
    timing = Timing(handshake=2.0, ping=ping, check=0.05, check_when_off=0.05, addresses=0.05)
    with running(host, timing=timing) as listener:
        port = open_route(listener).port
        with client_tls().wrap_socket(socket.create_connection((LOOPBACK, port), timeout=5)) as caller:
            caller.sendall(request_for(listener))
            with pytest.raises(OSError):
                for _ in range(1000):
                    caller.sendall(pings)
        wait_for(lambda: not listener._unauthenticated)
    # One read of the listener can hold some hundred pings before it looks at the limit.
    assert max(waiting) < 256 * 1024
    assert host.connections == []


def test_callers_that_wait_are_closed_when_it_goes_off(host: FakeHost) -> None:
    """A caller in the middle of a step does not keep its connection."""
    with running(host) as listener:
        port = open_route(listener).port
        for delay in (0.0, 0.05):
            waiting = [socket.create_connection((LOOPBACK, port), timeout=1) for _ in range(5)]
            time.sleep(delay)
            host.allowed = False
            listener.refresh()
            for caller in waiting:
                with caller, suppress(ConnectionError):
                    assert caller.recv(1) == b""
            wait_for(lambda: listener.route is None)
            host.allowed = True
            assert open_route(listener).port == port


def test_caller_from_outside_is_dropped_before_tls(host: FakeHost) -> None:
    """The real check of the listener takes no caller that is not in a private network."""
    with running(host, is_caller_allowed=network_addresses.is_private_caller) as listener:
        port = open_route(listener).port
        with socket.create_connection((LOOPBACK, port), timeout=1) as caller:
            assert caller.recv(1) == b""
        assert len(listener._tries) == 0


def test_ten_unknown_callers_at_most(host: FakeHost) -> None:
    """The eleventh waiting caller is dropped before TLS, and a free place works again."""
    with running(host) as listener:
        port = open_route(listener).port
        waiting = [socket.create_connection((LOOPBACK, port), timeout=5) for _ in range(10)]
        wait_for(lambda: len(listener._unauthenticated) == 10)
        with socket.create_connection((LOOPBACK, port), timeout=1) as extra:
            assert extra.recv(1) == b""
        for caller in waiting:
            caller.close()
        wait_for(lambda: not listener._unauthenticated)
        assert raw_call(listener, request_for(listener), enough=b"HTTP/1.1 101 ")


def test_sixth_try_in_a_minute_is_dropped(host: FakeHost) -> None:
    """Wrong tries use up the limit of an address. Correct ones do not."""
    with running(host, clock=lambda: 0.0) as listener:

        async def phone() -> None:
            """Connect with the correct key."""
            async with dial(listener) as client:
                await prove(client)
                await client.send("hello")
                assert await client.recv() == "hello"

        for _ in range(6):
            run(phone())
        for _ in range(5):
            assert raw_call(listener, b"x\r\n\r\n") == b""
        with pytest.raises((OSError, EOFError)):
            run(phone())


def test_large_messages_after_the_proof(host: FakeHost) -> None:
    """The largest message of a session fits. One byte more ends the connection."""
    with running(host) as listener:

        async def phone() -> None:
            """Send a message at the limit and one above it."""
            async with dial(listener) as client:
                await prove(client)
                await asyncio.to_thread(wait_for, lambda: host.connections)
                await client.send("a" * MAX_MESSAGE_WIRE_BYTES)
                assert len(await client.recv()) == MAX_MESSAGE_WIRE_BYTES
                with pytest.raises(ConnectionClosed):
                    await client.send("a" * (MAX_MESSAGE_WIRE_BYTES + 1))
                    await client.recv()

        run(phone())
    assert len(host.received) == 1


def test_phone_that_does_not_read_is_closed(host: FakeHost, monkeypatch: pytest.MonkeyPatch) -> None:
    """The messages that wait for a slow phone cannot fill the memory."""
    monkeypatch.setattr(local_listener, "MAX_UNSENT_BYTES", 100_000)
    with running(host) as listener:

        async def phone() -> None:
            """Connect and read nothing."""
            async with dial(listener) as client:
                await prove(client)
                await asyncio.to_thread(wait_for, lambda: host.connections)
                client.transport.pause_reading()
                for _ in range(200):
                    host.connections[0].send("a" * 100_000)
                await asyncio.to_thread(wait_for, lambda: host.ended == 1)
                client.transport.abort()

        run(phone())


QUIET = Timing(handshake=2.0, ping=0.1, silence=0.5, check=0.05, check_when_off=0.05, addresses=0.05)


def test_the_times_of_the_contract() -> None:
    """Both sides send a ping each 10 seconds, and end a connection after 30 seconds of silence."""
    assert (Timing().ping, Timing().silence) == (10.0, 30.0)


def test_silent_phone_gets_pings_then_the_end(host: FakeHost) -> None:
    """A phone that only answers pings stays. A phone that is gone with no close frame ends after the silence limit."""
    with running(host, timing=QUIET) as listener:

        async def phone() -> None:
            """Answer pings, then disappear."""
            async with dial(listener) as client:
                await prove(client)
                await asyncio.sleep(1.2)
                assert host.ended == 0
                client.transport.pause_reading()
                start = time.monotonic()
                await asyncio.to_thread(wait_for, lambda: host.ended == 1)
                assert 0.3 < time.monotonic() - start < 1.5
                client.transport.abort()

        run(phone())


def test_clock_with_steps_ends_the_connection_in_one_try(host: FakeHost, monkeypatch: pytest.MonkeyPatch) -> None:
    """A timer can end while the clock still shows a moment less than the limit. The computer does not wait again."""
    with running(host, timing=QUIET) as listener:

        async def phone() -> None:
            """Prove the key, then stay silent while the clock does not move."""
            async with dial(listener) as client:
                await prove(client)
                await asyncio.to_thread(wait_for, lambda: len(host.connections) == 1)
                stuck = QUIET.silence - 0.01
                monkeypatch.setattr(local_listener.DirectConnection, "_quiet_seconds", lambda _self: stuck)
                await asyncio.to_thread(wait_for, lambda: host.ended == 1, 1.5)

        run(phone())


def test_pings_of_the_phone_keep_the_connection(host: FakeHost) -> None:
    """The computer answers each ping of the phone, and a ping is a sign of life."""
    only_phone = Timing(handshake=2.0, ping=60.0, silence=0.5, check=0.05, check_when_off=0.05, addresses=0.05)
    with running(host, timing=only_phone) as listener:

        async def phone() -> None:
            """Send pings, then nothing."""
            async with dial(listener) as client:
                await prove(client)
                for _ in range(10):
                    await asyncio.wait_for(await client.ping(), 1)
                    await asyncio.sleep(0.1)
                assert host.ended == 0
                await asyncio.to_thread(wait_for, lambda: host.ended == 1, 1.5)

        run(phone())


def test_sleep_of_the_computer_counts_as_silence(host: FakeHost, monkeypatch: pytest.MonkeyPatch) -> None:
    """The monotonic clock can stop in a sleep. The wall clock then shows that the phone is long gone."""
    jump = [0.0]
    clocks = SimpleNamespace(monotonic=time.monotonic, time=lambda: time.time() + jump[0])
    monkeypatch.setattr(local_listener, "time", clocks)
    timing = Timing(handshake=2.0, ping=0.1, silence=30.0, check=0.05, check_when_off=0.05, addresses=0.05)
    with running(host, timing=timing) as listener:

        async def phone() -> None:
            """Disappear while the computer sleeps."""
            async with dial(listener) as client:
                await prove(client)
                await asyncio.to_thread(wait_for, lambda: host.connections)
                client.transport.pause_reading()
                jump[0] = 3600.0
                await asyncio.to_thread(wait_for, lambda: host.ended == 1, 2)
                client.transport.abort()

        run(phone())


@pytest.mark.parametrize("way", ["refresh", "list", "off", "error"])
def test_removal_closes_the_socket_within_a_second(host: FakeHost, way: str) -> None:
    """A removal ends the connection from another thread, and also if nobody calls the listener."""
    # With this slow check, only the call can end the connection in time.
    called = Timing(handshake=2.0, ping=5.0, check=30.0, check_when_off=0.05, addresses=30.0)
    with running(host, timing=called if way in ("refresh", "off") else FAST) as listener:

        async def phone() -> None:
            """Connect and wait for the end."""
            async with dial(listener) as client:
                await prove(client)
                await client.send("hello")
                assert await client.recv() == "hello"
                start = time.monotonic()
                if way == "off":
                    host.allowed = False
                    listener.refresh()
                elif way == "error":
                    host.is_allowed = lambda: 1 / 0  # ty: ignore[invalid-assignment]
                else:
                    host.phones = []
                    if way == "refresh":
                        await asyncio.to_thread(listener.refresh)
                with pytest.raises(ConnectionClosed):
                    await client.recv()
                assert time.monotonic() - start < 1

        run(phone())
        wait_for(lambda: host.ended == 1)
        assert (open_route(listener) is not None) if way in ("refresh", "list") else (listener.route is None)


def test_message_that_waits_is_lost_after_a_removal(host: FakeHost) -> None:
    """A command that came before the removal, but was not read yet, does not run."""
    slow = Timing(handshake=2.0, ping=5.0, check=30.0, check_when_off=0.05, addresses=0.05)
    with running(host, timing=slow) as listener:

        async def phone() -> None:
            """Send a command when the phone is already out of the list."""
            async with dial(listener) as client:
                await prove(client)
                await asyncio.to_thread(wait_for, lambda: host.connections)
                host.phones = []
                await client.send("delete everything")
                with pytest.raises(ConnectionClosed):
                    await client.recv()

        run(phone())
    assert host.received == []


def test_no_port_when_it_is_not_allowed(host: FakeHost) -> None:
    """The port is closed at first, open when allowed, and closed again after it."""
    host.allowed = False
    port = random.randrange(20000, 28000)
    with running(host, first_port=port) as listener:

        def is_open() -> bool:
            """Tell if anything listens on the port."""
            with socket.socket() as caller:
                return caller.connect_ex((LOOPBACK, port)) == 0

        time.sleep(0.2)
        assert not is_open()
        assert host.key is None
        for _ in range(2):
            host.allowed = True
            listener.refresh()
            assert open_route(listener).port == port
            assert is_open()
            host.allowed = False
            listener.refresh()
            wait_for(lambda: listener.route is None)
            wait_for(lambda: not is_open(), 1)
        host.allowed = True
        open_route(listener)
    assert not is_open()


def test_new_connection_of_a_phone_replaces_the_old_one(host: FakeHost) -> None:
    """After a change of the network, the old connection does not stay."""
    with running(host) as listener:

        async def phone() -> None:
            """Connect two times."""
            async with dial(listener) as old, dial(listener) as new:
                await prove(old)
                await asyncio.to_thread(wait_for, lambda: len(host.connections) == 1)
                await prove(new)
                with pytest.raises(ConnectionClosed):
                    await old.recv()
                await new.send("hello")
                assert await new.recv() == "hello"

        run(phone())


def test_taken_port_gives_the_next_one(host: FakeHost) -> None:
    """Another program keeps its port."""
    with socket.socket() as other:
        other.bind((LOOPBACK, 0))
        other.listen()
        port = other.getsockname()[1]
        with running(host, first_port=port) as listener:
            assert port < open_route(listener).port < port + 20


@only_linux
def test_change_of_addresses_keeps_other_connections(host: FakeHost) -> None:
    """A new address gets a socket, a lost one loses its connection, and the rest goes on."""
    addresses = ["127.0.0.1"]
    with running(host, addresses=lambda: list(addresses)) as listener:

        async def phone() -> None:
            """Stay connected while the addresses change."""
            async with dial(listener) as client:
                await prove(client)
                port = open_route(listener).port
                addresses.append("127.0.0.2")
                await asyncio.to_thread(wait_for, lambda: len(open_route(listener).addresses) == 2)
                assert open_route(listener).port == port
                addresses.remove("127.0.0.2")
                await asyncio.to_thread(wait_for, lambda: len(open_route(listener).addresses) == 1)
                with socket.socket() as caller:
                    assert caller.connect_ex(("127.0.0.2", port)) != 0
                await client.send("hello")
                assert await client.recv() == "hello"
                addresses[:] = ["127.0.0.3"]
                with pytest.raises(ConnectionClosed):
                    await client.recv()
                assert open_route(listener).addresses == ("127.0.0.3",)

        run(phone())


@only_linux
def test_all_addresses_move_when_the_port_is_taken_on_a_new_one(host: FakeHost) -> None:
    """All addresses have one port, and a connection stays open when that port changes."""
    addresses = ["127.0.0.1"]
    with running(host, addresses=lambda: list(addresses)) as listener, socket.socket() as other:

        async def phone() -> None:
            """Stay connected while the port changes."""
            async with dial(listener) as client:
                await prove(client)
                port = open_route(listener).port
                other.bind(("127.0.0.2", port))
                other.listen()
                addresses.append("127.0.0.2")
                await asyncio.to_thread(wait_for, lambda: len(open_route(listener).addresses) == 2)
                assert open_route(listener).port > port
                await client.send("hello")
                assert await client.recv() == "hello"

        run(phone())


def test_address_that_is_gone_is_left_out(host: FakeHost) -> None:
    """The system can still name an address that it no longer has."""
    with running(host, addresses=lambda: [LOOPBACK, "203.0.113.1"]) as listener:
        assert open_route(listener).addresses == (LOOPBACK,)


def test_listener_does_not_load_the_app() -> None:
    """The code of the port has no way to the local HTTP API."""
    code = "import sys, core.local.remote.local_listener; print([n for n in sys.modules if n.startswith('core.api')])"
    backend = Path(__file__).resolve().parents[3]
    done = subprocess.run([sys.executable, "-c", code], cwd=backend, capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"


class DirectPhone(FakePhone):
    """The scripted phone on the direct route, over real TLS and a real WebSocket."""

    client: ClientConnection

    async def dial(self, bridge: Bridge) -> DirectPhone:
        """Connect to the open port, prove the key and open a session.

        Args:
            bridge: The computer.

        Returns:
            This phone.
        """
        listener = await until(lambda: bridge._listener)
        await until(lambda: listener.route)
        self.client = await dial(listener)
        await prove(self.client, tls_key_hash=listener.route.tls_key_hash)
        self.outgoing: asyncio.Queue[str] = asyncio.Queue()
        self.sender = asyncio.create_task(self.send_all())
        handshake = base.PhoneHandshake(ec.generate_private_key(ec.SECP256R1()))
        self.push(handshake.answer(await self.text()))
        self.session = handshake.finish(await self.text())
        self.counter = self.sequence = 0
        await self.read()
        return self

    async def send_all(self) -> None:
        """Send the texts in their order."""
        with suppress(ConnectionClosed):
            while True:
                await self.client.send(await self.outgoing.get())

    def push(self, text: str) -> None:
        """Send a text over the direct connection.

        Args:
            text: The text.
        """
        self.outgoing.put_nowait(text)

    async def text(self) -> str:
        """Wait for the next text of the direct connection."""
        return await asyncio.wait_for(self.client.recv(decode=True), 10)

    async def closed_after(self, start: float) -> float:
        """Wait until the computer ends the connection.

        Args:
            start: The start on the monotonic clock.

        Returns:
            The seconds since the start.
        """
        await asyncio.wait_for(self.client.wait_closed(), 10)
        self.sender.cancel()
        return time.monotonic() - start


with_port = pytest.mark.parametrize("world", [on_loopback], indirect=True, ids=["port"])


def slow_check(computer: World) -> None:
    """Make the listener look at the host only when the bridge calls it.

    Args:
        computer: The computer.
    """
    slow = Timing(handshake=2.0, ping=5.0, check=30.0, check_when_off=0.05, addresses=30.0)
    computer.bridge._make_listener = partial(on_loopback, timing=slow)


async def paired_on_both(computer: World) -> tuple[FakePhone, DirectPhone]:
    """Pair a phone, and connect it on both routes.

    Args:
        computer: The computer.

    Returns:
        The phone on the server route and on the direct route.
    """
    relayed = await computer.phone()
    await computer.change(route=True)
    return relayed, await DirectPhone(computer.relay).dial(computer.bridge)


def is_open(port: int) -> bool:
    """Tell whether anything listens on a port of loopback.

    Args:
        port: The port.

    Returns:
        Whether a connection opens.
    """
    with socket.socket() as caller:
        return caller.connect_ex((LOOPBACK, port)) == 0


@with_port
async def test_phone_reads_the_route_and_uses_it(world: World) -> None:  # noqa: F811
    """The addresses need the switch, and the pin is the key that the phone then sees."""
    relayed = await world.phone()
    assert world.bridge.supported_groups == ["route"]
    assert (await relayed.ask("route.addresses"))["code"] == "not_allowed"
    assert world.bridge._listener is None
    await world.change(route=True)
    listener = await until(lambda: world.bridge._listener)
    await until(lambda: listener.route)
    answer = await relayed.ask("route.addresses")
    assert answer["code"] == "ok"
    assert answer["body"] == {
        "addresses": [{"host": LOOPBACK, "port": listener.route.port}],
        "certificate_pin": pairing.to_base64(listener.route.tls_key_hash),
    }
    phone = await DirectPhone(world.relay).dial(world.bridge)
    assert (await phone.ask("chats.list"))["code"] == "ok"
    # The server route goes on beside it.
    assert (await relayed.ask("chats.list"))["code"] == "ok"
    listener._addresses = list
    await until(lambda: listener.route is None)
    gone = await relayed.ask("route.addresses")
    assert (gone["code"], gone["reason"]) == ("failed", "no_address")


@with_port
@pytest.mark.parametrize("way", ["phone control", "group", "no phone", "sign-out", "app stops"])
async def test_port_closes_in_each_off_state(world: World, way: str) -> None:  # noqa: F811
    """The port is open only while phone control and the group are on, a phone is paired and the computer signed in."""
    _relayed, phone = await paired_on_both(world)
    listener = world.bridge._listener
    assert listener is not None
    port = open_route(listener).port
    assert await on_thread(is_open, port)
    start = time.monotonic()
    if way == "phone control":
        await world.change(enabled=False)
    elif way == "group":
        await world.change(route=False)
    elif way == "no phone":
        await desk_answers(world.app, f"/local/remote-control/phones/{phone.id}", method="DELETE")
    elif way == "sign-out":
        await on_thread(hosted_link.clear_link, world.engine, USER)
    else:
        await world.bridge.stop()
    assert await phone.closed_after(start) < 1
    await until(lambda: world.bridge._listener is None and not listener._thread.is_alive())
    assert not await on_thread(is_open, port)


@with_port
async def test_no_port_without_a_phone(world: World) -> None:  # noqa: F811
    """The switches alone open nothing."""
    await world.change(route=True)
    assert world.bridge._listener is None


@with_port
async def test_command_id_over_both_routes_runs_one_time(world: World) -> None:  # noqa: F811
    """The second route gets the first result, in both directions, also when both come at one time."""
    relayed, phone = await paired_on_both(world)
    routes: list[FakePhone] = [relayed, phone]
    run = world.bridge._commands["limits.read"]
    runs: list[str] = []

    async def counted(context: Any) -> Result:
        """Count each run of the handler."""
        runs.append(context.command.command_id)
        found = run(context)
        return await found if asyncio.iscoroutine(found) else found

    world.bridge._commands["limits.read"] = counted
    for number, (first, second) in enumerate((routes, routes[::-1]), 1):
        command_id = bytes([number]) * 16
        done = await first.ask("limits.read", command_id=command_id)
        again = await second.ask("limits.read", command_id=command_id)
        assert (done["code"], again["code"], again["repeated"]) == ("ok", "ok", True)
    asked = [route.command("limits.read", command_id=b"3" * 16) for route in routes]
    answers = [await route.result(command_id) for route, command_id in zip(routes, asked, strict=True)]
    assert sorted(answer["repeated"] for answer in answers) == [False, True] or "in_progress" in [
        answer["code"] for answer in answers
    ]
    assert (len(runs), len(set(runs))) == (3, 3)
    assert len(world.rows(RemoteControlCommandModel)) == 3


@with_port
async def test_command_that_needs_the_consent_runs_only_through_the_server(
    world: World,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The direct route refuses each marked type before the log and runs each other one. The server route runs all."""
    relayed, phone = await paired_on_both(world)
    runs: list[str] = []

    async def checked(_session: Any, command: Command, *_more: Any) -> Result:
        """Count the command in place of its limits and its handler."""
        runs.append(command.type)
        return Result(Code.NOT_FOUND)

    monkeypatch.setattr(world.bridge, "_checked", checked)
    places = {"chat": CHAT, "turn": "turn-1", "call": "call-1"}
    marked = [name for name, spec in COMMANDS.items() if spec.consent]
    assert marked
    # The types are mixed in the table, so each allowed one also shows that the session goes on after a refusal.
    for number, (name, spec) in enumerate(COMMANDS.items(), 1):
        command: dict[str, Any] = {"body": BODIES[name], "command_id": bytes([number]) * 16}
        command |= {place: places[place] for place in spec.ids}
        runs.clear()
        logged = len(world.rows(RemoteControlCommandModel))
        answer = await phone.ask(name, **command)
        head = (answer["code"], answer["reason"], answer["message"], answer["repeated"], answer["body"])
        if not spec.consent:
            assert (answer["code"], runs) == (("ok", []) if name == STATUS else ("not_found", [name]))
            continue
        assert head == ("server_needed", "consent", "", False, {})
        assert (runs, len(world.rows(RemoteControlCommandModel))) == ([], logged)
        first = await relayed.ask(name, **command)
        again = await relayed.ask(name, **command)
        assert (first["code"], first["repeated"], again["code"], again["repeated"]) == (
            "not_found",
            False,
            "not_found",
            True,
        )
        # Also a repeat of a command that ran gets no answer of the log here.
        assert (await phone.ask(name, **command))["code"] == "server_needed"
        assert (runs, len(world.rows(RemoteControlCommandModel))) == ([name], logged + 1)


@with_port
async def test_commands_with_the_consent_between_others_on_the_direct_route(
    world: World,  # noqa: F811
) -> None:
    """Commands that come at one time are judged one by one, and a new session of the phone changes nothing."""
    relayed, phone = await paired_on_both(world)
    body, command_id = {"client_turn_id": "t", "text": "one"}, b"c" * 16
    for _session in range(2):
        asked = [
            phone.command("limits.read"),
            phone.command("chats.send", body, command_id=command_id, chat=CHAT),
            phone.command("chats.list"),
        ]
        assert [(await phone.result(one))["code"] for one in asked] == ["ok", "server_needed", "ok"]
        phone.client.transport.abort()
        phone = await DirectPhone(world.relay).dial(world.bridge)
    question = {"command_id": pairing.to_base64(command_id)}
    assert (await phone.ask(STATUS, question))["body"] == {"state": "not_known"}
    assert (world.calls, world.messages()) == ([], [])
    sent = await relayed.ask("chats.send", body, command_id=command_id, chat=CHAT)
    assert (sent["code"], sent["repeated"]) == ("ok", False)
    await until(lambda: len(world.messages()) == 2 and not live_turns.running(CHAT))
    assert len(world.calls) == 1
    assert (await phone.ask(STATUS, question))["body"]["state"] == "done"


@with_port
async def test_removal_at_the_computer_works_without_internet(world: World) -> None:  # noqa: F811
    """The socket closes within one second, also in the middle of its handshake, and the phone cannot come back."""
    slow_check(world)
    _relayed, phone = await paired_on_both(world)
    listener = world.bridge._listener
    assert listener is not None
    other = vectors.make_phone(vectors.OTHER_KEY, vectors.COMMAND_KEY)
    second = FakePhone(world.relay, "Second phone", vectors.OTHER_KEY)
    assert second.id == other.phone_id
    world.pair(second)
    world.relay.is_down = True
    world.relay.frames_in.put_nowait(None)
    await until(lambda: world.bridge.connection != "online")
    # The bridge does not know the session of this one, so only the listener can end it.
    world.bridge._phones[phone.id].sessions.pop("direct")
    start = time.monotonic()
    status, _body = await desk_answers(world.app, f"/local/remote-control/phones/{phone.id}", method="DELETE")
    assert status == 200
    assert await phone.closed_after(start) < 1
    # The port stays open for the other phone.
    client = await dial(listener)
    await prove(client)
    await asyncio.wait_for(client.wait_closed(), 5)
    assert (client.close_code, world.bridge._listener) == (1006, listener)


@with_port
async def test_removal_on_the_web_closes_the_socket(world: World) -> None:  # noqa: F811
    """A list of the server that names the phone ends its direct connection within five seconds."""
    _relayed, phone = await paired_on_both(world)
    start = time.monotonic()
    world.relay.frames_in.put_nowait(RemovedPhones((phone.id,)))
    assert await phone.closed_after(start) < 5
    assert world.rows(RemoteControlPhoneModel) == []
    await until(lambda: world.relay.confirmed == [phone.id])


@with_port
@pytest.mark.parametrize("clock", ["monotonic", "time"])
async def test_old_list_of_removed_phones_stops_the_direct_route(
    world: World,  # noqa: F811
    clock: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After 24 hours on either clock the phone gets an answer, nothing runs, and the next list brings it back."""
    clocks = {"monotonic": time.monotonic, "time": time.time}
    monkeypatch.setattr(pairing, "time", SimpleNamespace(**clocks))
    _relayed, phone = await paired_on_both(world)
    assert (await phone.ask("chats.list"))["code"] == "ok"
    world.relay.is_down = True
    world.relay.frames_in.put_nowait(None)
    await until(lambda: world.bridge.connection != "online")
    late = {**clocks, clock: lambda: clocks[clock]() + bridge_module.REMOVED_LIST_SECONDS}
    monkeypatch.setattr(pairing, "time", SimpleNamespace(**late))
    # The session is as old as the list, so the phone opens a new one.
    phone.client.transport.abort()
    phone = await DirectPhone(world.relay).dial(world.bridge)
    body = {"client_turn_id": "t", "text": "late"}
    before = len(world.rows(RemoteControlCommandModel))
    for command, value, ids in (("chats.send", body, {"chat": CHAT}), ("chats.list", {}, {}), ("limits.read", {}, {})):
        answer = await phone.ask(command, value, command_id=command.encode().ljust(16), **ids)
        # The reason ``consent`` is for one command. Here the phone must leave the route.
        assert (answer["code"], answer["reason"], answer["body"]) == ("server_needed", "", {})
    assert (world.calls, len(world.rows(RemoteControlCommandModel))) == ([], before)
    world.relay.is_down = False
    # The session began with an old list, so the phone connects again.
    await phone.closed_after(0)
    phone = await DirectPhone(world.relay).dial(world.bridge)
    listed = await phone.ask("chats.list", command_id=b"chats.list".ljust(16))
    assert (listed["code"], listed["repeated"]) == ("ok", False)


@with_port
async def test_restart_without_the_server_runs_no_command(world: World) -> None:  # noqa: F811
    """The age of the list is not stored, so after a start the first list must come."""
    _relayed, phone = await paired_on_both(world)
    await world.bridge.stop()
    await phone.closed_after(0)
    world.relay.is_down = True
    second = Bridge(world.engine, world.store, world.relay, first_delay=0.01, make_listener=on_loopback)
    second.attach_agent(world.bridge._agent_routes())
    await second.start()
    world.bridge = second
    phone = await DirectPhone(world.relay).dial(second)
    assert (await phone.ask("chats.list"))["code"] == "server_needed"
    world.relay.is_down = False
    await phone.closed_after(0)
    phone = await DirectPhone(world.relay).dial(second)
    assert (await phone.ask("chats.list"))["code"] == "ok"
    await second.stop()


async def until_chat_event(phone: FakePhone) -> None:
    """Read until something of the followed chat is here.

    Args:
        phone: The phone.
    """
    while not any(event["type"] in ("chat.event", "chat.snapshot") for event in phone.events):
        await phone.read()


@with_port
async def test_old_list_stops_the_events_too(world: World) -> None:  # noqa: F811
    """From the first moment without a fresh list no event goes out, and the next list makes the phone connect again."""
    relayed, phone = await paired_on_both(world)
    for route in (relayed, phone):
        opened = (await route.ask("chats.open", chat=CHAT))["body"]
        await route.ask("chats.follow", {"log_id": opened["log_id"]}, chat=CHAT)
        await route.ask("chats.follow_list", {"after": "none"})
    window = world.desk(text="while the list is new")
    await window.task
    for route in (relayed, phone):
        await until_chat_event(route)
    # What was on its way before the list got old.
    await until(lambda: not live_turns.running(CHAT))
    for route in (relayed, phone):
        await route.ask("limits.read")
        await asyncio.sleep(0.2)
        await route.ask("limits.read")
        route.events.clear()
    world.bridge._list_deadline = None
    window = world.desk()
    await window.task
    await until_chat_event(relayed)
    world.bridge.emit(phone.id, [{"type": "list.removed", "event_id": "e", "chat_id": CHAT}])
    await world.change(session_approval=True)
    await relayed.event("limits.changed")
    assert (await phone.ask("limits.read"))["code"] == "server_needed"
    assert phone.events == []
    start = time.monotonic()
    world.relay.frames_in.put_nowait(RemovedPhones(()))
    assert await phone.closed_after(start) < 1
    phone = await DirectPhone(world.relay).dial(world.bridge)
    assert (await phone.ask("chats.list"))["code"] == "ok"


@with_port
async def test_new_session_with_an_old_list_shows_no_limits(world: World) -> None:  # noqa: F811
    """The first message has the lowest limits and no folder. After the next list a new session has the real ones."""
    await world.change(all_chats=True, max_mode="auto", session_approval=True)
    relayed, _phone = await paired_on_both(world)
    real = (await relayed.ask("limits.read"))["body"]
    world.bridge._list_deadline = None
    phone = await DirectPhone(world.relay).dial(world.bridge)
    shown = phone.ready["limits"]
    assert (shown["all_chats"], shown["folders"], shown["highest_mode"], shown["session_approval"]) == (
        False,
        [],
        "supervised",
        False,
    )
    assert {group["group"]: group["state"] for group in shown["groups"]}["route"] == "off"
    assert str(world.project.name) not in json.dumps(phone.ready)
    start = time.monotonic()
    world.relay.frames_in.put_nowait(RemovedPhones(()))
    assert await phone.closed_after(start) < 1
    phone = await DirectPhone(world.relay).dial(world.bridge)
    assert phone.ready["limits"] == real


@with_port
async def test_list_on_an_open_stream_renews_the_day(world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The list comes again on the same connection, also an empty one, and the 24 hours start again."""
    now = [0.0]
    clocks = SimpleNamespace(monotonic=lambda: time.monotonic() + now[0], time=lambda: time.time() + now[0])
    monkeypatch.setattr(pairing, "time", clocks)
    await paired_on_both(world)
    connections, first = world.relay.connections, world.bridge._list_deadline
    now[0] = 23 * 3600.0
    world.relay.frames_in.put_nowait(RemovedPhones(()))
    await until(lambda: world.bridge._list_deadline is not first)
    now[0] = 46 * 3600.0
    phone = await DirectPhone(world.relay).dial(world.bridge)
    assert (await phone.ask("chats.list"))["code"] == "ok"
    now[0] = 48 * 3600.0
    phone = await DirectPhone(world.relay).dial(world.bridge)
    assert (await phone.ask("chats.list"))["code"] == "server_needed"
    assert world.relay.connections == connections


@with_port
async def test_slow_phone_skips_output_and_stays(world: World) -> None:  # noqa: F811
    """A handler waits for a phone that does not read, so little waits here, and the phone goes on after a gap."""
    _relayed, phone = await paired_on_both(world)
    session = world.bridge._phones[phone.id].sessions["direct"]
    assert isinstance(session.link, bridge_module.DirectLink)
    connection = session.link._connection
    phone.client.transport.pause_reading()
    made, sent, most = 0, 0, 0
    is_done = asyncio.Event()

    async def produce() -> None:
        """Send the newest output each time when there is room, as a terminal does."""
        nonlocal sent, most
        while not is_done.is_set():
            await session.has_room()
            skipped, sent = made - sent, made
            data = {"terminal_id": "t", "shell_id": "s", "position": made, "data": "x" * 100_000, "skipped": skipped}
            session.push([{"type": "terminal.output", **data}])
            await asyncio.sleep(0.001)
            most = max(most, connection.unsent_bytes())

    producer = asyncio.create_task(produce())
    # Above the limit and still: until then the system takes more bytes, and the producer goes on.
    before = -1
    async with asyncio.timeout(20):
        while (now := connection.unsent_bytes()) <= bridge_module.DIRECT_ROOM_BYTES or now != before:
            before = now
            await asyncio.sleep(0.2)
    stopped = sent
    made += 1_000
    await asyncio.sleep(0.3)
    assert (session.is_open, sent) == (True, stopped)
    phone.client.transport.resume_reading()
    while not any(event.get("skipped") == 1_000 for event in phone.events):
        phone.events.clear()
        await phone.read()
    is_done.set()
    await producer
    assert most < 3 * bridge_module.DIRECT_ROOM_BYTES
    assert (await phone.ask("chats.list"))["code"] == "ok"


@with_port
async def test_largest_message_reaches_the_phone(world: World) -> None:  # noqa: F811
    """One answer can have 64 parts. A phone that reads gets all of it on this route."""
    _relayed, phone = await paired_on_both(world)
    size = 11 * 1024 * 1024
    world.bridge._commands["changes.diff"] = lambda _context: Result(Code.OK, {"diff": "x" * size, "truncated": False})
    answer = await phone.ask("changes.diff", {"path": "a"}, chat=CHAT)
    assert (answer["code"], len(answer["body"].get("diff", ""))) == ("ok", size)


@with_port
async def test_phone_that_walked_away_does_not_follow(world: World) -> None:  # noqa: F811
    """After the silence limit, a phone that sent no close frame gets push signals again and is not shown as connected."""
    world.bridge._make_listener = partial(on_loopback, timing=QUIET)
    phone = FakePhone(world.relay)
    world.pair(phone)
    await world.change(route=True)
    direct = await DirectPhone(world.relay).dial(world.bridge)
    opened = (await direct.ask("chats.open", chat=CHAT))["body"]
    await direct.ask("chats.follow", {"log_id": opened["log_id"]}, chat=CHAT)
    await asyncio.sleep(1)
    await world.bridge.send_signal("needs_you", CHAT, "here")
    assert world.relay.signals[-1]["skip_phone_ids"] == [phone.id]
    assert [row["conversation_id"] for row in world.bridge.connected()] == [CHAT]
    direct.client.transport.pause_reading()
    await until(lambda: not world.bridge.connected(), 3)
    await world.bridge.send_signal("needs_you", CHAT, "away")
    assert world.relay.signals[-1] == {"type": "needs_you", "chat_id": CHAT, "event_id": "away"}
    direct.sender.cancel()
    direct.client.transport.abort()
    back = await DirectPhone(world.relay).dial(world.bridge)
    assert (await back.ask("chats.list"))["code"] == "ok"


@with_port
async def test_old_list_wins_over_the_log(world: World) -> None:  # noqa: F811
    """With an old list a known command and a question for its state get no answer of the log on the direct route."""
    relayed, phone = await paired_on_both(world)
    body, command_id = {"client_turn_id": "t", "text": "one"}, b"k" * 16
    first = await relayed.ask("chats.send", body, command_id=command_id, chat=CHAT)
    await until(lambda: not live_turns.running(CHAT) and len(world.messages()) == 2)
    question = {"command_id": pairing.to_base64(command_id)}
    fresh, world.bridge._list_deadline = world.bridge._list_deadline, None
    before = [vars(row) for row in world.rows(RemoteControlCommandModel)]
    known = await phone.ask("chats.send", body, command_id=command_id, chat=CHAT)
    status = await phone.ask("command.status", question)
    for answer in (known, status):
        assert (answer["code"], answer["repeated"], answer["body"]) == ("server_needed", False, {})
    after = [vars(row) for row in world.rows(RemoteControlCommandModel)]
    assert [row["result"] for row in after] == [row["result"] for row in before] == ["ok"]
    # The server route knows the truth, and the direct one too after the next list.
    world.bridge._list_deadline = fresh
    again = await relayed.ask("chats.send", body, command_id=command_id, chat=CHAT)
    assert (again["code"], again["repeated"], again["body"]) == ("ok", True, first["body"])
    for route in (relayed, phone):
        assert (await route.ask("command.status", question))["body"]["state"] == "done"
    assert len(world.calls) == 1


@with_port
async def test_push_goes_to_a_direct_phone_that_gets_no_events(world: World) -> None:  # noqa: F811
    """A phone on the direct route follows the chat only while events go out there."""
    phone = FakePhone(world.relay)
    world.pair(phone)
    await world.change(route=True)
    direct = await DirectPhone(world.relay).dial(world.bridge)
    opened = (await direct.ask("chats.open", chat=CHAT))["body"]
    await direct.ask("chats.follow", {"log_id": opened["log_id"]}, chat=CHAT)
    await world.bridge.send_signal("done", CHAT, "follows")
    assert world.relay.signals[-1]["skip_phone_ids"] == [phone.id]
    assert [row["conversation_id"] for row in world.bridge.connected()] == [CHAT]
    world.bridge._list_deadline = None
    await world.bridge.send_signal("done", CHAT, "old")
    assert "skip_phone_ids" not in world.relay.signals[-1]
    # The desk still shows the phone, but not that it sees the chat.
    assert [(row["phone_id"], row["conversation_id"]) for row in world.bridge.connected()] == [(phone.id, None)]


@with_port
async def test_hidden_chat_leaves_both_routes(world: World) -> None:  # noqa: F811
    """A phone that follows a chat on two routes hears on each one that the chat is gone, and gets no later event."""
    relayed, phone = await paired_on_both(world)
    for route in (relayed, phone):
        opened = (await route.ask("chats.open", chat=CHAT))["body"]
        await route.ask("chats.follow", {"log_id": opened["log_id"]}, chat=CHAT)
    status, _body = await desk_answers(world.app, f"/local/remote-control/chats/{CHAT}", {"on": False}, "PUT")
    assert status == 200
    for route in (relayed, phone):
        assert (await route.event("chat.removed"))["chat_id"] == CHAT
    await world.desk().task
    for route in (relayed, phone):
        assert (await route.ask("chats.open", chat=CHAT))["code"] in ("not_allowed", "not_found")
        assert not [event for event in route.events if event["type"].startswith("chat.")]


@with_port
async def test_queue_of_one_route_is_on_the_other(world: World) -> None:  # noqa: F811
    """A text that waits is in the queue of the chat, and not of the route that brought it."""
    relayed, phone = await paired_on_both(world)
    routes: list[FakePhone] = [relayed, phone]
    for watcher in routes[::-1]:
        release = asyncio.Event()
        world.script = holding(release)
        window = world.desk()
        await world.turn()
        opened = (await watcher.ask("chats.open", chat=CHAT))["body"]
        await watcher.ask("chats.follow", {"log_id": opened["log_id"], "after": opened["last_event_id"]}, chat=CHAT)
        body = {"client_turn_id": f"q-{watcher is phone}", "text": "waits"}
        queued = (await relayed.ask("chats.queue", body, chat=CHAT))["body"]["queued_message_id"]
        shown = (await watcher.event("chat.queue"))["queue"]["messages"]
        assert [message["queued_message_id"] for message in shown] == [queued]
        taken = await watcher.ask("chats.take_back", {"queued_message_id": queued}, chat=CHAT)
        assert taken["code"] == "ok"
        release.set()
        await window.task
        await until(lambda: not live_turns.running(CHAT))
        for route in routes:
            await route.ask("limits.read")
            route.events.clear()


@with_port
async def test_slow_direct_phone_gets_a_snapshot(world: World) -> None:  # noqa: F811
    """A phone that is far behind on the direct route gets the state of now, and its connection stays."""
    _relayed, phone = await paired_on_both(world)
    opened = (await phone.ask("chats.open", chat=CHAT))["body"]
    follow = {"log_id": opened["log_id"], "after": opened["last_event_id"]}
    await phone.ask("chats.follow", follow, chat=CHAT)
    session = world.bridge._phones[phone.id].sessions["direct"]
    assert isinstance(session.link, bridge_module.DirectLink)
    connection = session.link._connection
    phone.client.transport.pause_reading()
    output = {"terminal_id": "t", "shell_id": "s", "position": 0, "data": "x" * 1_000_000, "skipped": 0}
    while connection.unsent_bytes() <= bridge_module.DIRECT_ROOM_BYTES:
        session.push([{"type": "terminal.output", **output}])
        await until(lambda: not session._pushed)
        await asyncio.sleep(0.05)
    feed = world.bridge._topics.chat_feed(CHAT)
    for number in range(600):
        feed.add({"type": "chat.event", "chat_id": CHAT, "data": json.dumps({"number": number})})
    session.wake()
    await asyncio.sleep(0.2)
    phone.client.transport.resume_reading()
    snapshot = (await phone.event("chat.snapshot"))["snapshot"]
    assert snapshot["last_event_id"] == feed.event_id()
    assert not [event for event in phone.events if event["type"] == "chat.event"]
    assert session.is_open
