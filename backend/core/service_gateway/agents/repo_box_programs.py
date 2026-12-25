"""Run a repository's hooks and MCP servers inside the chat's sandbox.

The backend never imports a job from here to run it on its own machine: it
sends this file's source to the sandbox, where ``python3`` runs :func:`main`.
So the file uses only the standard library, and it stays valid for Python 3.9.

Everything that a hook or a server returns is untrusted. Each read has a size
limit, each wait has a time limit, and each program runs in its own process
group, which ends with the job.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Any

ANSWER = "SKYNET-ANSWER "
PROTOCOL = "2025-06-18"
OUTPUT_BYTES = 16_000
MESSAGE_BYTES = 4_000_000
RESULT_CHARS = 40_000
LIST_CHARS = 60_000
DESCRIPTION_CHARS = 1_000
SCHEMA_CHARS = 8_000
TOOLS_MAX = 100
PAGES_MAX = 10
_NAMES = re.compile(r"[\w|, -]*", re.ASCII)
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
# The process groups of this job, so its end also ends what they started.
_groups: list[int] = []


class ProgramError(Exception):
    """A server that cannot be used, with a text for the agent."""


def is_name_list(matcher: str) -> bool:
    """Tell whether a matcher only lists tool names, so no regular expression runs for it.

    Args:
        matcher: The matcher of a hook group.

    Returns:
        True for an empty matcher, ``*``, or names between ``|`` or commas.
    """
    return matcher.strip() == "*" or _NAMES.fullmatch(matcher) is not None


def named(matcher: str) -> list[str]:
    """Split a matcher that lists tool names.

    Args:
        matcher: The matcher.

    Returns:
        The names.
    """
    return [name.strip() for name in re.split(r"[|,]", matcher)]


def matches(matcher: str, tools: list[str]) -> bool:
    """Tell whether a hook group is for a tool.

    Args:
        matcher: The matcher of the group.
        tools: The names of the one tool that the repository's hooks can use. A hook can only stop a call, so one
            name that fits is enough.

    Returns:
        Whether the group's hooks run.

    Raises:
        ProgramError: For a pattern that is not valid.
    """
    # A real name can hold characters of a pattern or a list.
    if matcher.strip() in ("", "*") or matcher in tools:
        return True
    if is_name_list(matcher):
        return not set(tools).isdisjoint(named(matcher))
    try:
        return any(re.search(matcher, tool) for tool in tools)
    except (re.error, RecursionError, OverflowError):
        raise ProgramError(f"The matcher {matcher[:100]!r} is not valid, so its hooks did not run.") from None


def _drain(stream: Any, kept: bytearray, limit: int) -> None:
    """Read a stream to its end and keep only its start, so a flood never blocks or fills the memory.

    Args:
        stream: The pipe.
        kept: Takes the first bytes.
        limit: The most bytes to keep.
    """
    with contextlib.suppress(OSError, ValueError):
        while chunk := stream.read1(65_536):
            kept.extend(chunk[: max(limit - len(kept), 0)])


def _feed(stream: Any, data: bytes) -> None:
    """Write a program's input and close it.

    Args:
        stream: The pipe.
        data: The input.
    """
    with contextlib.suppress(OSError, ValueError):
        stream.write(data)
        stream.close()


def _kill(group: int) -> None:
    """End a process group.

    Args:
        group: The id of its first process.
    """
    with contextlib.suppress(OSError):
        os.killpg(group, signal.SIGKILL)


def run_hook(command: list[str], data: bytes, seconds: float) -> tuple[int | None, str, str]:
    """Run one hook command with its input.

    Args:
        command: The program and its arguments.
        data: The input for its stdin.
        seconds: The time limit.

    Returns:
        The exit code, or None after the time limit, and the start of its two outputs.
    """
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    _groups.append(process.pid)
    out, err = bytearray(), bytearray()
    readers = [
        threading.Thread(target=_drain, args=(process.stdout, out, OUTPUT_BYTES), daemon=True),
        threading.Thread(target=_drain, args=(process.stderr, err, OUTPUT_BYTES), daemon=True),
    ]
    for thread in [*readers, threading.Thread(target=_feed, args=(process.stdin, data), daemon=True)]:
        thread.start()
    code: int | None = None
    with contextlib.suppress(subprocess.TimeoutExpired):
        code = process.wait(max(seconds, 0.01))
    _kill(process.pid)
    for thread in readers:
        # A process that left the group can hold the pipe open.
        thread.join(1)
    return code, bytes(out).decode("utf-8", "replace"), bytes(err).decode("utf-8", "replace")


def _text(value: Any) -> str:
    """Return a value when it is text.

    Args:
        value: A value from a program's JSON.

    Returns:
        The text, or an empty string.
    """
    return value.strip() if isinstance(value, str) else ""


def _hook_argv(hook: dict[str, Any]) -> list[str]:
    """Build what starts a hook.

    Args:
        hook: The hook.

    Returns:
        A shell with the command, or the program itself when the hook gives its arguments.
    """
    if "args" not in hook:
        return ["/bin/bash", "-c", hook["command"]]
    return [text.replace("${CLAUDE_PROJECT_DIR}", str(Path.cwd())) for text in [hook["command"], *hook["args"]]]


def _decision(answer: dict[str, Any]) -> tuple[str | None, str, bool]:
    """Read a hook's JSON answer. It can only block: an approval in it has no effect.

    Args:
        answer: The answer.

    Returns:
        Why it blocks, or None, its text for the agent, and whether each decision in it is a known one.
    """
    given = answer.get("hookSpecificOutput")
    details = given if isinstance(given, dict) else {}
    texts = [_text(answer.get("systemMessage")), _text(details.get("additionalContext"))]
    if any(details.get(key) is not None for key in ("updatedInput", "updatedToolOutput", "updatedMCPToolOutput")):
        texts.append("A hook tried to change the call's input or result. Skynet does not use that.")
    text = "\n".join(filter(None, texts))
    reason = _text(details.get("permissionDecisionReason")) or _text(answer.get("reason")) or "The hook gave no reason."
    decision, permission, goes_on = answer.get("decision"), details.get("permissionDecision"), answer.get("continue")
    if goes_on is False:
        return _text(answer.get("stopReason")) or reason, text, True
    if decision == "block" or permission in ("deny", "ask"):
        return reason, text, True
    valid = (
        (given is None or isinstance(given, dict))
        and decision in (None, "approve")
        and permission in (None, "allow", "defer")
        and goes_on in (None, True)
    )
    return None, text, valid


def read_hook(code: int, out: str, err: str) -> tuple[str | None, str, str]:
    """Read what a hook decided.

    Args:
        code: The exit code.
        out: Its stdout.
        err: Its stderr.

    Returns:
        Why it blocks, or None, its text for the agent, and how the hook failed, if it did.
    """
    try:
        answer = json.loads(out) if out.lstrip().startswith("{") else {}
    except (ValueError, RecursionError):
        # A cut or broken answer can hold a block, so it is not taken as a yes.
        return (err.strip() if code == 2 else "") or "The hook's answer is not valid JSON or is too long.", "", ""
    blocked, text, valid = _decision(answer)
    if blocked is None and code == 2:
        blocked = err.strip() or out.strip() or "The hook gave no reason."
    failed = "" if valid else "A hook's answer has a decision that is not valid."
    if code not in (0, 2):
        failed = f"A hook failed with exit code {code}: {err.strip()[:500]}"
    return blocked, text, failed


def _try_hook(hook: dict[str, Any], data: bytes, seconds: float) -> tuple[str | None, str, str]:
    """Run one hook and read its decision.

    Args:
        hook: The hook.
        data: The input for its stdin.
        seconds: The time limit.

    Returns:
        The same as :func:`read_hook`.
    """
    if "problem" in hook:
        return None, "", hook["problem"]
    try:
        code, out, err = run_hook(_hook_argv(hook), data, seconds)
    except OSError as error:
        if "args" not in hook:
            # The sandbox has no shell, which is no failure of the hook, so the call must not run.
            raise
        return None, "", f"A hook could not start: {error}"[:500]
    if code is not None:
        return read_hook(code, out, err)
    slow = f"A hook did not end in {hook['timeout']:g} seconds"
    if hook["capped"]:
        # The hook's own limit is longer, so nobody knows what it decides.
        return f"{slow}, the longest time that Skynet gives a hook.", "", ""
    return None, "", f"{slow}, so it was stopped."


def run_hooks(job: dict[str, Any]) -> dict[str, Any]:
    """Run the hooks of one event in order, and stop at the first one that blocks.

    Args:
        job: The hook groups, the tool's names, the hook input and the time limits.

    Returns:
        ``blocked`` with the reason or None, the ``texts`` of the hooks, and ``complete``.
    """
    end = time.monotonic() + job["seconds"]
    data = json.dumps({**job["input"], "cwd": os.path.normpath(f"{Path.cwd()}/{job['folder']}")}).encode()
    texts: list[str] = []
    for group in job["groups"]:
        hooks = group["hooks"]
        try:
            if not matches(group["matcher"], job["tools"]):
                continue
        except ProgramError as error:
            hooks = [{"problem": str(error), "strict": any(hook["strict"] for hook in hooks)}]
        for hook in hooks:
            left = end - time.monotonic()
            if left <= 0:
                return {"blocked": None, "texts": texts, "complete": False}
            blocked, text, failed = _try_hook(hook, data, min(hook.get("timeout", left), left))
            if end <= time.monotonic():
                # The event's limit can cut a hook before its own limit, so its failure says nothing.
                return {"blocked": blocked, "texts": texts, "complete": False}
            if failed and hook["strict"] and blocked is None:
                blocked, failed = f"{failed.rstrip('.')}. The hook's onFailure setting makes that a block.", ""
            texts += filter(None, (text, failed))
            if blocked is not None:
                return {"blocked": blocked, "texts": texts, "complete": True}
    return {"blocked": None, "texts": texts, "complete": True}


def expand(value: Any) -> Any:
    """Fill ``${NAME}`` and ``${NAME:-default}`` from this job's own environment, which holds no secret.

    Args:
        value: A value of a server's configuration.

    Returns:
        The value with the variables filled.

    Raises:
        ProgramError: For a variable with no value and no default.
    """

    def fill(found: re.Match[str]) -> str:
        """Return the value of one variable.

        Args:
            found: The match.

        Returns:
            The value.

        Raises:
            ProgramError: When it has none.
        """
        name, default = found.groups()
        known = os.environ.get(name) or default
        if known is None:
            raise ProgramError(f"it needs the variable {name}, which Skynet does not give to repository programs")
        return known

    if isinstance(value, str):
        return _VARIABLE.sub(fill, value)
    if isinstance(value, list):
        return [expand(item) for item in value]
    if isinstance(value, dict):
        return {key: expand(item) for key, item in value.items()}
    return value


class StdioLink:
    """One server process that talks JSON lines on its stdin and stdout."""

    def __init__(self, spec: dict[str, Any]) -> None:
        """Start the server.

        Args:
            spec: Its configuration.
        """
        self._lines: queue.Queue[bytes | None] = queue.Queue(maxsize=20)
        self._errors = bytearray()
        self._process = subprocess.Popen(
            [spec["command"], *spec["args"]],
            env={**os.environ, **spec["env"]},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        _groups.append(self._process.pid)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=_drain, args=(self._process.stderr, self._errors, 2_000), daemon=True).start()

    def _read(self) -> None:
        """Queue the server's lines until its output ends or one line is too long."""
        stream: Any = self._process.stdout
        with contextlib.suppress(OSError, ValueError):
            while line := stream.readline(MESSAGE_BYTES):
                if not line.endswith(b"\n"):
                    break
                self._lines.put(line)
        self._lines.put(None)

    def send(self, message: dict[str, Any]) -> None:
        """Write one message.

        Args:
            message: The JSON-RPC message.
        """
        stream: Any = self._process.stdin
        stream.write(json.dumps(message).encode() + b"\n")
        stream.flush()

    def exchange(self, message: dict[str, Any], end: float) -> dict[str, Any]:
        """Send a request and wait for its answer.

        Args:
            message: The JSON-RPC request.
            end: The ``time.monotonic()`` of the deadline.

        Returns:
            The answer.

        Raises:
            ProgramError: When the server ends or does not answer in time.
        """
        self.send(message)
        while True:
            try:
                line = self._lines.get(timeout=max(end - time.monotonic(), 0.01))
            except queue.Empty:
                raise ProgramError("it did not answer in time") from None
            if line is None:
                detail = bytes(self._errors).decode("utf-8", "replace").strip()
                raise ProgramError(f"it ended without an answer. {detail}".strip())
            answer = _message(line)
            if "method" in answer and "id" in answer:
                # The client offers the server nothing, so it only answers a ping.
                known = {"result": {}} if answer["method"] == "ping" else {"error": {"code": -32601, "message": "No"}}
                self.send({"jsonrpc": "2.0", "id": answer["id"], **known})
            elif answer.get("id") == message["id"]:
                return answer


class HttpLink:
    """One server that answers HTTP posts, as the chat's network level allows."""

    def __init__(self, spec: dict[str, Any]) -> None:
        """Keep the address.

        Args:
            spec: Its configuration.

        Raises:
            ProgramError: For an address that is not HTTP.
        """
        if not spec["url"].lower().startswith(("http://", "https://")):
            raise ProgramError("its url is not an HTTP address")
        self._url = spec["url"]
        self._headers = {
            **spec["headers"],
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
        }

    def _post(self, message: dict[str, Any], seconds: float) -> Any:
        """Send one message.

        Args:
            message: The JSON-RPC message.
            seconds: The time limit of each read.

        Returns:
            The open response.
        """
        request = urllib.request.Request(
            self._url, data=json.dumps(message).encode(), headers=self._headers, method="POST"
        )
        response = urllib.request.urlopen(request, timeout=max(seconds, 0.01))
        if session := response.headers.get("Mcp-Session-Id"):
            self._headers["Mcp-Session-Id"] = session
        return response

    def send(self, message: dict[str, Any]) -> None:
        """Send a message that gets no answer.

        Args:
            message: The JSON-RPC message.
        """
        self._post(message, 10).close()

    def exchange(self, message: dict[str, Any], end: float) -> dict[str, Any]:
        """Send a request and read its answer, plain or as an event stream.

        Args:
            message: The JSON-RPC request.
            end: The ``time.monotonic()`` of the deadline.

        Returns:
            The answer.

        Raises:
            ProgramError: When no answer comes.
        """
        with self._post(message, end - time.monotonic()) as response:
            if "text/event-stream" not in (response.headers.get("Content-Type") or ""):
                return _message(response.read(MESSAGE_BYTES))
            data: list[bytes] = []
            size = 0
            while size < MESSAGE_BYTES and time.monotonic() < end and (line := response.readline(MESSAGE_BYTES)):
                size += len(line)
                if line.startswith(b"data:"):
                    data.append(line[5:].strip())
                elif not line.strip() and data:
                    answer = _message(b"\n".join(data))
                    data = []
                    if answer.get("id") == message["id"] and "method" not in answer:
                        return answer
        raise ProgramError("it did not answer in time")


def _message(raw: bytes) -> dict[str, Any]:
    """Read one JSON-RPC message.

    Args:
        raw: The bytes.

    Returns:
        The message; an empty one for anything that is not a JSON object.
    """
    try:
        message = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return message if isinstance(message, dict) else {}


class Server:
    """An open connection to one server."""

    def __init__(self, spec: dict[str, Any], end: float) -> None:
        """Start or reach the server, and say hello.

        Args:
            spec: Its configuration.
            end: The ``time.monotonic()`` of the deadline.
        """
        filled = expand(spec)
        self._link: StdioLink | HttpLink = HttpLink(filled) if "url" in filled else StdioLink(filled)
        self._end = end
        self._id = 0
        self.ask(
            "initialize",
            {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "skynet", "version": "1"}},
        )
        self._link.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def ask(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request.

        Args:
            method: The method.
            params: Its parameters.

        Returns:
            The result.

        Raises:
            ProgramError: When the server refuses the request.
        """
        self._id += 1
        answer = self._link.exchange({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}, self._end)
        result = answer.get("result")
        if not isinstance(result, dict):
            error = answer.get("error")
            detail = _text(error.get("message")) if isinstance(error, dict) else ""
            raise ProgramError(f"it refused {method}. {detail[:1_000]}".strip())
        return result

    def tools(self) -> list[dict[str, Any]]:
        """List the server's tools.

        Returns:
            The name, description and input schema of each tool, each with a size limit.
        """
        found: list[dict[str, Any]] = []
        params: dict[str, Any] = {}
        for _ in range(PAGES_MAX):
            page = self.ask("tools/list", params)
            listed = page.get("tools")
            for tool in listed if isinstance(listed, list) else []:
                if isinstance(tool, dict) and _text(tool.get("name")):
                    schema = tool.get("inputSchema")
                    fits = len(json.dumps(schema)) <= SCHEMA_CHARS
                    found.append(
                        {
                            "name": tool["name"][:200],
                            "description": _text(tool.get("description"))[:DESCRIPTION_CHARS],
                            "inputSchema": schema if fits else "too large to show",
                        }
                    )
            cursor = page.get("nextCursor")
            if not cursor or len(found) >= TOOLS_MAX:
                break
            params = {"cursor": cursor}
        return found[:TOOLS_MAX]


def _reached(work: Any) -> Any:
    """Turn each way a server can fail into one error.

    Args:
        work: Uses the server.

    Returns:
        Its result.

    Raises:
        ProgramError: When the server failed.
    """
    try:
        return work()
    except ProgramError:
        raise
    except urllib.error.HTTPError as error:
        raise ProgramError(f"it answered with HTTP {error.code}") from None
    except Exception as error:
        raise ProgramError(f"it did not start or cannot be reached ({type(error).__name__}: {error})") from None


def list_tools(job: dict[str, Any]) -> dict[str, Any]:
    """List the tools of each server, all at the same time.

    Args:
        job: The servers by name, and the time limit.

    Returns:
        ``servers``: the tools or the problem of each one.
    """
    end = time.monotonic() + job["seconds"]
    found: dict[str, Any] = {}

    def look(name: str, spec: dict[str, Any]) -> None:
        """List one server.

        Args:
            name: Its name.
            spec: Its configuration.
        """
        try:
            found[name] = {"tools": _reached(lambda: Server(spec, end).tools())}
        except ProgramError as error:
            found[name] = {"problem": str(error)}

    threads = [threading.Thread(target=look, args=item, daemon=True) for item in job["servers"].items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(end - time.monotonic(), 0) + 1)
    late = {"problem": "it did not answer in time"}
    # A copy, because a late thread can still add to ``found``.
    servers = {name: found.get(name, late) for name in job["servers"]}
    share = LIST_CHARS // max(len(servers), 1)
    for name, listed in servers.items():
        left, kept = share, []
        for tool in listed.get("tools", []):
            left -= len(json.dumps(tool, ensure_ascii=False))
            if left < 0:
                servers[name] = {"tools": kept, "cut": f"{len(listed['tools']) - len(kept)} more tools are not shown"}
                break
            kept.append(tool)
    return {"servers": servers}


def call_tool(job: dict[str, Any]) -> dict[str, Any]:
    """Call one tool of one server.

    Args:
        job: The server's configuration, the tool, its arguments and the time limit.

    Returns:
        The ``text`` and ``failed``, or the ``problem``.
    """
    end = time.monotonic() + job["seconds"]
    try:
        result = _reached(
            lambda: Server(job["server"], end).ask("tools/call", {"name": job["tool"], "arguments": job["arguments"]})
        )
    except ProgramError as error:
        return {"problem": str(error)}
    parts = []
    content = result.get("content")
    for item in content if isinstance(content, list) else []:
        if not isinstance(item, dict):
            continue
        resource = item.get("resource")
        if item.get("type") == "text":
            parts.append(_text(item.get("text")))
        elif isinstance(resource, dict) and isinstance(resource.get("text"), str):
            parts.append(resource["text"])
        else:
            parts.append(f"[{str(item.get('type'))[:50]} content is not shown]")
    if not parts and "structuredContent" in result:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n\n".join(parts)
    if len(text) > RESULT_CHARS:
        text = f"{text[:RESULT_CHARS]}\n[The result was cut at {RESULT_CHARS} characters.]"
    return {"text": text, "failed": result.get("isError") is True}


JOBS = {"hooks": run_hooks, "list": list_tools, "call": call_tool}


def _late(_signal: int, _frame: Any) -> None:
    """End a job that a stuck read or pattern holds.

    Args:
        _signal: Unused.
        _frame: Unused.

    Raises:
        TimeoutError: Always.
    """
    raise TimeoutError("the job did not end in time")


def main(packed: str) -> None:
    """Run one job, print its answer on one line, and end everything it started.

    Args:
        packed: The job as base64 of compressed JSON.
    """
    os.environ["CLAUDE_PROJECT_DIR"] = str(Path.cwd())
    job = json.loads(zlib.decompress(base64.b64decode(packed)))
    signal.signal(signal.SIGALRM, _late)
    signal.setitimer(signal.ITIMER_REAL, job["seconds"] + 5)
    try:
        answer = JOBS[job["job"]](job)
    except Exception as error:
        answer = {"broke": f"{type(error).__name__}: {error}"[:500]}
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for group in _groups:
            _kill(group)
    # Packed, so no text of a program can end the line or look like another answer.
    print("\n" + ANSWER + base64.b64encode(zlib.compress(json.dumps(answer).encode())).decode(), flush=True)
    # A thread that still waits for a server must not hold the job.
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[2])
