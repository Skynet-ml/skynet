"""Tests for the egress proxy that is a local setup box's only way out."""

from __future__ import annotations

import io
import json
import socket
import threading
import time
from collections.abc import Iterator

import pytest

from .. import docker_egress_proxy as proxy


@pytest.mark.parametrize(
    ("head", "target"),
    [
        (b"CONNECT pypi.org:443 HTTP/1.1\r\nHost: pypi.org:443\r\n\r\n", ("pypi.org", 443)),
        (b"CONNECT PyPI.org.:443 HTTP/1.0\r\n\r\n", ("pypi.org", 443)),
        (b"GET http://pypi.org/ HTTP/1.1\r\n\r\n", None),
        (b"CONNECT pypi.org HTTP/1.1\r\n\r\n", None),
        (b"CONNECT [::1]:443 HTTP/1.1\r\n\r\n", ("::1", 443)),
        (b"CONNECT [not-an-address]:443 HTTP/1.1\r\n\r\n", None),
        (b"CONNECT pypi.org:443\r\n\r\n", None),
    ],
)
def test_parse_connect_reads_only_well_formed_connect_lines(head: bytes, target: tuple[str, int] | None) -> None:
    """Only a ``CONNECT host:port HTTP/1.x`` line names a target."""
    assert proxy.parse_connect(head) == target


@pytest.mark.parametrize(
    ("target", "allowed"),
    [
        (("pypi.org", 443), True),
        (("pypi.org", 80), False),
        (("evil.pypi.org", 443), False),
        (("host.docker.internal", 443), False),
        (None, False),
    ],
)
def test_target_allowed_needs_an_exact_host_on_443(target: tuple[str, int] | None, allowed: bool) -> None:
    """Match hosts exactly, as the Vercel allowlist does, and only on port 443."""
    assert proxy.target_allowed(target, frozenset({"pypi.org"})) is allowed


def _answers(*ips: str) -> list[tuple]:
    """Build ``getaddrinfo`` answers for ``ips``.

    Args:
        *ips: IPv4 or IPv6 addresses.

    Returns:
        Answers shaped like ``socket.getaddrinfo``'s.
    """
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


@pytest.mark.parametrize(
    ("ips", "public"),
    [
        (("151.101.0.223",), True),
        (("151.101.0.223", "2a04:4e42::223"), True),
        (("192.168.65.254",), False),
        (("151.101.0.223", "127.0.0.1"), False),
        (("10.0.0.5",), False),
        (("172.17.0.1",), False),
        (("169.254.169.254",), False),
        (("::1",), False),
        (("fe80::1%eth0",), False),
        (("100.64.0.1",), False),
    ],
)
def test_public_addresses_refuse_any_private_answer(
    monkeypatch: pytest.MonkeyPatch, ips: tuple[str, ...], public: bool
) -> None:
    """One private answer, the Docker host range included, refuses the whole host."""
    monkeypatch.setattr(proxy.socket, "getaddrinfo", lambda *args, **kwargs: _answers(*ips))
    result = proxy.public_addresses("pypi.org", 443)
    assert (result is not None) is public


def test_public_addresses_refuse_a_name_that_does_not_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    """A lookup failure refuses the tunnel instead of raising."""

    def fail(*args: object, **kwargs: object) -> list[tuple]:
        """Fail like a missing name.

        Raises:
            socket.gaierror: Always.
        """
        raise socket.gaierror("no such name")

    monkeypatch.setattr(proxy.socket, "getaddrinfo", fail)
    assert proxy.public_addresses("pypi.org", 443) is None


@pytest.fixture(autouse=True)
def _handlers_end_within_their_test(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Wait at teardown for every ``handle`` call the test started.

    ``serve`` runs ``handle`` on a thread that logs after its answer, so on a
    slow runner the line printed into a later test's capture (SKY-1044).

    Args:
        monkeypatch: Pytest fixture.

    Yields:
        Nothing; the test runs while the calls are counted.
    """
    real_handle = proxy.handle
    running = [0]
    done = threading.Condition()

    def counted(client: socket.socket, allowed: frozenset[str] | None) -> None:
        """Run the real ``handle`` and count it while it runs.

        Args:
            client: The accepted connection.
            allowed: The allowlist, or ``None`` for record-only mode.
        """
        with done:
            running[0] += 1
        try:
            real_handle(client, allowed)
        finally:
            with done:
                running[0] -= 1
                done.notify_all()

    monkeypatch.setattr(proxy, "handle", counted)
    yield
    with done:
        assert done.wait_for(lambda: running[0] == 0, timeout=5), "a proxy handler outlived its test"


@pytest.fixture
def running_proxy() -> Iterator[int]:
    """Serve the proxy on a loopback port for one test.

    Yields:
        The proxy's port.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    thread = threading.Thread(target=proxy.serve, args=(listener, frozenset({"pypi.org", "localhost"})), daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        listener.close()


def _request(port: int, head: bytes, extra: bytes = b"") -> tuple[socket.socket, bytes]:
    """Send one request head to the proxy and read its status line.

    Args:
        port: The proxy's port.
        head: The request head.
        extra: Bytes sent right after the head, before any answer.

    Returns:
        The open client socket and the proxy's first answer; empty when the
        proxy closed the connection without one.
    """
    client = socket.create_connection(("127.0.0.1", port), timeout=5)
    answer = b""
    try:
        client.sendall(head + extra)
        while b"\r\n\r\n" not in answer:
            chunk = client.recv(1024)
            if not chunk:
                break
            answer += chunk
    except ConnectionResetError:
        pass
    return client, answer


@pytest.mark.parametrize(
    "head",
    [
        b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
        b"CONNECT pypi.org:80 HTTP/1.1\r\n\r\n",
        b"CONNECT localhost:443 HTTP/1.1\r\n\r\n",
        b"GET http://pypi.org/ HTTP/1.1\r\nHost: pypi.org\r\n\r\n",
    ],
)
def test_proxy_refuses_other_hosts_ports_methods_and_loopback(running_proxy: int, head: bytes) -> None:
    """An allowlisted name that resolves to loopback is refused like any other host."""
    client, answer = _request(running_proxy, head)
    with client:
        assert answer.startswith(b"HTTP/1.1 403 ")


def test_proxy_tunnels_an_allowed_host_to_its_checked_address(
    running_proxy: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bytes flow both ways, including bytes the client sent before the answer."""
    upstream = socket.create_server(("127.0.0.1", 0))
    seen: list[bytes] = []

    def echo() -> None:
        """Echo one connection back in upper case until it closes."""
        connection, _ = upstream.accept()
        with connection:
            while chunk := connection.recv(1024):
                seen.append(chunk)
                connection.sendall(chunk.upper())

    threading.Thread(target=echo, daemon=True).start()
    checked = [(socket.AF_INET, upstream.getsockname())]
    monkeypatch.setattr(proxy, "public_addresses", lambda host, port: checked if host == "pypi.org" else None)

    client, answer = _request(running_proxy, b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n", b"early")
    with client, upstream:
        assert answer.startswith(b"HTTP/1.1 200 ")
        client.sendall(b"-late")
        # The echo of the early bytes can arrive in the same read as the head.
        echoed = answer.partition(b"\r\n\r\n")[2]
        while len(echoed) < len(b"early-late"):
            echoed += client.recv(1024)
        assert echoed == b"EARLY-LATE"


def _start_proxy(max_clients: int = proxy.MAX_CLIENTS) -> socket.socket:
    """Serve the proxy on a loopback port in a background thread.

    Args:
        max_clients: Most clients served at the same time.

    Returns:
        The listener; closing it stops the proxy.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=proxy.serve, args=(listener, frozenset({"pypi.org"}), max_clients), daemon=True).start()
    return listener


def _fail_thread_starts(monkeypatch: pytest.MonkeyPatch, times: int) -> list[int]:
    """Make the next ``times`` thread starts raise like a full pids limit.

    Args:
        monkeypatch: Pytest fixture.
        times: How many starts fail.

    Returns:
        A one-item counter of the failures raised so far.
    """
    real_start = threading.Thread.start
    failed = [0]

    def start(thread: threading.Thread) -> None:
        """Raise for the first ``times`` calls, then start normally.

        Args:
            thread: The thread to start.

        Raises:
            RuntimeError: For the first ``times`` calls.
        """
        if failed[0] < times:
            failed[0] += 1
            raise RuntimeError("can't start new thread")
        real_start(thread)

    monkeypatch.setattr(proxy.threading.Thread, "start", start)
    return failed


def test_serve_closes_a_client_whose_thread_cannot_start_and_keeps_serving(monkeypatch: pytest.MonkeyPatch) -> None:
    """A full pids limit costs one client, not the whole proxy."""
    listener = _start_proxy()
    with listener:
        failed = _fail_thread_starts(monkeypatch, 1)
        port = listener.getsockname()[1]
        first, answer = _request(port, b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        with first:
            assert answer == b""
        second, answer = _request(port, b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        with second:
            assert answer.startswith(b"HTTP/1.1 403 ")
        assert failed == [1]


def test_serve_closes_clients_beyond_the_cap_and_frees_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Over the cap a client is closed at once; a finished client frees its slot."""
    listener = _start_proxy(max_clients=1)
    with listener:
        port = listener.getsockname()[1]
        held = socket.create_connection(("127.0.0.1", port), timeout=5)
        extra, answer = _request(port, b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        with extra:
            assert answer == b""
        held.close()
        for _ in range(50):
            client, answer = _request(port, b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
            with client:
                if answer:
                    break
            threading.Event().wait(0.05)
        assert answer.startswith(b"HTTP/1.1 403 ")


def test_handle_closes_the_tunnel_when_its_return_pipe_cannot_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ``200`` goes out when the second pipe thread cannot start."""
    upstream = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(proxy, "public_addresses", lambda host, port: [(socket.AF_INET, upstream.getsockname())])
    _fail_thread_starts(monkeypatch, 1)
    ours, theirs = socket.socketpair()
    with upstream, ours:
        ours.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
        proxy.handle(theirs, frozenset({"pypi.org"}))
        ours.settimeout(5)
        assert ours.recv(1024) == b""


def test_handle_logs_a_refused_request_with_its_host_and_no_path(capsys: pytest.CaptureFixture[str]) -> None:
    """Print one JSON line for a refused request: the host and port, never the request line."""
    ours, theirs = socket.socketpair()
    with ours:
        ours.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        proxy.handle(theirs, frozenset({"pypi.org"}))
        plain, other = socket.socketpair()
        with plain:
            plain.sendall(b"GET http://pypi.org/secret-path?key=abc HTTP/1.1\r\n\r\n")
            proxy.handle(other, frozenset({"pypi.org"}))
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(line["event"], line["host"], line["port"], line["status"], line["code"]) for line in lines] == [
        (proxy.CALL_EVENT, "example.com", 443, "refused", 403),
        (proxy.CALL_EVENT, None, None, "refused", 403),
    ]
    assert lines[0]["bytes_sent"] == 0
    assert lines[0]["started_at"].endswith("+00:00")
    assert "secret-path" not in json.dumps(lines)


def test_handle_logs_a_tunnel_with_its_byte_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Print one ok line for a tunnel, with the bytes each way and its duration."""
    upstream = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(proxy, "public_addresses", lambda host, port: [(socket.AF_INET, upstream.getsockname())])
    logged: list[dict] = []
    monkeypatch.setattr(proxy, "log_call", logged.append)

    def echo() -> None:
        """Answer the tunnel with ten bytes, then close it."""
        connection, _ = upstream.accept()
        with connection:
            connection.recv(1024)
            connection.sendall(b"0123456789")

    threading.Thread(target=echo, daemon=True).start()
    ours, theirs = socket.socketpair()
    with upstream, ours:
        ours.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\nhello")
        proxy.handle(theirs, frozenset({"pypi.org"}))
    [line] = logged
    assert (line["host"], line["status"], line["code"], line["reason"]) == ("pypi.org", "ok", 200, None)
    assert (line["bytes_sent"], line["bytes_received"]) == (5, 10)
    assert line["duration_ms"] >= 0


def test_handle_logs_a_bad_gateway_as_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Print a failed line with a reason when no checked address answers."""
    monkeypatch.setattr(proxy, "public_addresses", lambda host, port: [(socket.AF_INET, ("127.0.0.1", 1))])
    logged: list[dict] = []
    monkeypatch.setattr(proxy, "log_call", logged.append)
    ours, theirs = socket.socketpair()
    with ours:
        ours.sendall(b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
        proxy.handle(theirs, frozenset({"pypi.org"}))
    [line] = logged
    assert (line["status"], line["code"], line["reason"]) == ("failed", 502, "no checked address answered")


def test_log_call_numbers_each_line(capsys: pytest.CaptureFixture[str]) -> None:
    """Number the request lines, so a reader of the log end knows how many came before it."""
    proxy.log_call({"host": "a.example.com"})
    proxy.log_call({"host": "b.example.com"})
    first, second = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert second["seq"] == first["seq"] + 1


def test_record_only_mode_tunnels_any_connect_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tunnel any host and port with no allowlist, because the Vercel edge enforces it."""
    upstream = socket.create_server(("127.0.0.1", 0))
    logged: list[dict] = []
    monkeypatch.setattr(proxy, "log_call", logged.append)

    def answer() -> None:
        """Answer the tunnel with two bytes, then close it."""
        connection, _ = upstream.accept()
        with connection:
            connection.sendall(b"ok")

    threading.Thread(target=answer, daemon=True).start()
    port = upstream.getsockname()[1]
    ours, theirs = socket.socketpair()
    with upstream, ours:
        ours.sendall(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
        proxy.handle(theirs, None)
    [line] = logged
    assert (line["host"], line["port"], line["status"], line["bytes_received"]) == ("127.0.0.1", port, "ok", 2)


def test_record_only_mode_still_refuses_a_non_connect_request(capsys: pytest.CaptureFixture[str]) -> None:
    """Refuse a plain-HTTP request in record-only mode; the proxy reads no path."""
    ours, theirs = socket.socketpair()
    with ours:
        ours.sendall(b"GET http://pypi.org/ HTTP/1.1\r\n\r\n")
        proxy.handle(theirs, None)
        assert ours.recv(1024).startswith(b"HTTP/1.1 403 ")
    [line] = (json.loads(line) for line in capsys.readouterr().out.splitlines())
    assert (line["host"], line["status"]) == (None, "refused")


def test_main_reads_a_star_as_record_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve with no allowlist and a larger client cap when the host list is ``*``."""
    served: list[tuple] = []
    monkeypatch.setattr(proxy, "serve", lambda listener, allowed, max_clients: served.append((allowed, max_clients)))
    monkeypatch.setattr(proxy.socket, "create_server", lambda *args, **kwargs: None)
    idle_timer = threading.Timer
    monkeypatch.setattr(proxy.threading, "Timer", lambda *args, **kwargs: idle_timer(3600, lambda: None))
    proxy.main(["0", "1", "*"])
    proxy.main(["0", "1", "pypi.org"])
    assert served == [(None, proxy.RECORD_ONLY_MAX_CLIENTS), (frozenset({"pypi.org"}), proxy.MAX_CLIENTS)]


def test_main_refuses_host_mode_without_a_peer_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse ``--host`` without ``--peer`` before the proxy listens, so it never serves every client."""
    created: list[tuple] = []
    monkeypatch.setattr(proxy.socket, "create_server", lambda *args, **kwargs: created.append(args))
    with pytest.raises(ValueError, match="--peer"):
        proxy.main(["--host", "192.168.64.1", "0", "60", "pypi.org"])
    assert created == []


def _open_tunnel(target: str, allowed: frozenset[str] | None) -> tuple[socket.socket, threading.Thread, bytes]:
    """Start ``handle`` on one end of a socket pair and open a tunnel through it.

    Args:
        target: The ``CONNECT`` target.
        allowed: The allowlist, or ``None`` for record-only mode.

    Returns:
        The client end, with the ``200`` answer read, the handler thread, and
        the tunnel bytes that came in the same read as the answer.
    """
    ours, theirs = socket.socketpair()
    handler = threading.Thread(target=proxy.handle, args=(theirs, allowed), daemon=True)
    handler.start()
    ours.settimeout(5)
    ours.sendall(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
    answer = b""
    while b"\r\n\r\n" not in answer:
        answer += ours.recv(1024)
    assert answer.startswith(b"HTTP/1.1 200")
    return ours, handler, answer.partition(b"\r\n\r\n")[2]


@pytest.mark.parametrize("record_only", [True, False])
def test_a_tunnel_stays_open_while_the_upstream_streams_to_a_silent_client(
    monkeypatch: pytest.MonkeyPatch, record_only: bool
) -> None:
    """Keep a long download open past the idle time while the client sends nothing."""
    monkeypatch.setattr(proxy, "_IDLE_SECONDS", 0.2)
    monkeypatch.setattr(proxy, "log_call", lambda call: None)
    upstream = socket.create_server(("127.0.0.1", 0))
    port = upstream.getsockname()[1]
    monkeypatch.setattr(
        proxy, "public_addresses", lambda host, port, public_only=True: [(socket.AF_INET, upstream.getsockname())]
    )

    def stream() -> None:
        """Send one byte every 50 ms for 0.8 s, then answer one ping."""
        connection, _ = upstream.accept()
        with connection:
            for _ in range(16):
                connection.sendall(b"x")
                time.sleep(0.05)
            if connection.recv(16) == b"ping":
                connection.sendall(b"pong")

    threading.Thread(target=stream, daemon=True).start()
    with upstream:
        target = f"127.0.0.1:{port}" if record_only else "pypi.org:443"
        ours, handler, received = _open_tunnel(target, None if record_only else frozenset({"pypi.org"}))
        with ours:
            while received.count(b"x") < 16:
                chunk = ours.recv(1024)
                assert chunk, "the proxy closed the tunnel during the download"
                received += chunk
            ours.sendall(b"ping")
            while not received.endswith(b"pong"):
                chunk = ours.recv(1024)
                assert chunk, "the proxy closed the tunnel during the download"
                received += chunk
        handler.join(5)


def test_an_allowlist_tunnel_closes_when_both_directions_are_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Free a sidecar slot when neither side sends for the idle time."""
    monkeypatch.setattr(proxy, "_IDLE_SECONDS", 0.2)
    monkeypatch.setattr(proxy, "log_call", lambda call: None)
    upstream = socket.create_server(("127.0.0.1", 0))
    monkeypatch.setattr(proxy, "public_addresses", lambda host, port: [(socket.AF_INET, upstream.getsockname())])
    accepted: list[socket.socket] = []
    threading.Thread(target=lambda: accepted.append(upstream.accept()[0]), daemon=True).start()
    with upstream:
        ours, handler, _ = _open_tunnel("pypi.org:443", frozenset({"pypi.org"}))
        with ours:
            assert ours.recv(1024) == b""
        handler.join(5)
        assert not handler.is_alive()
    for connection in accepted:
        connection.close()


def test_record_only_mode_tunnels_a_bracketed_ipv6_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tunnel a ``[v6]:port`` target, which the edge checks like any other."""
    logged: list[dict] = []
    monkeypatch.setattr(proxy, "log_call", logged.append)
    try:
        upstream = socket.create_server(("::1", 0), family=socket.AF_INET6)
    except OSError:
        pytest.skip("This host has no IPv6 loopback.")
    port = upstream.getsockname()[1]

    def answer() -> None:
        """Answer the tunnel with two bytes, then close it."""
        connection, _ = upstream.accept()
        with connection:
            connection.sendall(b"ok")

    threading.Thread(target=answer, daemon=True).start()
    with upstream:
        ours, handler, early = _open_tunnel(f"[::1]:{port}", None)
        with ours:
            assert early + ours.recv(16) == b"ok"
        handler.join(5)
    [line] = logged
    assert (line["host"], line["port"], line["status"]) == ("[::1]", port, "ok")


def test_the_allowlist_still_refuses_a_bracketed_ipv6_target(capsys: pytest.CaptureFixture[str]) -> None:
    """Refuse an IP literal in allowlist mode: only exact host names pass."""
    ours, theirs = socket.socketpair()
    with ours:
        ours.sendall(b"CONNECT [2606:4700::1111]:443 HTTP/1.1\r\n\r\n")
        proxy.handle(theirs, frozenset({"pypi.org"}))
        assert ours.recv(1024).startswith(b"HTTP/1.1 403")
    [line] = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert line["status"] == "refused"


def test_the_log_keeps_the_host_exactly_as_the_client_sent_it(capsys: pytest.CaptureFixture[str]) -> None:
    """Log the host before lower-casing, so the store masks a secret in it exactly."""
    ours, theirs = socket.socketpair()
    with ours:
        ours.sendall(b"CONNECT Route-Value-For-Tests.Example.com.:443 HTTP/1.1\r\n\r\n")
        proxy.handle(theirs, frozenset({"pypi.org"}))
    [line] = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert line["host"] == "Route-Value-For-Tests.Example.com."


def _exit_in_thread(monkeypatch: pytest.MonkeyPatch, active: int, grace: float) -> tuple[threading.Thread, list[int]]:
    """Start ``_exit_at_eof`` on an empty stdin with ``os._exit`` recorded.

    Each test gets its own client count, so a failed test cannot leave the
    module count off zero for the tests after it.

    Args:
        monkeypatch: Pytest fixture.
        active: The number of clients that count as active.
        grace: The exit's grace time in seconds.

    Returns:
        The running thread and the list that gets the exit code.
    """
    exits: list[int] = []
    monkeypatch.setattr(proxy, "_ACTIVE", [active])
    monkeypatch.setattr(proxy, "_EXIT_GRACE_SECONDS", grace)
    monkeypatch.setattr(proxy.os, "_exit", exits.append)
    thread = threading.Thread(target=proxy._exit_at_eof, args=(io.BytesIO(b""),), daemon=True)
    thread.start()
    return thread, exits


def test_exit_at_eof_waits_for_an_active_client_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the process alive at stdin EOF until the active client writes its record and ends."""
    thread, exits = _exit_in_thread(monkeypatch, 1, 5.0)
    try:
        time.sleep(0.2)
        assert exits == []
        proxy._client_done()
        # Far less than the grace time: the end of the client must wake the exit.
        thread.join(1)
        assert not thread.is_alive()
    finally:
        # The thread must not reach the real os._exit after the monkeypatch ends.
        thread.join(6)
    assert exits == [0]


def test_exit_at_eof_ends_after_the_grace_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """End the process at stdin EOF when a client is still active after the grace time."""
    thread, exits = _exit_in_thread(monkeypatch, 1, 0.1)
    thread.join(2)
    assert not thread.is_alive()
    assert exits == [0]
