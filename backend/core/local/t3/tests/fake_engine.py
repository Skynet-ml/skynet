"""A stand-in for the engine process. The tests run it with Python in the place of Node.

Its data folder controls it: ``exit-code`` makes it end at once, and it writes there each start with its environment
(``starts``) and each request with its headers (``requests``).
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SETTINGS = json.loads(sys.stdin.readline())
DATA = Path(SETTINGS["t3"]["baseDir"])
STOPPED = threading.Event()


def note(name: str, value: object) -> None:
    """Add one line of JSON to a file in the data folder.

    Args:
        name: The file's name.
        value: The value.
    """
    with (DATA / name).open("a") as file:
        file.write(json.dumps(value) + "\n")


class Handler(BaseHTTPRequestHandler):
    """Answers like the engine: one result, an error, or lines."""

    def log_message(self, format: str, *args: object) -> None:
        """Keep stderr empty.

        Args:
            format: The text.
            *args: Its values.
        """

    def answer(self) -> None:
        """Answer one request."""
        body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        note("requests", {"path": self.path, "headers": dict(self.headers), "body": body})
        if self.headers["authorization"] != f"Bearer {SETTINGS['token']}":
            self.reply(401, {"error": {"code": "unauthorized", "message": "No."}})
        elif self.path.startswith("/v1/watch/guestLinks/"):
            waiting = [{"id": "m1", "text": "Hello", "submittedAt": "", "files": []}]
            self.lines({"type": "value", "value": {"enabled": True, "link": {"guestName": "Ada", "waiting": waiting}}})
        elif self.path.startswith("/v1/watch/"):
            self.lines({"type": "value", "value": []})
        elif self.path == "/v1/stream/broken":
            self.lines({"type": "connection"}, {"type": "error", "error": {"code": "refused", "message": "Bad."}})
        elif self.path == "/v1/stream/missing":
            self.reply(404, {"error": {"code": "not_found", "message": "No chat.", "reason": "gone"}})
        elif self.path in (
            "/v1/providers/signIn",
            "/v1/git/run",
            "/v1/devices/openScreen",
            "/v1/deviceTools/openEvents",
            "/v1/browser/openView",
        ):
            self.lines({"type": "session", "id": "s-1"})
        elif self.path == "/v1/visuals/watchTheme":
            self.lines({"type": "value", "value": True})
        elif self.path == "/v1/secretSources/read":
            references, _ = json.loads(body)
            values = [None if "locked" in row["reference"] else "made-up-7731" for row in references]
            self.reply(200, {"result": [{"value": value, "source": "work"} for value in values]})
        elif self.path == "/v1/turns/stop":
            self.reply(409, {"error": {"code": "refused", "message": "No turn.", "reason": "idle"}})
        elif self.path == "/v1/usage/redeemReset":
            account = json.loads(body)[0]
            self.reply(200, {"result": {"outcome": "noCredit" if account == "codex" else "reset", "warning": None}})
        elif self.path == "/v1/sshComputers/openWslFolder":
            folder = json.loads(body)[0]["folder"]
            in_wsl = folder if folder.startswith("\\\\") else "\\\\wsl.localhost\\Ubuntu\\mnt\\c\\app"
            self.reply(200, {"result": {"environmentId": "e1", "name": "Ubuntu", "project": "p1", "folder": in_wsl}})
        else:
            self.reply(200, {"result": {"path": self.path, "args": json.loads(body)}})

    do_GET = do_POST = answer  # noqa: N815 -- the names that ``http.server`` calls

    def reply(self, status: int, value: object) -> None:
        """Send JSON.

        Args:
            status: The HTTP status.
            value: The body.
        """
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def lines(self, *values: dict[str, object]) -> None:
        """Send lines. The stream stays open after them, except after an error.

        Args:
            *values: The lines.
        """
        self.send_response(200)
        self.end_headers()
        for value in values:
            self.wfile.write(json.dumps(value).encode() + b"\n")
            self.wfile.flush()
        if values[-1]["type"] != "error":
            STOPPED.wait()


note("starts", {"pid": os.getpid(), "env": dict(os.environ), "settings": SETTINGS})
if (DATA / "exit-code").exists():
    sys.exit(int((DATA / "exit-code").read_text()))
server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
print(json.dumps({"event": "ready", "port": server.server_port}), flush=True)
sys.stdin.read()
STOPPED.set()
