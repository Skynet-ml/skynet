"""Tests for the egress proxy that runs on the Mac for an Apple container box (SKY-878).

Each test starts the real proxy as a child process on 127.0.0.1. No test uses
the internet: an allowed tunnel needs a public address, so the allow path is
checked through the proxy's own allowlist and address checks.
"""

from __future__ import annotations

import asyncio
import importlib
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from core.sandbox import egress_record
from core.sandbox.errors import SandboxInfraError
from core.sandbox.local_egress_proxy import HostEgressProxy
from core.storage.models import Base
from core.storage.run_call_store import PostgresRunCallStore
from core.worker.scoped_relay import CallRecorder

LOOPBACK = "127.0.0.1"
LOOPBACK_NET = "127.0.0.0/8"
ALLOWED = "pypi.org"


async def _connect(proxy: HostEgressProxy, target: str) -> bytes:
    """Send one ``CONNECT`` through the proxy and return its status line.

    Args:
        proxy: A running proxy.
        target: The ``host:port`` to ask for.

    Returns:
        The first line of the proxy's answer.
    """
    assert proxy.address is not None
    assert proxy.port is not None
    reader, writer = await asyncio.open_connection(proxy.address, proxy.port)
    try:
        writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        await writer.drain()
        return await asyncio.wait_for(reader.readline(), 10)
    finally:
        writer.close()
        await writer.wait_closed()


async def _exited(proxy: HostEgressProxy, seconds: float) -> int | None:
    """Wait for the proxy process to end and return its exit code.

    Args:
        proxy: A started proxy.
        seconds: How long to wait.

    Returns:
        The exit code.
    """
    process = proxy._process
    assert process is not None
    return await asyncio.wait_for(process.wait(), seconds)


async def test_the_proxy_listens_on_the_given_address_and_gives_its_port() -> None:
    """Report a free port on the address, and give every box command the proxy variables."""
    proxy = HostEgressProxy([ALLOWED], 60)
    await proxy.start(LOOPBACK, LOOPBACK_NET)
    try:
        assert proxy.port
        assert proxy.port > 0
        assert proxy.url == f"http://{LOOPBACK}:{proxy.port}"
        env = proxy.env()
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            assert env[name] == proxy.url
        assert env["npm_config_https_proxy"] == env["npm_config_proxy"] == proxy.url
        assert env["NO_PROXY"] == env["no_proxy"] == "localhost,127.0.0.1,::1"
    finally:
        await proxy.stop()


async def test_the_proxy_refuses_hosts_off_the_allowlist_and_private_addresses() -> None:
    """Answer 403 for a host off the list, a wrong port and an allowed host that resolves to loopback."""
    proxy = HostEgressProxy(["localhost"], 60)
    await proxy.start(LOOPBACK, LOOPBACK_NET)
    try:
        assert b" 403 " in await _connect(proxy, "example.com:443")
        assert b" 403 " in await _connect(proxy, "localhost:80")
        # The host is on the list, but the proxy tunnels only to public addresses.
        assert b" 403 " in await _connect(proxy, "localhost:443")
    finally:
        log = await proxy.stop()
    calls = egress_record.parse_calls(log)
    assert sorted((call["host"], call["port"], call["status"]) for call in calls) == [
        ("example.com", 443, "refused"),
        ("localhost", 80, "refused"),
        ("localhost", 443, "refused"),
    ]


async def test_the_proxy_closes_a_client_from_outside_the_box_network() -> None:
    """Close a client whose address is not in the subnet before the proxy reads or records anything."""
    # A box on another network must not use this box's proxy (SKY-878).
    proxy = HostEgressProxy([ALLOWED], 60)
    await proxy.start(LOOPBACK, "10.0.0.0/8")
    try:
        try:
            answer = await _connect(proxy, "example.com:443")
        except ConnectionError:
            answer = b""
        assert answer == b""
    finally:
        log = await proxy.stop()
    assert egress_record.parse_calls(log) == []


async def test_the_proxy_serves_a_client_inside_the_box_network() -> None:
    """Answer a client whose address is in the subnet."""
    proxy = HostEgressProxy([ALLOWED], 60)
    await proxy.start(LOOPBACK, "127.0.0.1/32")
    try:
        assert b" 403 " in await _connect(proxy, "example.com:443")
    finally:
        await proxy.stop()


def test_the_proxy_allows_only_exact_allowlisted_hosts_on_port_443() -> None:
    """Pass an exact allowlisted host on port 443 to the address check, and nothing else."""
    proxy = importlib.import_module("core.service_gateway.optimization.blackbox.docker_egress_proxy")
    allowed = frozenset({ALLOWED})
    assert proxy.target_allowed((ALLOWED, 443), allowed)
    assert not proxy.target_allowed((ALLOWED, 80), allowed)
    assert not proxy.target_allowed((f"files.{ALLOWED}", 443), allowed)
    assert not proxy.target_allowed(("example.com", 443), allowed)


async def test_the_proxy_log_goes_into_the_run_record() -> None:
    """Write each refused request as one egress row of the run."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    store = PostgresRunCallStore(engine)
    recorder = CallRecorder(store, "job-878", "cand-1", "solver")
    proxy = HostEgressProxy([ALLOWED], 60)
    await proxy.start(LOOPBACK, LOOPBACK_NET)
    try:
        await _connect(proxy, "example.com:443")
    finally:
        log = await proxy.stop()
    assert egress_record.record_calls(recorder, log, [], box_rows=0) == 1
    [row] = store.list_calls("job-878", "cand-1")
    assert (row["kind"], row["target"], row["status"]) == ("egress", "example.com", "refused")
    assert json.loads(row["response"])["code"] == 403


async def test_the_proxy_exits_when_its_stdin_closes() -> None:
    """End the proxy when the backend's end of the pipe closes, so it never outlives the backend."""
    proxy = HostEgressProxy([ALLOWED], 600)
    await proxy.start(LOOPBACK, LOOPBACK_NET)
    try:
        process = proxy._process
        assert process is not None
        assert process.stdin is not None
        process.stdin.close()
        assert await _exited(proxy, 5) == 0
    finally:
        await proxy.stop()


async def test_the_proxy_exits_when_the_box_lifetime_ends() -> None:
    """End the proxy at the box lifetime, also when the backend never stops it."""
    proxy = HostEgressProxy([ALLOWED], 1)
    await proxy.start(LOOPBACK, LOOPBACK_NET)
    try:
        assert await _exited(proxy, 10) == 0
    finally:
        await proxy.stop()


async def test_stop_ends_the_proxy_and_is_safe_to_call_again() -> None:
    """Close the listener on stop, clear the address and return an empty log the second time."""
    proxy = HostEgressProxy([ALLOWED], 600)
    await proxy.start(LOOPBACK, LOOPBACK_NET)
    port = proxy.port
    process = proxy._process
    await proxy.stop()
    assert process is not None
    assert process.returncode == 0
    assert proxy.address is None
    assert proxy.port is None
    with pytest.raises(OSError):
        await asyncio.open_connection(LOOPBACK, port)
    assert await proxy.stop() == b""
    with pytest.raises(RuntimeError):
        _ = proxy.url


async def test_a_proxy_that_cannot_bind_raises_and_leaves_no_process() -> None:
    """Raise an infra error when the address is not on this computer, and leave no child process."""
    proxy = HostEgressProxy([ALLOWED], 60)
    with pytest.raises(SandboxInfraError, match="did not start"):
        # TEST-NET-3 (RFC 5737) is on no interface of this computer.
        await proxy.start("203.0.113.7", "203.0.113.0/24")
    assert proxy._process is None


async def test_start_twice_raises() -> None:
    """Refuse a second start of one proxy."""
    proxy = HostEgressProxy([ALLOWED], 60)
    await proxy.start(LOOPBACK, LOOPBACK_NET)
    try:
        with pytest.raises(RuntimeError, match="already started"):
            await proxy.start(LOOPBACK, LOOPBACK_NET)
    finally:
        await proxy.stop()
