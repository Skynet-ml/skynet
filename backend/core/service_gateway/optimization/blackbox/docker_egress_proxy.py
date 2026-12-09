"""Egress proxy for a local setup box: HTTPS ``CONNECT`` to allowlisted hosts only.

A local setup box sits on its own internal Docker network with no route to the
internet (the network's gateway, the Docker VM itself, stays reachable). This
proxy runs in a sidecar container on that network and on ``bridge``, and is the
box's only way to the internet. It mirrors the Vercel allowlist: a tunnel opens only
to an exact allowlisted host on port 443, and only when every address the host
resolves to is a public one. That last check keeps the Mac itself out of reach
(Docker Desktop routes ``host.docker.internal`` and its 192.168.65.0/24 range to
services that listen only on the Mac's loopback), along with every private,
loopback and link-local range. The proxy connects to the address it checked,
so a second DNS answer cannot swap in a private one.

Each request prints one JSON line to stdout (``event`` is ``CALL_EVENT``) with
the host, port, outcome, byte counts, start time, duration and a line number
(``seq``), so the parent can write the call into the run record (E28). The
parent reads only the end of the log; ``seq`` tells it how many lines came
before. The proxy sees only TLS bytes, so a line never holds a body, a header
or a path. The ``host`` field is the host exactly as the client sent it, so
the parent masks a secret in it by an exact match.

An allowlist tunnel closes when neither direction carries a byte for
``_IDLE_SECONDS``, which frees its sidecar slot. A one-way stream, such as a
long download to a silent client, keeps it open.

With ``*`` as the host list the proxy runs in record-only mode inside a Vercel
box: it tunnels any ``CONNECT`` target and checks nothing, because the Vercel
edge enforces the allowlist on every connection the box makes. The proxy can
reach only what the box itself can reach, so this mode never widens the
allowlist. Code that ignores ``HTTPS_PROXY`` goes around it unrecorded. Its
tunnels have no idle limit, as a direct connection would have none; the box
lifetime ends them. It also takes a bracketed IPv6 literal (``[::1]:443``).

With ``--host <address> --peer <cidr>`` first, the proxy runs on the Mac for
an Apple container box (SKY-878, ``core/sandbox/local_egress_proxy.py``). It
listens only on that address, the gateway of the box's host-only network, and
port 0 picks a free port, which the ready line gives after the marker. It
closes a client from outside ``<cidr>``, the box network's subnet, before it
reads anything, so a box on another network cannot use it. It exits when its
stdin closes, so it never outlives the backend that started it.

The sidecar runs this file with the image's own Python, so it must use the
standard library only. It is also importable for unit tests.

Usage: ``python3 -I -c <this file> [--host <address> --peer <cidr>] <port> <lifetime seconds> <host> [<host> ...]``,
or ``*`` for the hosts.
"""

from __future__ import annotations

import contextlib
import ipaddress
import itertools
import json
import os
import socket
import sys
import threading
import time
from typing import BinaryIO

READY_MARKER = "skynet-egress-proxy-ready"
CALL_EVENT = "skynet-egress-call"
RECORD_ONLY = "*"
_PRINT_LOCK = threading.Lock()
_SEQ = itertools.count(1)
# Counts clients whose handler has not ended, so the exit at stdin EOF can let them write their record lines.
_ACTIVE = [0]
_ACTIVE_DONE = threading.Condition()
_EXIT_GRACE_SECONDS = 2.0
_ALLOWED_PORT = 443
_HEAD_LIMIT = 8192
_HANDSHAKE_SECONDS = 30.0
_CONNECT_SECONDS = 10.0
_IDLE_SECONDS = 300.0
# Each tunnel takes two threads; the sidecar runs under --pids-limit 256.
MAX_CLIENTS = 64
# In a Vercel box the proxy is not a sidecar with a pid limit, and a lower cap
# would break code whose connections the edge allows.
RECORD_ONLY_MAX_CLIENTS = 512
_FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
_BAD_GATEWAY = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
_ESTABLISHED = b"HTTP/1.1 200 Connection Established\r\n\r\n"


def _split_connect(head: bytes) -> tuple[str, int] | None:
    """Read the host and port of a ``CONNECT host:port`` request head as sent.

    Args:
        head: The request bytes up to and including the blank line.

    Returns:
        The host exactly as sent and the port, or ``None`` for any other
        method or a malformed line.
    """
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split()
    if len(parts) != 3 or parts[0] != "CONNECT" or not parts[2].startswith("HTTP/1."):
        return None
    host, sep, port = parts[1].rpartition(":")
    if not sep or not port.isdigit():
        return None
    if host.startswith("["):
        try:
            ipaddress.IPv6Address(host.removesuffix("]")[1:])
        except ValueError:
            return None
        if not host.endswith("]"):
            return None
    return host, int(port)


def parse_connect(head: bytes) -> tuple[str, int] | None:
    """Read the target of a ``CONNECT host:port`` request head.

    Args:
        head: The request bytes up to and including the blank line.

    Returns:
        The lower-case host without a trailing dot or IPv6 brackets and the
        port, or ``None`` for any other method or a malformed line.
    """
    target = _split_connect(head)
    if target is None:
        return None
    host, port = target
    if host.startswith("["):
        return host[1:-1].lower(), port
    return host.rstrip(".").lower(), port


def public_addresses(host: str, port: int, *, public_only: bool = True) -> list[tuple[int, tuple]] | None:
    """Resolve ``host`` and keep the answer only when every address is public.

    Args:
        host: The allowlisted host name.
        port: The destination port.
        public_only: Refuse an answer with a non-global address. Record-only
            mode turns it off: the box reaches those addresses without the proxy.

    Returns:
        ``(family, sockaddr)`` pairs to connect to, or ``None`` when the name
        does not resolve or any answer is not a global address.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return None
    addresses = []
    for family, _, _, _, sockaddr in infos:
        if public_only and not ipaddress.ip_address(sockaddr[0].split("%")[0]).is_global:
            return None
        addresses.append((family, sockaddr))
    return addresses or None


def target_allowed(target: tuple[str, int] | None, allowed: frozenset[str]) -> bool:
    """Decide whether a parsed ``CONNECT`` target may be tunnelled.

    Args:
        target: The parsed host and port, or ``None``.
        allowed: Exact allowlisted host names.

    Returns:
        Whether the host is allowlisted and the port is 443.
    """
    return target is not None and target[1] == _ALLOWED_PORT and target[0] in allowed


def _read_head(client: socket.socket) -> tuple[bytes, bytes] | None:
    """Read the request head and any bytes the client sent after it.

    Args:
        client: The accepted connection.

    Returns:
        The head and the remainder, or ``None`` when no full head arrives.
    """
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > _HEAD_LIMIT:
            return None
        chunk = client.recv(4096)
        if not chunk:
            return None
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    return head + b"\r\n\r\n", rest


def _pipe(source: socket.socket, sink: socket.socket, copied: list[int], last_byte: list[float]) -> None:
    """Copy bytes one way until either side closes, or both directions go idle.

    A read that times out ends the copy only when the other direction also
    carried no byte for ``_IDLE_SECONDS``. A socket with no timeout never idles.

    Args:
        source: Socket to read from.
        sink: Socket to write to.
        copied: Gets the count of bytes copied.
        last_byte: The monotonic time of the last byte in either direction,
            shared by both copies of one tunnel.
    """
    total = 0
    try:
        while True:
            try:
                chunk = source.recv(65536)
            # socket.timeout, not TimeoutError: the box image's python3 can predate 3.10.
            except socket.timeout:  # noqa: UP041
                if time.monotonic() - last_byte[0] >= _IDLE_SECONDS:
                    break
                continue
            if not chunk:
                break
            sink.sendall(chunk)
            total += len(chunk)
            last_byte[0] = time.monotonic()
    except OSError:
        pass
    finally:
        copied.append(total)
        for side in (sink, source):
            with contextlib.suppress(OSError):
                side.shutdown(socket.SHUT_RDWR)


def _pipe_after(
    answered: threading.Event, source: socket.socket, sink: socket.socket, copied: list[int], last_byte: list[float]
) -> None:
    """Copy upstream bytes to the client only after the client has its ``200`` answer.

    Upstream bytes or an upstream close must not reach the client before the
    answer; the start waits for ``answered``.

    Args:
        answered: Set once the answer is sent, or once sending it failed.
        source: Socket to read from.
        sink: Socket to write to.
        copied: Gets the count of bytes copied.
        last_byte: The tunnel's shared time of the last byte.
    """
    answered.wait()
    _pipe(source, sink, copied, last_byte)


def log_call(call: dict) -> None:
    """Print one request's JSON line for the parent's run record.

    Args:
        call: The request's host, port, outcome, byte counts and timing.
    """
    with _PRINT_LOCK, contextlib.suppress(OSError, ValueError):
        print(json.dumps({"event": CALL_EVENT, "seq": next(_SEQ), **call}, sort_keys=True), flush=True)


def _open_upstream(addresses: list[tuple[int, tuple]], idle: float | None) -> socket.socket | None:
    """Connect to the first checked address that answers.

    Args:
        addresses: Public ``(family, sockaddr)`` pairs.
        idle: The read timeout of the tunnel, or ``None`` for none.

    Returns:
        The connected socket, or ``None`` when none answers.
    """
    for family, sockaddr in addresses:
        upstream = socket.socket(family, socket.SOCK_STREAM)
        upstream.settimeout(_CONNECT_SECONDS)
        try:
            upstream.connect(sockaddr)
        except OSError:
            upstream.close()
            continue
        upstream.settimeout(idle)
        return upstream
    return None


def handle(client: socket.socket, allowed: frozenset[str] | None) -> None:
    """Serve one client connection: refuse it, or tunnel it to its checked target.

    Args:
        client: The accepted connection.
        allowed: Exact allowlisted host names, or ``None`` in record-only mode.
    """
    # The box image's own python3 runs this file, so no datetime.UTC (Python 3.11+).
    wall = time.time()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(wall)) + f".{int(wall % 1 * 1000):03d}+00:00"
    clock = time.monotonic()
    call: dict = {}
    sent: list[int] = []
    received: list[int] = []
    with client:
        client.settimeout(_HANDSHAKE_SECONDS)
        try:
            request = _read_head(client)
            if request is None:
                return
            head, rest = request
            target = parse_connect(head)
            sent_target = _split_connect(head)
            # Only the host and port go in the log: a refused plain-HTTP line could carry a path or query.
            call = {"host": sent_target[0] if sent_target else None, "port": target[1] if target else None}
            call.update(status="refused", code=403, reason="host or port is not allowed")
            if allowed is None:
                addresses = public_addresses(*target, public_only=False) if target else None
            else:
                addresses = public_addresses(*target) if target_allowed(target, allowed) else None
            if addresses is None:
                client.sendall(_FORBIDDEN)
                return
            call.update(status="failed", code=502, reason="no checked address answered")
            idle = None if allowed is None else _IDLE_SECONDS
            upstream = _open_upstream(addresses, idle)
            if upstream is None:
                client.sendall(_BAD_GATEWAY)
                return
            call.update(reason="the tunnel could not start")
            with upstream:
                last_byte = [time.monotonic()]
                answered = threading.Event()
                back = threading.Thread(
                    target=_pipe_after, args=(answered, upstream, client, received, last_byte), daemon=True
                )
                try:
                    back.start()
                except RuntimeError:
                    return
                try:
                    client.sendall(_ESTABLISHED)
                    call.update(status="ok", code=200, reason=None)
                finally:
                    answered.set()
                if rest:
                    upstream.sendall(rest)
                client.settimeout(idle)
                _pipe(client, upstream, sent, last_byte)
                back.join()
        except OSError as error:
            if call.get("status") == "failed":
                call.update(reason=type(error).__name__)
            return
        finally:
            if call:
                log_call(
                    {
                        **call,
                        "bytes_sent": len(rest) + sum(sent) if call["status"] == "ok" else 0,
                        "bytes_received": sum(received),
                        "started_at": started_at,
                        "duration_ms": max(0, round((time.monotonic() - clock) * 1000)),
                    }
                )


def _handle_slot(client: socket.socket, allowed: frozenset[str] | None, slots: threading.BoundedSemaphore) -> None:
    """Serve one client, then free its slot.

    Args:
        client: The accepted connection.
        allowed: Exact allowlisted host names, or ``None`` in record-only mode.
        slots: The semaphore that caps concurrent clients.
    """
    try:
        handle(client, allowed)
    finally:
        slots.release()
        _client_done()


def _client_done() -> None:
    """Count one client as ended and wake a waiting exit."""
    with _ACTIVE_DONE:
        _ACTIVE[0] -= 1
        _ACTIVE_DONE.notify_all()


def _peer_allowed(address: str, peers: ipaddress.IPv4Network | ipaddress.IPv6Network) -> bool:
    """Say whether a client address is in the served network.

    Args:
        address: The client's IP address.
        peers: The network whose clients the proxy serves.

    Returns:
        True when the address parses and is in ``peers``.
    """
    try:
        return ipaddress.ip_address(address) in peers
    except ValueError:
        return False


def serve(
    listener: socket.socket,
    allowed: frozenset[str] | None,
    max_clients: int = MAX_CLIENTS,
    peers: ipaddress.IPv4Network | ipaddress.IPv6Network | None = None,
) -> None:
    """Accept connections, one thread each, until the listener closes.

    A listener that fails stops the proxy, which leaves the box with no way
    out rather than an unchecked one. A client beyond ``max_clients``, or one
    whose thread cannot start, is closed, and the proxy keeps serving.

    Args:
        listener: A bound, listening socket.
        allowed: Exact allowlisted host names, or ``None`` in record-only mode.
        max_clients: Most clients served at the same time.
        peers: Serve only clients in this network, or ``None`` for every client.
    """
    slots = threading.BoundedSemaphore(max_clients)
    while True:
        try:
            client, peer = listener.accept()
        except OSError:
            return
        if peers is not None and not _peer_allowed(peer[0], peers):
            client.close()
            continue
        if not slots.acquire(blocking=False):
            client.close()
            continue
        with _ACTIVE_DONE:
            _ACTIVE[0] += 1
        try:
            threading.Thread(target=_handle_slot, args=(client, allowed, slots), daemon=True).start()
        except RuntimeError:
            slots.release()
            _client_done()
            client.close()


def _exit_at_eof(stream: BinaryIO) -> None:
    """Read a stream to its end, then end the process.

    A handler writes its record line after it answers its client, so the exit
    waits up to ``_EXIT_GRACE_SECONDS`` for active clients to end. It holds
    the print lock, so no record line is cut in the middle.

    Args:
        stream: The proxy's stdin; the parent holds its write end.
    """
    while stream.read(4096):
        pass
    with _ACTIVE_DONE:
        _ACTIVE_DONE.wait_for(lambda: _ACTIVE[0] <= 0, _EXIT_GRACE_SECONDS)
    with _PRINT_LOCK:
        os._exit(0)


def main(argv: list[str]) -> None:
    """Listen and exit when the box's lifetime ends.

    Args:
        argv: ``[--host <address> --peer <cidr>] <port> <lifetime seconds> <host> [<host> ...]``,
            or ``*`` as the only host for record-only mode. With no
            ``--host``, the proxy listens on every interface of the sidecar.

    Raises:
        ValueError: ``--host`` came without ``--peer``.
    """
    bind_host = "0.0.0.0"
    peers = None
    host_mode = argv[:1] == ["--host"]
    if host_mode:
        if argv[2:3] != ["--peer"]:
            raise ValueError("--host needs --peer <cidr>.")
        bind_host, peers, argv = argv[1], ipaddress.ip_network(argv[3], strict=False), argv[4:]
    port, lifetime, *hosts = argv
    record_only = hosts == [RECORD_ONLY]
    allowed = None if record_only else frozenset(host.rstrip(".").lower() for host in hosts)
    listener = socket.create_server((bind_host, int(port)), backlog=128)
    timer = threading.Timer(float(lifetime), os._exit, args=(0,))
    timer.daemon = True
    timer.start()
    if host_mode:
        threading.Thread(target=_exit_at_eof, args=(sys.stdin.buffer,), daemon=True).start()
        print(f"{READY_MARKER} {listener.getsockname()[1]}", flush=True)
        serve(listener, allowed, RECORD_ONLY_MAX_CLIENTS if record_only else MAX_CLIENTS, peers)
    else:
        print(READY_MARKER, flush=True)
        serve(listener, allowed, RECORD_ONLY_MAX_CLIENTS if record_only else MAX_CLIENTS)


if __name__ == "__main__":
    main(sys.argv[1:])
