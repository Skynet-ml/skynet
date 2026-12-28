"""Let a paired phone connect straight to this computer over a private network.

The listener is a TLS WebSocket with one path. It has its own thread, event
loop and sockets, and no code here imports the FastAPI app, so nothing of the
local HTTP API is behind this port. A caller must sign a fresh challenge with
the device key of a paired phone before any message goes to the host. Every
refusal looks the same from outside: the connection ends with no answer.

:class:`DirectHost` is all that the listener knows about the rest of the app.
``contracts/remote-control/README.md``, "Direct connection", holds the
protocol and the threats. The encrypted session starts after this step.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import errno
import hashlib
import logging
import re
import secrets
import socket
import ssl
import tempfile
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_der_private_key,
)
from cryptography.x509.oid import NameOID
from websockets.frames import Frame, Opcode
from websockets.protocol import Protocol as WebSocketProtocol
from websockets.protocol import Side
from websockets.utils import accept_key

from ...platform_compat import IS_WINDOWS
from ...remote_control.pairing import (
    SIGNATURE_BYTES,
    PairedPhone,
    RemoteControlError,
    canonical,
    decode_wire,
    encode_wire,
    public_key_bytes,
    read_device_id,
    read_exact,
    to_base64,
    verify_signature,
)
from ...remote_control.protocol import MAX_PARTS
from ...remote_control.session import MAX_MESSAGE_WIRE_BYTES
from .network_addresses import current_addresses, is_private_caller

logger = logging.getLogger(__name__)

PATH = "/direct"
# Below the ports that macOS, Windows and Linux give to outgoing connections.
FIRST_PORT = 28417
PORT_COUNT = 20
CHALLENGE_BYTES = 32
MAX_ANSWER_BYTES = 4 * 1024
MAX_HEAD_BYTES = 4 * 1024
MAX_HEADERS = 20
MAX_UNAUTHENTICATED = 10
TRIES_PER_MINUTE = 5
MAX_TRACKED_ADDRESSES = 1024
# The largest answer has 64 parts, which is 16 MB, and 4 MB can wait before it. A phone that reads slower loses the
# connection.
MAX_UNSENT_BYTES = (MAX_PARTS + 16) * MAX_MESSAGE_WIRE_BYTES
# Before the proof, a caller gets only the answer to its request, the challenge and pongs.
MAX_UNSENT_BEFORE_PROOF = 16 * 1024
_READ_BYTES = 64 * 1024
_GOODBYE_SECONDS = 1.0
# The clock of Windows moves in steps of about 16 ms.
_CLOCK_STEP_SECONDS = 0.02

# One class for the whole value: with own groups for the spaces, a long line of spaces would stop the process for minutes.
_HEADER = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]+):([\x20-\x7e\t]*)")
# The library writes messages to its log at the debug level, so this logger never passes anything on.
_SILENT_LOGGER = logging.Logger("remote-direct-frames", logging.CRITICAL + 1)
# A caller that nobody knows can cause each of these at any time, so they are not errors of this computer.
_CALLER_ERRORS = (OSError, EOFError, ValueError, asyncio.LimitOverrunError, RemoteControlError)


@dataclass(frozen=True)
class Timing:
    """The time limits in seconds. Tests make them short."""

    # TLS, the WebSocket request and the signed answer together.
    handshake: float = 5.0
    # A phone that is silent gets a ping each time after this.
    ping: float = 10.0
    # A phone that is silent for this time is gone, also with no close frame. The contract has the same time for the
    # phone.
    silence: float = 30.0
    # How often the listener asks the host again if nobody calls ``refresh``.
    check: float = 0.5
    check_when_off: float = 5.0
    addresses: float = 5.0


@dataclass(frozen=True)
class DirectRoute:
    """Where a phone finds the listener now, and the TLS key that it must see there."""

    addresses: tuple[str, ...]
    port: int
    tls_key_hash: bytes


class DirectHost(Protocol):
    """What the listener needs from the app.

    The listener calls ``is_allowed``, ``paired_phones`` and ``computer_id`` in
    its event loop, also before each message. They must answer from memory. An
    error in ``is_allowed`` counts as "no".
    """

    def is_allowed(self) -> bool:
        """Tell if a direct connection may exist now.

        Returns:
            ``True`` only when phone control and the group ``route`` are on, a
            phone is paired and the computer is signed in.
        """
        ...

    def paired_phones(self) -> Iterable[PairedPhone]:
        """Return the phones that are paired now, without the removed ones."""
        ...

    def computer_id(self) -> str:
        """Return the id of this computer."""
        ...

    def load_tls_key(self) -> bytes | None:
        """Read the private TLS key (PKCS 8, DER) from the encrypted vault. Runs in a worker thread.

        Returns:
            The key, or ``None`` when there is none yet.
        """
        ...

    def store_tls_key(self, key: bytes) -> None:
        """Save a new private TLS key in the encrypted vault. Runs in a worker thread.

        Args:
            key: The key (PKCS 8, DER), not encrypted.
        """
        ...

    async def serve(self, connection: DirectConnection) -> None:
        """Talk to a phone that proved its key. The connection ends when this returns.

        It runs in the event loop of the listener, so it must not block. It
        must wait in ``receive`` most of the time, because that also answers
        pings and sees the end of the connection.

        Args:
            connection: The connection.
        """
        ...


def answer_bytes(challenge: bytes, computer_id: str, phone_id: str, tls_key_hash: bytes) -> bytes:
    """Build the bytes that the phone signs with its device key.

    Args:
        challenge: The 32 random bytes of this connection.
        computer_id: The id of this computer.
        phone_id: The id of the phone.
        tls_key_hash: SHA-256 of the public TLS key that the phone sees.

    Returns:
        The canonical bytes.
    """
    return canonical("skynet-remote/direct/answer", challenge, computer_id, phone_id, tls_key_hash)


def verify_answer(
    text: str, challenge: bytes, computer_id: str, tls_key_hash: bytes, phones: Iterable[PairedPhone]
) -> PairedPhone:
    """Check the answer to a challenge.

    An unknown phone costs the same signature check as a known one, so the
    time does not tell which phones are paired.

    Args:
        text: The JSON text from the caller.
        challenge: The challenge of this connection.
        computer_id: The id of this computer.
        tls_key_hash: SHA-256 of the public TLS key.
        phones: The phones that are paired now.

    Returns:
        The phone that signed.

    Raises:
        RemoteControlError: The code says why. The caller must not learn it.
    """
    answer = decode_wire(
        text,
        "direct.answer",
        {"phone_id": read_device_id, "signature": read_exact(SIGNATURE_BYTES)},
        MAX_ANSWER_BYTES,
    )
    phone = _find(phones, answer["phone_id"])
    signed = answer_bytes(challenge, computer_id, answer["phone_id"], tls_key_hash)
    verify_signature(_NOBODY if phone is None else phone.device_key, answer["signature"], signed)
    if phone is None:
        raise RemoteControlError("bad_signature")
    return phone


# A public key whose private key no longer exists.
_NOBODY = public_key_bytes(ec.generate_private_key(ec.SECP256R1()))


def _find(phones: Iterable[PairedPhone], phone_id: str) -> PairedPhone | None:
    """Find a phone by its id, which is a hash of its keys.

    Args:
        phones: The paired phones.
        phone_id: The id.

    Returns:
        The phone, or ``None``.
    """
    return next((phone for phone in phones if phone.phone_id == phone_id), None)


def new_tls_key() -> bytes:
    """Make the TLS key of this computer.

    Returns:
        A P-256 private key (PKCS 8, DER), not encrypted.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())


def make_tls(key_der: bytes) -> tuple[ssl.SSLContext, bytes]:
    """Make the TLS settings and the hash that the phone compares.

    Python reads a TLS key only from a file. So the key goes into the file
    encrypted, with a random password that is never written. The folder is
    private and goes away at once. If the app stops in the middle, the file
    that stays is useless.

    Args:
        key_der: The key from :func:`new_tls_key`.

    Returns:
        The TLS context, and SHA-256 of the SubjectPublicKeyInfo.

    Raises:
        ValueError: When the bytes are not a private key.
        TypeError: When it is another kind of key.
    """
    key = load_der_private_key(key_der, None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise TypeError("The TLS key is not a P-256 key")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    # No tickets: each connection proves the TLS key again.
    context.num_tickets = 0
    password = secrets.token_hex(32).encode()
    with tempfile.TemporaryDirectory(prefix="tls-") as folder:
        path = Path(folder) / "tls"
        path.write_bytes(
            _certificate(key) + key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(password))
        )
        context.load_cert_chain(path, password=password)
    public_key = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return context, hashlib.sha256(public_key).digest()


def _certificate(key: ec.EllipticCurvePrivateKey) -> bytes:
    """Make a certificate that is the same on every computer, but for the key.

    The phone compares only the key. So the name, the dates and the serial
    number are fixed, and tell nothing about this computer or its age.

    Args:
        key: The TLS key.

    Returns:
        The certificate (PEM).
    """
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(datetime(2020, 1, 1, tzinfo=UTC))
        .not_valid_after(datetime(2099, 12, 31, tzinfo=UTC))
        .sign(key, hashes.SHA256())
        .public_bytes(Encoding.PEM)
    )


def accept_upgrade(head: bytes, host: str) -> bytes:
    """Check the only HTTP request that the listener knows, and make the answer to it.

    A web page always sends ``Origin``. A page behind a changed DNS name sends
    that name as ``Host``. Both are refused, so a browser cannot use the port.

    Args:
        head: The request up to and with the empty line.
        host: The address and port that the caller connected to.

    Returns:
        The answer. It has no name, version or date.

    Raises:
        ValueError: When anything is different. The caller must not learn why.
    """
    first, *lines = head.decode("ascii").removesuffix("\r\n\r\n").split("\r\n")
    if first != f"GET {PATH} HTTP/1.1" or len(lines) > MAX_HEADERS:
        raise ValueError("Not the WebSocket request")
    headers: dict[str, str] = {}
    for line in lines:
        match = _HEADER.fullmatch(line)
        if match is None or match[1].lower() in headers:
            raise ValueError("A bad header or the same header twice")
        headers[match[1].lower()] = match[2].strip(" \t")
    key = headers.get("sec-websocket-key", "")
    if (
        "origin" in headers
        or headers.get("host") != host
        or headers.get("upgrade", "").lower() != "websocket"
        or "upgrade" not in [part.strip(" \t") for part in headers.get("connection", "").lower().split(",")]
        or headers.get("sec-websocket-version") != "13"
        or not _is_websocket_key(key)
    ):
        raise ValueError("Not the WebSocket request")
    # The caller can offer compression. No Sec-WebSocket-Extensions in the answer means "no".
    return (
        "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n"
    ).encode("ascii")


def _is_websocket_key(text: str) -> bool:
    """Tell if a ``Sec-WebSocket-Key`` has 16 bytes in base64.

    Args:
        text: The header value.

    Returns:
        ``True`` for a correct key.
    """
    try:
        return len(base64.b64decode(text, validate=True)) == 16
    except binascii.Error:
        return False


class TryLimiter:
    """Count the tries of each address in the last minute, in a table that cannot grow without end."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Start with an empty table.

        Args:
            clock: Gives the time in seconds.
        """
        self._clock = clock
        self._tries: OrderedDict[str, list[float]] = OrderedDict()

    def __len__(self) -> int:
        """Return the number of addresses in the table."""
        return len(self._tries)

    def take(self, address: str) -> bool:
        """Count one try. A refused try does not count, so the wait never gets longer.

        Args:
            address: The address of the caller.

        Returns:
            ``False`` when the address must wait.
        """
        now = self._clock()
        tries = [moment for moment in self._tries.pop(address, ()) if now - moment < 60]
        is_allowed = len(tries) < TRIES_PER_MINUTE
        if is_allowed:
            tries.append(now)
        self._tries[address] = tries
        if len(self._tries) > MAX_TRACKED_ADDRESSES:
            self._tries.popitem(last=False)
        return is_allowed

    def give_back(self, address: str) -> None:
        """Forget one try, because a paired phone made it.

        Args:
            address: The address of the phone.
        """
        if self._tries.get(address):
            self._tries[address].pop()


class DirectConnection:
    """One WebSocket. ``send`` and ``close`` work from any thread."""

    phone: PairedPhone

    def __init__(self, transport: asyncio.Transport, reader: asyncio.StreamReader, timing: Timing) -> None:
        """Wrap a connection after the WebSocket request.

        Args:
            transport: The TLS transport.
            reader: Gets the bytes from the transport.
            timing: How long the caller may be silent.
        """
        self.local_address: str = transport.get_extra_info("sockname")[0]
        self._loop = asyncio.get_running_loop()
        self._transport = transport
        self._reader = reader
        self._timing = timing
        # When the caller was last heard, on the monotonic clock and on the wall clock.
        self._heard = time.monotonic(), time.time()
        self._is_allowed: Callable[[], bool] = lambda: True
        self._frames: deque[Frame] = deque()
        self._message = bytearray()
        self._is_closed = False
        # Texts that other threads gave to the event loop, and that it did not take yet.
        self._waiting_bytes = 0
        self._max_unsent = MAX_UNSENT_BEFORE_PROOF
        self._lock = threading.Lock()
        self._protocol = WebSocketProtocol(Side.SERVER, max_size=MAX_ANSWER_BYTES, logger=_SILENT_LOGGER)

    def send(self, text: str) -> None:
        """Send one message, in the order of the calls. After the end this does nothing.

        Args:
            text: The JSON text.
        """
        with self._lock:
            self._waiting_bytes += len(text)
        _post(self._loop, self._send, text)

    def unsent_bytes(self) -> int:
        """Return how much the phone did not take yet, from any thread.

        Returns:
            The bytes that wait here. The system holds some more. 0 after the end.
        """
        if self._is_closed:
            return 0
        return self._waiting_bytes + self._transport.get_write_buffer_size()

    def close(self) -> None:
        """End the connection at once. What the phone did not get yet is lost."""
        _post(self._loop, self.abort)

    async def receive(self) -> str | None:
        """Wait for the next message, and answer pings in the meantime.

        Returns:
            The text, or ``None`` when the connection is over. After a removal
            of the phone, a message that is already here is not returned.
        """
        while not self._is_closed:
            try:
                text = self._next_message()
            except ValueError:
                break
            if text is not None:
                if not self._is_allowed():
                    break
                return text
            try:
                async with asyncio.timeout(min(self._timing.ping, self._timing.silence - self._quiet_seconds())):
                    data = await self._reader.read(_READ_BYTES)
            except TimeoutError:
                # A timer can end a moment early, and then the next one would have no time left.
                if self._quiet_seconds() >= self._timing.silence - _CLOCK_STEP_SECONDS:
                    break
                self._protocol.send_ping(b"")
                self._flush()
                continue
            except OSError:
                break
            if not data:
                break
            self._heard = time.monotonic(), time.time()
            self._protocol.receive_data(data)
            if self._protocol.parser_exc is not None:
                # The library wants to send a close frame with the reason. The caller gets nothing.
                break
            self._flush()
            self._frames.extend(event for event in self._protocol.events_received() if isinstance(event, Frame))
        self.abort()
        return None

    def _quiet_seconds(self) -> float:
        """Return how long the caller was silent. The monotonic clock can stop while the computer sleeps.

        Returns:
            The seconds on the clock that shows more.
        """
        monotonic, wall = self._heard
        return max(time.monotonic() - monotonic, time.time() - wall)

    def admit(self, phone: PairedPhone, is_allowed: Callable[[], bool]) -> None:
        """Give the connection to a phone that proved its key, with the larger limits.

        Args:
            phone: The phone.
            is_allowed: The listener asks this before it gives each message to the host.
        """
        self.phone = phone
        self._is_allowed = is_allowed
        self._protocol.max_message_size = MAX_MESSAGE_WIRE_BYTES
        self._max_unsent = MAX_UNSENT_BYTES

    def abort(self) -> None:
        """End the connection at once. Only for the event loop of the listener."""
        self._is_closed = True
        self._transport.abort()

    def finish(self) -> None:
        """Send what waits and a close frame, then end. Only for the event loop of the listener."""
        if not self._is_closed:
            self._protocol.send_close(1000)
            self._flush()
            self._is_closed = True
            self._transport.close()

    def _next_message(self) -> str | None:
        """Take frames until a message is complete.

        Returns:
            The text, or ``None`` when more bytes are necessary.

        Raises:
            ValueError: For a binary message, bad UTF-8 or a close frame.
        """
        while self._frames:
            frame = self._frames.popleft()
            if frame.opcode in (Opcode.BINARY, Opcode.CLOSE):
                raise ValueError("The connection is over")
            if frame.opcode in (Opcode.TEXT, Opcode.CONT):
                self._message += frame.data
                if frame.fin:
                    raw, self._message = self._message, bytearray()
                    return raw.decode()
        return None

    def _send(self, text: str) -> None:
        """Send one message in the event loop.

        Args:
            text: The JSON text.
        """
        with self._lock:
            self._waiting_bytes -= len(text)
        if not self._is_closed:
            self._protocol.send_text(text.encode())
            self._flush()

    def _flush(self) -> None:
        """Give the frames of the library to the transport. End a connection that does not read them."""
        self._transport.write(b"".join(self._protocol.data_to_send()))
        if self._transport.get_write_buffer_size() > self._max_unsent:
            self.abort()


def _post(loop: asyncio.AbstractEventLoop, callback: Callable[..., object], *arguments: object) -> None:
    """Run a function in the event loop of the listener, from any thread.

    Args:
        loop: The event loop.
        callback: The function.
        *arguments: Its arguments.
    """
    # The loop is closed after ``stop``. All connections are over then.
    with suppress(RuntimeError):
        loop.call_soon_threadsafe(callback, *arguments)


class LocalListener:
    """The port for paired phones. It is open only while the host allows it.

    All methods work from any thread. All state belongs to the event loop of
    the listener, so a check and the step after it cannot be split by a
    removal.
    """

    def __init__(
        self,
        host: DirectHost,
        *,
        addresses: Callable[[], Collection[str]] = current_addresses,
        first_port: int = FIRST_PORT,
        timing: Timing = Timing(),
        clock: Callable[[], float] = time.monotonic,
        is_caller_allowed: Callable[[str, str], bool] = is_private_caller,
    ) -> None:
        """Prepare the listener. No port opens before :meth:`start`.

        Args:
            host: The rest of the app.
            addresses: Gives the addresses to listen on. Tests give loopback here.
            first_port: The port to try first.
            timing: The time limits.
            clock: The clock of the limit for tries.
            is_caller_allowed: Tells if the address of a caller is private. Tests allow loopback here.
        """
        self._host = host
        self._addresses = addresses
        self._ports = range(first_port, first_port + PORT_COUNT)
        self._timing = timing
        self._is_caller_allowed = is_caller_allowed
        self._tries = TryLimiter(clock)
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._run()), name="remote-direct", daemon=True)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        self._tls: tuple[ssl.SSLContext, bytes] | None = None
        self._listening: dict[str, tuple[socket.socket, asyncio.Task[None]]] = {}
        self._port = 0
        self._next_address_check = 0.0
        self._unauthenticated: set[asyncio.Task[None]] = set()
        self._connections: dict[str, DirectConnection] = {}
        self._route: DirectRoute | None = None

    @property
    def route(self) -> DirectRoute | None:
        """Return where a phone can connect now, or ``None`` when no port is open."""
        return self._route

    def start(self) -> None:
        """Start the thread. The port opens when the host allows it. Call this one time."""
        self._thread.start()

    def stop(self) -> None:
        """Close the port and all connections, and end the thread."""
        self._stopping.set()
        self.refresh()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=5)

    def refresh(self) -> None:
        """Ask the host again now, and close the connection of each removed phone. Call this after each change."""
        if self._loop is not None:
            _post(self._loop, self._wake.set)

    def _abort_phone(self, phone_id: str) -> None:
        """Close the connection of a phone, if it has one.

        Args:
            phone_id: The phone.
        """
        connection = self._connections.pop(phone_id, None)
        if connection is not None:
            connection.abort()

    async def _run(self) -> None:
        """Follow the host and the addresses until :meth:`stop`."""
        self._loop = asyncio.get_running_loop()
        try:
            while not self._stopping.is_set():
                self._wake.clear()
                try:
                    await self._check()
                except Exception:
                    logger.exception("The direct connection for phones has an error and is off")
                    await self._close_all()
                is_on = self._listening or self._connections
                with suppress(TimeoutError):
                    async with asyncio.timeout(self._timing.check if is_on else self._timing.check_when_off):
                        await self._wake.wait()
        finally:
            await self._close_all()

    async def _check(self) -> None:
        """Compare the port and the connections with what the host allows now."""
        if not self._is_allowed():
            await self._close_all()
            return
        for phone_id in list(self._connections):
            if _find(self._host.paired_phones(), phone_id) is None:
                self._abort_phone(phone_id)
        now = asyncio.get_running_loop().time()
        if self._listening and now < self._next_address_check:
            return
        self._next_address_check = now + self._timing.addresses
        tls = self._tls or await asyncio.to_thread(self._load_tls)
        wanted = frozenset(await asyncio.to_thread(self._addresses))
        # The answer can change while the threads work.
        if self._is_allowed():
            self._tls = tls
            await self._follow(wanted, tls[1])
        else:
            self._wake.set()

    def _is_allowed(self) -> bool:
        """Ask the host. An error means "no".

        Returns:
            ``True`` when a direct connection may exist now.
        """
        try:
            return not self._stopping.is_set() and self._host.is_allowed()
        except Exception:
            logger.exception("The check of the direct connection failed")
            return False

    def _load_tls(self) -> tuple[ssl.SSLContext, bytes]:
        """Read the TLS key from the vault, or make it the first time.

        Returns:
            The TLS context and the hash of the public key.
        """
        key = self._host.load_tls_key()
        if key is None:
            key = new_tls_key()
            self._host.store_tls_key(key)
        return make_tls(key)

    async def _close_all(self) -> None:
        """Close the port and each connection."""
        self._route = None
        self._tls = None
        for phone_id in list(self._connections):
            self._abort_phone(phone_id)
        for task in self._unauthenticated:
            task.cancel()
        await self._stop_listening(list(self._listening))

    async def _stop_listening(self, addresses: Iterable[str]) -> None:
        """Close some listening sockets. Connections that are open stay open.

        Args:
            addresses: Addresses that the listener uses now.
        """
        closed = [self._listening.pop(address) for address in addresses]
        for _, task in closed:
            task.cancel()
        # The loop must forget each socket before its number can belong to a new one.
        await asyncio.gather(*(task for _, task in closed), return_exceptions=True)
        for listening, _ in closed:
            listening.close()

    async def _follow(self, wanted: frozenset[str], tls_key_hash: bytes) -> None:
        """Listen on exactly the wanted addresses.

        Args:
            wanted: The addresses of this computer that a phone may use now.
            tls_key_hash: The hash for the route.
        """
        await self._stop_listening(self._listening.keys() - wanted)
        for phone_id, connection in list(self._connections.items()):
            if connection.local_address not in wanted:
                self._abort_phone(phone_id)
        if self._listening.keys() != wanted:
            await self._listen(wanted)
        addresses = tuple(sorted(self._listening))
        self._route = DirectRoute(addresses, self._port, tls_key_hash) if addresses else None

    async def _listen(self, wanted: frozenset[str]) -> None:
        """Open the missing addresses, on the present port if it is free on all of them.

        Args:
            wanted: All addresses to listen on.
        """
        if self._listening:
            opened = _open_sockets(wanted - self._listening.keys(), self._port)
            if opened is not None:
                self._accept_on(opened)
                return
        for port in self._ports:
            if self._listening and port == self._port:
                continue
            opened = _open_sockets(wanted, port)
            if opened is not None:
                await self._stop_listening(list(self._listening))
                self._port = port
                self._accept_on(opened)
                return
        logger.warning("No free port for the direct connection of phones")

    def _accept_on(self, opened: dict[str, socket.socket]) -> None:
        """Start to accept callers on new sockets.

        Args:
            opened: The sockets by address.
        """
        for address, listening in opened.items():
            self._listening[address] = listening, asyncio.create_task(self._accept(listening))

    async def _accept(self, listening: socket.socket) -> None:
        """Take callers from one socket, and drop those above the limits before TLS.

        Args:
            listening: The socket.
        """
        loop = asyncio.get_running_loop()
        reached = listening.getsockname()[0]
        while True:
            try:
                caller, peer = await loop.sock_accept(listening)
            except OSError:
                # For example too many open files. A new try with no wait would use a full CPU.
                await asyncio.sleep(0.1)
                continue
            if (
                not self._is_caller_allowed(peer[0], reached)
                or len(self._unauthenticated) >= MAX_UNAUTHENTICATED
                or not self._tries.take(peer[0])
            ):
                caller.close()
                continue
            task = asyncio.create_task(self._handle(caller, peer[0]))
            self._unauthenticated.add(task)
            task.add_done_callback(self._unauthenticated.discard)

    async def _handle(self, caller: socket.socket, address: str) -> None:
        """Prove who the caller is, then give the connection to the host.

        Args:
            caller: The new socket.
            address: The address of the caller.
        """
        try:
            async with asyncio.timeout(self._timing.handshake):
                connection, phone = await self._authenticate(caller)
        except _CALLER_ERRORS:
            return
        # No ``await`` between the check of the phone and here, so a removal cannot come between.
        phone_id = phone.phone_id
        connection.admit(phone, lambda: self._is_allowed() and _find(self._host.paired_phones(), phone_id) is not None)
        self._tries.give_back(address)
        # A phone that changed its network does not end its old connection.
        self._abort_phone(phone_id)
        self._connections[phone_id] = connection
        task = asyncio.current_task()
        if task is not None:
            self._unauthenticated.discard(task)
        try:
            await self._host.serve(connection)
        except Exception:
            logger.exception("A direct connection of a phone ended with an error")
        finally:
            connection.finish()
            if self._connections.get(phone_id) is connection:
                del self._connections[phone_id]

    async def _authenticate(self, caller: socket.socket) -> tuple[DirectConnection, PairedPhone]:
        """Do TLS, the WebSocket request and the challenge.

        Args:
            caller: The new socket.

        Returns:
            The connection and the phone that signed.

        Raises:
            RemoteControlError: For a wrong answer. Other errors of a caller are in ``_CALLER_ERRORS``.
        """
        reader = asyncio.StreamReader(limit=MAX_HEAD_BYTES)
        transport: asyncio.Transport | None = None
        try:
            if self._tls is None:
                raise RemoteControlError("closed")
            context, tls_key_hash = self._tls
            address, port = caller.getsockname()
            transport, _ = await asyncio.get_running_loop().connect_accepted_socket(
                lambda: asyncio.StreamReaderProtocol(reader),
                caller,
                ssl=context,
                ssl_shutdown_timeout=_GOODBYE_SECONDS,
            )
            head = await reader.readuntil(b"\r\n\r\n")
            transport.write(accept_upgrade(head, f"{address}:{port}"))
            connection = DirectConnection(transport, reader, self._timing)
            challenge = secrets.token_bytes(CHALLENGE_BYTES)
            connection.send(encode_wire("direct.challenge", {"challenge": to_base64(challenge)}))
            text = await connection.receive()
            if text is None or not self._is_allowed():
                raise RemoteControlError("closed")
            phones = self._host.paired_phones()
            return connection, verify_answer(text, challenge, self._host.computer_id(), tls_key_hash, phones)
        except BaseException:
            if transport is not None:
                transport.abort()
            else:
                # The event loop can still use the number of this socket, so the loop must close it.
                with suppress(OSError):
                    caller.shutdown(socket.SHUT_RDWR)
            raise


def _open_sockets(addresses: Iterable[str], port: int) -> dict[str, socket.socket] | None:
    """Listen on one port of each address.

    Args:
        addresses: The addresses.
        port: The port.

    Returns:
        The sockets by address, without an address that this computer no longer
        has. ``None`` when the port is taken on one of them.
    """
    opened: dict[str, socket.socket] = {}
    for address in addresses:
        listening = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if IS_WINDOWS:
                # SO_REUSEADDR on Windows would let another program take the port over.
                listening.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                listening.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listening.setblocking(False)
            listening.bind((address, port))
            listening.listen(MAX_UNAUTHENTICATED)
        except OSError as error:
            listening.close()
            # Windows gives EACCES for a port that it keeps for itself.
            if error.errno in (errno.EADDRINUSE, errno.EACCES):
                for other in opened.values():
                    other.close()
                return None
            continue
        opened[address] = listening
    return opened
