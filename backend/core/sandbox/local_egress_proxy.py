"""Run the egress proxy of one Apple container box as a process on the Mac (SKY-878).

An allowlist box sits on its own host-only network (``container network
create --internal``), which has no route to the internet. The Mac holds the
network's gateway address. This module starts ``docker_egress_proxy.py`` in
host mode on that address, so the proxy is the box's only way out, with the
same checks as the Docker sidecar: exact allowlisted hosts on port 443, and
public addresses only. The proxy closes every client from outside the box's
network, so a box on another network cannot use it.

The proxy is a child process with its stdin on a pipe. It exits when the
pipe closes, so it never outlives the backend, and when the box lifetime
ends. The parent reads its output all the time, so a full pipe never stalls
a tunnel, and keeps only the last ``LOG_LINES`` lines for the run record.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections import deque
from collections.abc import Sequence

from .egress_record import LOG_BYTES, LOG_LINES, PROXY_SOURCE, READY_MARKER
from .errors import SandboxInfraError

_READY_SECONDS = 10.0
_EXIT_SECONDS = 5.0
_LINE_LIMIT = 64 * 1024
_NO_PROXY = "localhost,127.0.0.1,::1"


class HostEgressProxy:
    """Run one box's egress proxy on the Mac, bound to one address."""

    def __init__(self, hosts: Sequence[str], lifetime_seconds: int) -> None:
        """Keep the allowlist and the lifetime.

        Args:
            hosts: The exact hosts that the box may reach on port 443.
            lifetime_seconds: The proxy exits after this many seconds.
        """
        self._hosts = sorted(set(hosts))
        self._lifetime = max(1, int(lifetime_seconds))
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None
        self._lines: deque[bytes] = deque(maxlen=LOG_LINES)
        self.address: str | None = None
        self.port: int | None = None

    @property
    def url(self) -> str:
        """Return the proxy URL that the box uses.

        Raises:
            RuntimeError: The proxy is not running.
        """
        if self.address is None or self.port is None:
            raise RuntimeError("The host egress proxy is not running.")
        return f"http://{self.address}:{self.port}"

    def env(self) -> dict[str, str]:
        """Return the proxy variables for every command in the box.

        Returns:
            The same variables as the Docker sidecar gives its box.
        """
        url = self.url
        return {
            "HTTPS_PROXY": url,
            "HTTP_PROXY": url,
            "https_proxy": url,
            "http_proxy": url,
            "npm_config_https_proxy": url,
            "npm_config_proxy": url,
            "NO_PROXY": _NO_PROXY,
            "no_proxy": _NO_PROXY,
        }

    async def start(self, address: str, peers: str) -> None:
        """Start the proxy on a free port of one address and wait until it listens.

        Args:
            address: The gateway address of the box's network on the Mac.
            peers: The box network's subnet in CIDR form. The proxy serves
                only clients in it.

        Raises:
            RuntimeError: The proxy was already started.
            SandboxInfraError: The proxy did not start or did not report its port.
        """
        if self._process is not None:
            raise RuntimeError("The host egress proxy was already started.")
        argv = ["--host", address, "--peer", peers, "0", str(self._lifetime), *self._hosts]
        try:
            self._process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-c",
                PROXY_SOURCE,
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=_LINE_LIMIT,
            )
        except OSError as error:
            raise SandboxInfraError(f"The egress proxy could not start: {error}") from error
        try:
            port = await asyncio.wait_for(self._read_ready(), _READY_SECONDS)
        except (TimeoutError, ValueError) as error:
            await self.stop()
            raise SandboxInfraError(f"The egress proxy did not start on {address}.") from error
        except BaseException:
            await self.stop()
            raise
        self.address, self.port = address, port
        self._reader = asyncio.ensure_future(self._drain())

    async def _read_ready(self) -> int:
        """Read the proxy's ready line and return its port.

        Returns:
            The port that the proxy listens on.

        Raises:
            ValueError: The proxy ended or printed another first line.
        """
        assert self._process is not None
        assert self._process.stdout is not None
        line = (await self._process.stdout.readline()).decode("utf-8", errors="replace").split()
        if len(line) != 2 or line[0] != READY_MARKER or not line[1].isdigit():
            raise ValueError("The egress proxy printed no ready line.")
        return int(line[1])

    async def _drain(self) -> None:
        """Read the proxy's output to its end and keep the last lines."""
        assert self._process is not None
        assert self._process.stdout is not None
        stdout = self._process.stdout
        while True:
            try:
                line = await stdout.readline()
            except ValueError:
                # The reader drops a line past its limit; no call record is that long.
                continue
            if not line:
                return
            self._lines.append(line)

    async def stop(self) -> bytes:
        """End the proxy and return the end of its output. Safe to call again.

        Returns:
            At most ``LOG_LINES`` lines and ``LOG_BYTES`` bytes of output.
        """
        process, self._process = self._process, None
        reader, self._reader = self._reader, None
        self.address = self.port = None
        if process is not None:
            if process.stdin is not None:
                with contextlib.suppress(OSError):
                    process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), _EXIT_SECONDS)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        if reader is not None:
            with contextlib.suppress(Exception):
                await reader
        log = b"".join(self._lines)[-LOG_BYTES:]
        self._lines.clear()
        return log
