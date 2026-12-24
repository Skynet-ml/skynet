"""A loopback git server that stands in for GitHub in tests."""

from __future__ import annotations

import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class SmartHttp(ThreadingHTTPServer):
    """Serve bare repositories with git's own smart HTTP backend, as GitHub does, and count what passes."""

    daemon_threads = True

    def __init__(self, root: Path) -> None:
        """Listen on a free loopback port.

        Args:
            root: The folder of the repositories.
        """
        super().__init__(("127.0.0.1", 0), SmartHttpCall)
        self.root = root
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.moved = 0
        self.authorizations: list[str | None] = []


class SmartHttpCall(BaseHTTPRequestHandler):
    """Pass one request to ``git http-backend``."""

    server: Any

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the test output clean.

        Args:
            format: Unused.
            *args: Unused.
        """

    def _body(self) -> bytes:
        """Read the request body; git sends a large one in chunks.

        Returns:
            The body.
        """
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b""
        while size := int(self.rfile.readline(), 16):
            body += self.rfile.read(size)
            self.rfile.readline()
        self.rfile.readline()
        return body

    def do_GET(self) -> None:
        """Answer one request."""
        path, _, query = self.path.partition("?")
        body = self._body()
        environment = {
            **os.environ,
            "GIT_PROJECT_ROOT": str(self.server.root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
            "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
            "REQUEST_METHOD": self.command,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(body)),
        }
        answer = subprocess.run(
            ["git", "http-backend"], input=body, env=environment, capture_output=True, check=False
        ).stdout
        self.server.moved += len(body) + len(answer)
        self.server.authorizations.append(self.headers.get("Authorization"))
        head, _, data = answer.partition(b"\r\n\r\n")
        fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        self.send_response(int(fields.pop("Status", "200").split()[0]))
        for name, value in fields.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET  # noqa: N815
