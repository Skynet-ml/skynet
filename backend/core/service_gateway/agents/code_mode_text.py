"""The texts of code mode: what the model reads about ``run_code``, and about the end of a script.

:mod:`.code_mode` runs the scripts. This module only turns facts into text, so
the size limits of a result and its layout are in one place.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from typing import Any

from dspy.adapters.base import _tool_result_content

MAX_OUTPUT_CHARS = 100_000
MAX_PART_CHARS = 30_000
# The chat row shows less than the model reads, and the saved chat stays small.
ROW_CHARS = 24_000
# The size of one record of a change: at most this many arguments, each cut to this length.
RECORD_ARGUMENTS = 4
RECORD_CHARS = 80
# What a stopped script tells about its finished calls.
REPORTED_CALLS = 30
_REPORT_CHARS = 24_000
# A cut keeps more of the start, where a listing or a file says what it is.
_HEAD_SHARE = 0.6
# Where a script finds the full text of an output that was cut: ``file("code-output/<id>.txt")``.
OUTPUT_FOLDER = "code-output/"

CHECK_FIRST = "A call that is ok took effect. For a call that may have taken effect, check the present state before you repeat it."

_DESCRIPTION = """\
Run a JavaScript script that calls your tools as functions. Use it for every task that needs more than one tool \
call, and to filter a large result. Call a tool directly only when it is in your tool list.

Each script costs a full round trip to you, so write few scripts that do much. Gather more than you think you need: \
search, read all that the search finds, act and check in one script. Do not write a script for each step.

```js
const found = await Promise.all(["first words", "second words"].map((query) => searchTools(query)));
const [a, b] = await Promise.all([some_tool({ id: 1 }), some_tool({ id: 2 })]);
if (a.error) log("the first call failed", a.error);
({ found: found.flat().map((tool) => tool.name), b });
```

How a script runs:
- It is plain JavaScript with `await` at the top level. The value of the last expression is the result; \
`return` works too. `log(value)` shows more. `console.log` does not reach you: it goes to a buffer that \
`console.tail(n)` reads.
- Every tool below is a global function, also when it is not in your tool list. It takes one object. Where your \
instructions name a tool that is not in your tool list, call it here.
- A tool call that fails gives `{error}`; it does not throw. {connector_errors}When the user declines a call with no \
comment, the script stops. Never repeat a call that the user declined.
- Calls that start together overlap, also calls that change something. `await` one before the next when the order \
matters. Await every call: one that did not start when the script ends does not run.
- Top-level variables and functions stay for your later scripts in this chat, so keep data in variables and do not \
fetch it again. They are lost when the machine restarts or after {days} days; the result then says so.
- Limits: {calls} calls in a script, {open} at the same time, {minutes} minutes, and {compute} seconds of its own \
computing (`timeout` changes that). A result longer than {chars} characters is cut; the full text is then in a file \
that `file(path)` reads.
- There are no modules, network, environment or files outside the tools, and no Intl, URL or structuredClone. \
`toLocaleString` knows only en-US. Dates are in UTC.

Helpers:
- `searchTools(query, max)` finds tools and gives `[{name, call, description, input}]`. `describeTool(name)` gives \
the full text of one tool. `tools.list()` gives all names.
- `preview(value, size)` shortens a value. `sleep(ms)`, `setTimeout` and `setInterval` work.
{helpers}
Tools:
"""

_SHELL_HELPERS = """\
- `$(command, {cwd, timeout})` or `` $`command ${value}` `` runs a shell command and gives `{stdout, exitCode}`. The \
second form quotes each value. A command that still runs at `timeout` (milliseconds) also gives `running`, and \
`running()` lists these. Write a long text to a file with `write`, not with a here-document.
"""

_FILE_HELPERS = """\
- `file(path, {offset, limit})` gives a file's text with no line numbers. `write(path, text)` writes a whole file. \
`edit(path, oldText, newText)` replaces one exact part. These three throw when they fail.
"""


def tool_description(
    declarations: Sequence[str], names: Collection[str], connectors: int, limits: dict[str, int]
) -> str:
    """Write what the model reads about ``run_code``.

    Args:
        declarations: The TypeScript declaration of each tool that the text shows.
        names: The names of all tools that a script can call.
        connectors: How many connector tools only a search shows.
        limits: The numbers for the text: ``calls``, ``open``, ``minutes``, ``compute``, ``chars`` and ``days``.

    Returns:
        The description.
    """
    shell = "exec_command" in names
    writes = shell or bool({"write_scratch_file", "write_workspace_file"} & set(names))
    text = _DESCRIPTION
    # Not str.format: the text shows JavaScript, which is full of braces.
    for name, number in limits.items():
        text = text.replace(f"{{{name}}}", f"{number:,}")
    text = text.replace("{helpers}", (_SHELL_HELPERS if shell else "") + (_FILE_HELPERS if writes else ""))
    text = text.replace("{connector_errors}", "A connector tool throws an Error with `detail`. " if connectors else "")
    text += "\n".join(declarations)
    if connectors:
        text += f"\n\n{connectors} more tools come from the user's connectors. `searchTools` finds them."
    return text


def spec_parameters() -> dict[str, Any]:
    """Give the input schema of ``run_code``.

    Returns:
        A JSON schema.
    """
    return {
        "type": "object",
        "properties": {
            "code": {"type": "string", "description": "The script."},
            "description": {
                "type": "string",
                "description": "What the script does, in 5 to 10 words, in the user's language. The user sees it.",
            },
            "timeout": {
                "type": "number",
                "description": "Milliseconds that the script itself may compute. Waiting for calls does not count.",
            },
        },
        "required": ["code"],
    }


def plain(value: Any) -> Any:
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


def as_text(value: Any) -> str:
    """Write a value for the model.

    Args:
        value: JSON data.

    Returns:
        A string as it is, else its JSON text.
    """
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def cut(text: str, size: int, where: str = "") -> str:
    """Cut the middle out of a long text.

    Args:
        text: The text.
        size: How much of it stays.
        where: How to read the full text.

    Returns:
        The text, at most ``size`` characters of it and a note.
    """
    if len(text) <= size:
        return text
    head = int(size * _HEAD_SHARE)
    note = f"\n\n... ({len(text) - size:,} characters cut here{where}) ...\n\n"
    return text[:head] + note + text[len(text) - (size - head) :]


def result_text(
    printed: list[str], result: str, *, failed: bool, refused: list[str], notes: list[str], where: str
) -> tuple[str, bool]:
    """Lay out what the model reads of a script's end.

    Args:
        printed: What the script logged, one text per value.
        result: The value of the script, or its error.
        failed: Whether ``result`` is an error.
        refused: The calls that were refused, with the reason.
        notes: What else the model must know, one sentence or more each.
        where: How to read the full text of a part that is cut.

    Returns:
        The text, and whether a part of it is cut.
    """
    tag = "error" if failed else "result"
    end = cut(result, MAX_PART_CHARS, where)
    logged = "\n".join(cut(part, MAX_PART_CHARS, where) for part in printed)
    room = MAX_OUTPUT_CHARS - len(end)
    blocks = [
        ("log", cut(logged, room, where)),
        ("refused", "\n".join(refused)),
        (tag, end),
        ("note", "\n".join(notes)),
    ]
    is_cut = len(logged) > room or any(len(part) > MAX_PART_CHARS for part in [*printed, result])
    return "\n".join(f"<{name}>\n{text}\n</{name}>" for name, text in blocks if text), is_cut


def call_report(calls: Sequence[tuple[str, str]], total: int, results: bool) -> str:
    """List the calls of a script that did not end well.

    Args:
        calls: What became of each call, and the start of its result; the newest is last.
        total: How many calls the script made.
        results: Whether to show the results, because the script cannot.

    Returns:
        The list, or an empty text for a script without calls.
    """
    if not calls:
        return ""
    shown = calls[-REPORTED_CALLS:]
    head = f"The last {len(shown)} of {total:,} calls" if total > len(shown) else "Calls of the script"
    if not results:
        return f"{head}, in order: {', '.join(state for state, _ in shown)}. {CHECK_FIRST}"
    room = _REPORT_CHARS // len(shown)
    lines = [f"- {state}" + (f": {cut(text, room)}" if text else "") for state, text in shown]
    return "\n".join([f"{head}, in order. {CHECK_FIRST}", *lines])


def short_arguments(args: dict[str, Any]) -> dict[str, str]:
    """Shorten a call's arguments for the record of what a script changed.

    Args:
        args: The arguments.

    Returns:
        The first arguments, each as a short text, so that a record has a fixed largest size.
    """
    short: dict[str, str] = {}
    for key, value in list(args.items())[:RECORD_ARGUMENTS]:
        text = value if isinstance(value, str) else as_text(value)
        short[str(key)[:RECORD_CHARS]] = text if len(text) <= RECORD_CHARS else f"{text[: RECORD_CHARS - 1]}…"
    return short


def row_outcome(state: str, parts: list[dict[str, Any]], error: str = "") -> dict[str, Any]:
    """Build what the chat row shows of a script's end.

    The text for the model holds orders and joins all parts, so the row gets
    the state as a code, which the chat words itself, and each part alone.

    Args:
        state: ``ok``, ``refused``, ``declined``, ``time``, ``limit``, ``stopped`` or ``error``.
        parts: What the script logged and its value, as ``{text, json?}``.
        error: The script's own error text.

    Returns:
        ``{state, output, error?, cut?}``. ``cut`` says that a part is missing or shorter.
    """
    outcome: dict[str, Any] = {"state": state}
    output: list[Any] = []
    left = ROW_CHARS
    for part in parts:
        text = part["text"]
        if len(text) > left:
            outcome["cut"] = True
            # Half of a JSON value is no value, so only text is shortened.
            if left and "json" not in part and not text.lstrip().startswith(("{", "[")):
                output.append(text[:left])
            break
        output.append(part.get("json", text))
        left -= len(text)
    if output:
        outcome["output"] = output
    if error:
        outcome["error"] = error[:ROW_CHARS]
    return outcome
