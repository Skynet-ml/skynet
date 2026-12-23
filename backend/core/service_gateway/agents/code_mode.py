"""Let the model call its tools from one script instead of one reply at a time.

With code mode on, the model gets one ``run_code`` tool in place of most tool
schemas. It writes JavaScript that calls the tools as functions, so reads
overlap, a loop needs no model call per step, and only what the script prints
or returns enters the context.

* **Where the code runs.** In a QuickJS WebAssembly machine inside the turn's
  Pi process (``pi_extensions/skynet-code-mode.ts``), on hosted and on desktop.
  It has no files, network, environment, timers or modules. Its only way out is
  a tool call that comes back here through the turn's bridge.
* **What a nested call may do.** The same as a direct call: it runs the
  program's own tool object, so the chat mode, the approval card, the
  auto-review and the audit rows apply. Tools that ask the user stay direct.
* **Order.** Read-only calls overlap. A write waits for every earlier call and
  runs alone.
* **Fallback.** The model sees ``run_code`` only after the extension reports
  that the machine works. Without that report the turn keeps its normal tools.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import Awaitable, Callable, Collection
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from dspy.adapters.base import _tool_result_content

from .deferred_tools import CORE_TOOLS, _score
from .pi_bridge import joined_turn_stop, turn_stopped
from .read_only_tools import READ_ONLY_TOOLS
from .repo_browser import script_reads

RUN_CODE_TOOL = "run_code"
# The ``kind`` of the script's chat row; its nested rows name it as their parent.
CODE_ROW_KIND = "code"

# Both limits hold twice: the extension gets them from here and keeps a call past them from becoming
# a request, and this module refuses what still arrives. Searches count too.
MAX_CALLS = 100
MAX_CONCURRENT_CALLS = 8
# The time that a script waits for the user does not count toward either limit.
SCRIPT_SECONDS = 600.0
# How long a script may compute with no tool call open; a longer time is an endless loop.
COMPUTE_SECONDS = 30.0
MAX_OUTPUT_CHARS = 24_000
# A longer list costs more on every request than a search does on some turns.
_DECLARATION_CHARS = 8_000
_SEARCH_RESULTS = 8
_TICK_SECONDS = 0.25
_CANCEL_WAIT_SECONDS = 12.0

_DESCRIPTION = """\
Run a JavaScript script that calls your tools. Use it for every task that needs more than one tool call, and to \
filter a large result. Call a tool directly only when it is in your tool list.

Rules for the script:
- It is the body of an async function. Use `await`, and end with `return value`. `text(value)` and `console.log` \
also print. You see only what the script returns or prints, so return the facts that you need, not whole results.
- `tools.name({...})` calls a tool and gives its result: a string, or the parsed value of a JSON result. The result \
types are not declared, so look at a small sample before you depend on a shape.
- Start independent reads together with `await Promise.all([...])`. Calls that change something run one at a time, \
in the order you start them. Await every call: a call that is still open when the script ends is cancelled.
- A failed or declined call throws an Error. Catch it, or use `Promise.allSettled`, when the other results still \
matter. Never repeat a call that the user declined.
- There are no files, network, modules, timers or environment. Only the tools reach the outside.
- Variables end with the script. `store(key, value)` keeps JSON data for a later script of this turn, and \
`load(key)` reads it.
- A script may make {calls} calls and run {minutes} minutes.
- Where your instructions name a tool that is not in your tool list, call it here as `tools.name({...})`.

Tools:
"""

_CHECK_FIRST = "A call that is ok took effect. For a call that may have taken effect, check the present state before you repeat it."

_MORE_TOOLS = """

More tools, by name only. `await tools.search_tools({query: "words or exact names"})` returns their declarations; \
print them before you call one:
"""


@dataclass
class _Call:
    """One tool call that a script made."""

    script: _Script
    seq: int
    name: str
    # waiting, running, ok, error, skipped (it never started) or unsure (it was interrupted).
    state: str = "waiting"
    asks_user: bool = False
    # The stop came while the call waited for the user; an approval in that moment clears it.
    held: bool = False
    # Set by a ``tool_end`` with an error status: some tools return their error as a value.
    failed: bool = False
    work: asyncio.Future[Any] | None = None

    @property
    def open(self) -> bool:
        """Report whether the call did not end yet.

        Returns:
            ``True`` while it waits or runs.
        """
        return self.state in ("waiting", "running")

    @property
    def reads(self) -> bool:
        """Report whether the call may overlap other reads.

        Returns:
            ``True`` for a read-only tool.
        """
        return self.name in READ_ONLY_TOOLS

    def interrupt(self) -> None:
        """Set the end state of a call that a stop kept from its own end."""
        if self.open:
            self.state = "skipped" if self.state == "waiting" or self.held else "unsure"

    def report(self) -> str:
        """Say what became of the call, for the model.

        Returns:
            The tool's name and what happened.
        """
        if self.state == "skipped":
            return f"{self.name} did not run"
        if self.state == "unsure":
            return f"{self.name} {'was interrupted' if self.reads else 'may have taken effect'}"
        return f"{self.name} {self.state}"


@dataclass
class _Script:
    """One run of ``run_code``."""

    id: str
    loop: asyncio.AbstractEventLoop
    calls: dict[int, _Call] = field(default_factory=dict)
    # Tells the tool threads of this script, and no others, to give up.
    stop: threading.Event = field(default_factory=threading.Event)
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    searches: int = 0
    # Why the script had to stop: the text for the model, and the state that the chat row words itself.
    reason: str = ""
    stopped_as: str = ""
    ended: bool = False

    def halt(self, reason: str, stopped_as: str) -> None:
        """Stop the script and every call that is still open.

        Args:
            reason: What the model reads.
            stopped_as: The row's state: ``declined``, ``time`` or ``compute``.
        """
        if self.reason or self.ended:
            return
        self.reason, self.stopped_as = reason, stopped_as
        self.stop_open()

    def stop_open(self) -> None:
        """Stop the calls that did not end.

        A call that did not start is cancelled. A running one sees the stop
        signal and ends by itself, because a cancel would lose the result of
        a change that took effect.
        """
        self.stop.set()
        for call in self.calls.values():
            if call.open and call.work is not None:
                call.held = call.asks_user
                if call.held or call.state == "waiting":
                    call.work.cancel()

    def cancel_open(self) -> None:
        """Cancel every call that did not end, when nothing waits for its result."""
        self.stop_open()
        for call in self.calls.values():
            if call.open and call.work is not None:
                call.work.cancel()

    def may_start(self, call: _Call) -> bool:
        """Report whether a call's turn came.

        Two requests can arrive in the wrong order, so a call also waits
        until every call before it arrived.

        Args:
            call: The waiting call.

        Returns:
            Whether it can run now.
        """
        if any(seq not in self.calls for seq in range(call.seq)):
            return False
        before = [other for other in self.calls.values() if other.seq < call.seq and other.open]
        if not call.reads:
            return not before
        running = sum(other.state == "running" for other in self.calls.values())
        return running < MAX_CONCURRENT_CALLS and all(other.reads for other in before)


_CURRENT: ContextVar[_Call | None] = ContextVar("code_mode_call", default=None)


def observe_calls(emit: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    """Wrap a turn's emitter so a script sees the events of its own calls.

    The events carry what the script needs and a tool's return value does not:
    whether the call failed, whether it waits for the user, and whether the
    user declined it. A turn without a script passes through unchanged.

    Args:
        emit: The turn's emitter.

    Returns:
        An emitter that also puts the script's id on its nested tool rows.
    """

    def observed(event: dict[str, Any]) -> None:
        """Send one event, after the script that caused it took note.

        Args:
            event: The stream event.
        """
        call = _CURRENT.get()
        data = event.get("data")
        if call is None or not isinstance(data, dict):
            emit(event)
            return
        kind = event.get("event")
        if kind in ("tool_start", "tool_end"):
            event = {**event, "data": {**data, "parent_id": call.script.id}}
        if kind == "tool_end":
            call.failed = data.get("status") == "error"
        call.asks_user = kind == "pending_approval" or (
            call.asks_user and kind not in ("approval_resolved", "tool_end")
        )
        if kind == "approval_resolved" and data.get("approved"):
            call.held = False
        emit(event)
        if kind == "approval_resolved" and data.get("approved") is False and not data.get("note"):
            # A decline with a note answers that one call; without one the user wants the work to stop.
            reason = f"The user declined {call.name}, and that stopped the script. Do not try the call again."
            call.script.loop.call_soon_threadsafe(lambda: call.script.halt(reason, "declined"))

    return observed


class CodeMode:
    """The ``run_code`` tool of one turn."""

    def __init__(self, emit: Callable[[dict[str, Any]], None], direct: Collection[str]) -> None:
        """Start with no script and no tools.

        Args:
            emit: Sends one stream event.
            direct: The tools that the model must call itself, never from a script.
        """
        self._emit = emit
        self._direct = frozenset(direct) | {RUN_CODE_TOOL}
        self._specs: dict[str, dict[str, Any]] = {}
        self._declarations: dict[str, str] = {}
        self._scripts: dict[str, _Script] = {}
        self._run_tool: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None
        self._offer: Callable[[dict[str, Any], frozenset[str]], None] | None = None

    def bind(
        self,
        specs: list[dict[str, Any]],
        run_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
        offer: Callable[[dict[str, Any], frozenset[str]], None],
    ) -> None:
        """Take the turn's tools.

        Args:
            specs: One ``{name, description, parameters}`` function spec per tool.
            run_tool: Runs one tool through the turn's normal path and returns its value.
            offer: Shows the model ``run_code`` in place of the named tools.
        """
        self._specs = {spec["name"]: spec for spec in specs if spec["name"] not in self._direct}
        self._run_tool = run_tool
        self._offer = offer

    async def step(self, body: dict[str, Any]) -> dict[str, Any]:
        """Answer one request of the extension.

        Args:
            body: ``{step, ...}``.

        Returns:
            The JSON body, with ``ok``.
        """
        name = body.get("step")
        if name == "tools":
            return {"ok": True, "tools": list(self._specs.values())}
        if name == "ready":
            return self._ready(body["tools"])
        if name == "start":
            return self._start(str(body["run"]), str(body.get("title") or ""), str(body.get("code") or ""))
        script = self._scripts.get(str(body.get("run")))
        if script is None:
            return {"ok": False, "error": "This script does not run."}
        if name == "watch":
            return await self._watch(script)
        if name == "search":
            script.searches += 1
            if script.searches > MAX_CALLS:
                return {"ok": False, "error": _limit_text()}
            return {"ok": True, "value": self._search(str(body.get("query") or ""))}
        if name == "call":
            args = body["args"] if isinstance(body.get("args"), dict) else {}
            return await self._call(script, int(body["seq"]), str(body.get("name")), args)
        if name == "end":
            return await self._end(script, body)
        return {"ok": False, "error": f"Unknown step: {name}"}

    def close(self) -> None:
        """End the rows of scripts that a stopped turn left open."""
        for script in list(self._scripts.values()):
            script.cancel_open()
            self._finish(script, "stopped", "", {"state": "stopped"})

    def _ready(self, tools: list[dict[str, str]]) -> dict[str, Any]:
        """Switch the model to ``run_code``, now that the machine works.

        Args:
            tools: ``{name, js, text}`` per tool that a script can call: its
                name, its name in the script, and its declaration.

        Returns:
            ``run_code``'s spec for Pi, and the limits that the extension keeps.
        """
        known = [tool for tool in tools if tool["name"] in self._specs]
        if not known or self._offer is None:
            return {"ok": False, "error": "No tool can run in a script."}
        self._declarations = {tool["name"]: tool["text"] for tool in known}
        small = sum(len(tool["text"]) for tool in known) <= _DECLARATION_CHARS
        shown = [tool for tool in known if small or tool["name"] in CORE_TOOLS]
        # Not str.format: the text shows JavaScript, which is full of braces.
        description = _DESCRIPTION.replace("{calls}", str(MAX_CALLS))
        description = description.replace("{minutes}", f"{SCRIPT_SECONDS / 60:.0f}") + "\n".join(
            tool["text"] for tool in shown
        )
        if names := [tool["js"] for tool in known if tool not in shown]:
            description += _MORE_TOOLS + ", ".join(names)
        spec = {
            "name": RUN_CODE_TOOL,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "What the script does, in a few words, in the user's language. The user sees it.",
                    },
                    "code": {"type": "string", "description": "The JavaScript code."},
                },
                "required": ["title", "code"],
            },
        }
        self._offer(spec, frozenset(self._declarations))
        limits = {"calls": MAX_CALLS, "open": MAX_CONCURRENT_CALLS, "error": _limit_text()}
        return {"ok": True, "spec": spec, "limits": limits}

    def _search(self, query: str) -> str:
        """Find declarations of tools by name or by words.

        Args:
            query: Exact tool names, or words.

        Returns:
            The declarations, best match first.
        """
        words = re.findall(r"[^\W_]+", query.lower())
        exact = [name for name in re.findall(r"[\w-]+", query) if name in self._declarations]
        scores = {name: _score(self._specs[name], words) for name in self._declarations}
        ranked = sorted((name for name, score in scores.items() if score), key=lambda name: -scores[name])
        found = list(dict.fromkeys([*exact, *ranked[:_SEARCH_RESULTS]]))
        return "\n".join(self._declarations[name] for name in found) or "No tool matches. Use other words."

    def _start(self, run: str, title: str, code: str) -> dict[str, Any]:
        """Open a script and its chat row.

        Args:
            run: The script's id, which is also the row's id.
            title: What the script does.
            code: Its code, for the row.

        Returns:
            ``{"ok": True}``.
        """
        self._scripts[run] = _Script(id=run, loop=asyncio.get_running_loop())
        self._emit(
            {
                "event": "tool_start",
                "data": {
                    "id": run,
                    "tool": RUN_CODE_TOOL,
                    "reason": title,
                    "arguments": {"title": title, "code": code},
                    "kind": CODE_ROW_KIND,
                },
            }
        )
        return {"ok": True}

    async def _watch(self, script: _Script) -> dict[str, Any]:
        """Keep the script's clock until it ends or must stop.

        Args:
            script: The script.

        Returns:
            The reason to stop, or an empty reason when the script ended first.
        """
        total = idle = 0.0
        last = time.monotonic()
        while not script.reason and not script.ended:
            await asyncio.sleep(_TICK_SECONDS)
            now = time.monotonic()
            passed, last = now - last, now
            calls = [call for call in script.calls.values() if call.open]
            if any(call.asks_user for call in calls):
                continue
            total += passed
            idle = 0.0 if calls else idle + passed
            if total > SCRIPT_SECONDS:
                script.halt(f"The script ran longer than {SCRIPT_SECONDS:.0f} seconds.", "time")
            elif idle > COMPUTE_SECONDS:
                script.halt(f"The script computed for {COMPUTE_SECONDS:.0f} seconds with no tool call.", "time")
        return {"ok": True, "reason": script.reason}

    async def _call(self, script: _Script, seq: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run one tool call of a script.

        Args:
            script: The script.
            seq: The call's place in the script, from 0.
            name: The tool.
            args: Its arguments.

        Returns:
            ``{"ok": True, "value": ...}``, or the error that the script throws.
        """
        if seq >= MAX_CALLS:
            # Not kept: a script can try again without end, and no later call can start.
            return {"ok": False, "error": _limit_text()}
        call = script.calls[seq] = _Call(script=script, seq=seq, name=name)
        problem = ""
        if script.reason or script.ended:
            problem, call.state = "The script stopped before this call.", "skipped"
        elif name not in self._declarations:
            problem, call.state = f"{name} cannot run in a script.", "error"
        if problem:
            await self._notify(script)
            return {"ok": False, "error": problem}
        call.work = asyncio.ensure_future(self._invoke(call, args))
        try:
            await asyncio.wait({call.work})
        except asyncio.CancelledError:
            call.work.cancel()
            await asyncio.wait({call.work}, timeout=_CANCEL_WAIT_SECONDS)
            raise
        finally:
            call.interrupt()
            await self._notify(script)
        if call.work.cancelled():
            return {"ok": False, "error": script.reason or "The script ended before this call did."}
        return call.work.result()

    async def _notify(self, script: _Script) -> None:
        """Wake the calls that wait for their turn.

        Args:
            script: The script.
        """
        async with script.changed:
            script.changed.notify_all()

    async def _invoke(self, call: _Call, args: dict[str, Any]) -> dict[str, Any]:
        """Wait for the call's turn and run its tool.

        Args:
            call: The call.
            args: Its arguments.

        Returns:
            The reply for the script.
        """
        script = call.script
        await self._notify(script)
        async with script.changed:
            await script.changed.wait_for(lambda: script.may_start(call))
            if turn_stopped():
                call.state = "skipped"
                return {"ok": False, "error": "The turn stopped before this call."}
            call.state = "running"
        assert self._run_tool is not None
        _CURRENT.set(call)
        script_reads.set(True)
        try:
            with joined_turn_stop(script.stop):
                value = await self._run_tool(call.name, args)
        except Exception as error:
            call.state = "unsure" if script.stop.is_set() else "error"
            return {"ok": False, "error": f"{call.name}: {error}"}
        plain = _plain(value)
        if call.failed:
            call.state = "unsure" if script.stop.is_set() else "error"
            detail = plain.get("error") if isinstance(plain, dict) else None
            return {"ok": False, "error": f"{call.name}: {_text(detail or plain)}"}
        call.state = "ok"
        return {"ok": True, "value": plain}

    async def _end(self, script: _Script, outcome: dict[str, Any]) -> dict[str, Any]:
        """Close a script and write what the model reads.

        Args:
            script: The script.
            outcome: ``{ok, value, error, output, unsent}`` from the machine.
                ``unsent`` names the calls that never became a request.

        Returns:
            ``{ok, text}`` or ``{ok, error}`` for Pi.
        """
        open_calls = [call for call in script.calls.values() if call.open]
        script.ended = True
        script.stop_open()
        if works := {call.work for call in open_calls if call.work is not None}:
            _, late = await asyncio.wait(works, timeout=_CANCEL_WAIT_SECONDS)
            for work in late:
                work.cancel()
        for call in open_calls:
            call.interrupt()
        unsent = [f"{name} did not run" for name in (outcome.get("unsent") or [])[:MAX_CALLS]]
        printed = [str(part) for part in outcome.get("output") or []]
        value = outcome.get("value") if outcome.get("ok") else None
        text = "\n".join(printed if value is None else [*printed, _text(value)]).strip()
        if outcome.get("ok") and not script.reason:
            text = text or "The script ended and showed nothing. Return or print the facts that you need."
            if missed := [*(call.report() for call in open_calls), *unsent]:
                text += f"\n\nThe script did not wait for these calls: {', '.join(missed)}. {_CHECK_FIRST}"
            text = _cut(text)
            self._finish(script, "ok", text, _row_outcome("ok", printed, value))
            return {"ok": True, "text": text}
        error = str(outcome.get("error") or "The script failed.")
        parts = [script.reason or error]
        if text:
            parts.append(f"Printed before that:\n{text}")
        if ran := [*(call.report() for _, call in sorted(script.calls.items())), *unsent]:
            parts.append(f"Calls of the script, in order: {', '.join(ran)}. {_CHECK_FIRST}")
        state = script.stopped_as or ("stopped" if turn_stopped() else "limit" if _limit_text() in error else "error")
        message = _cut("\n\n".join(parts))
        row = _row_outcome(state, printed, None, error if state == "error" else "")
        self._finish(script, "stopped" if state in ("declined", "stopped") else "error", message, row)
        return {"ok": False, "error": message}

    def _finish(self, script: _Script, status: str, result: str, outcome: dict[str, Any]) -> None:
        """End the script's chat row once.

        Args:
            script: The script.
            status: ``ok``, ``error`` or ``stopped``.
            result: What the model read. The chat keeps it for the history and never shows it.
            outcome: What the row shows (:func:`_row_outcome`).
        """
        script.ended = True
        if self._scripts.pop(script.id, None) is None:
            return
        self._emit(
            {
                "event": "tool_end",
                "data": {
                    "id": script.id,
                    "tool": RUN_CODE_TOOL,
                    "status": status,
                    "result": result,
                    "outcome": outcome,
                },
            }
        )


def _limit_text() -> str:
    """Say that a script used up its calls.

    Returns:
        The error that the script gets.
    """
    return f"The script reached its limit of {MAX_CALLS} calls. Do the rest in another script."


def _row_outcome(state: str, printed: list[str], value: Any, error: str = "") -> dict[str, Any]:
    """Build what the chat row shows of a script's end.

    The text for the model holds orders and joins all parts, so the row gets
    the state as a code, which the chat words itself, and each part alone.

    Args:
        state: ``ok``, ``declined``, ``time``, ``limit``, ``stopped`` or ``error``.
        printed: What the script printed.
        value: What it returned, or ``None``.
        error: The script's own error text.

    Returns:
        ``{state, output, error?, cut?}``. ``cut`` says that a part is missing or shorter.
    """
    outcome: dict[str, Any] = {"state": state}
    output: list[Any] = []
    left = MAX_OUTPUT_CHARS
    for part in [*printed, *([] if value is None else [value])]:
        text = _text(part)
        if len(text) > left:
            outcome["cut"] = True
            # Half of a JSON value is no value, so only text is shortened.
            if left and not text.lstrip().startswith(("{", "[")):
                output.append(text[:left])
            break
        output.append(part)
        left -= len(text)
    if output:
        outcome["output"] = output
    if error:
        outcome["error"] = error[:MAX_OUTPUT_CHARS]
    return outcome


def _plain(value: Any) -> Any:
    """Turn a tool's value into what the script gets.

    Args:
        value: The tool's return value.

    Returns:
        JSON data, or a string that is no JSON object or list. MCP tools
        send their data as JSON text.
    """
    content = _tool_result_content(value)
    if isinstance(value, str) and not content.lstrip().startswith(("{", "[")):
        return content
    try:
        return json.loads(content)
    except ValueError:
        return content


def _text(value: Any) -> str:
    """Write a value for the model.

    Args:
        value: JSON data.

    Returns:
        A string as it is, else its JSON text.
    """
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _cut(text: str) -> str:
    """Cut the middle out of a long output.

    Args:
        text: The output.

    Returns:
        The output, at most about :data:`MAX_OUTPUT_CHARS` long.
    """
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    half = MAX_OUTPUT_CHARS // 2
    note = (
        f"\n\n... ({len(text) - 2 * half} characters cut here. Return less: filter in the script, "
        "or keep the data with store() and print a part.) ...\n\n"
    )
    return text[:half] + note + text[-half:]


__all__ = ["CODE_ROW_KIND", "RUN_CODE_TOOL", "CodeMode", "observe_calls"]
