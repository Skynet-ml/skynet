"""The texts of code mode: what the model reads about ``run_code``, and about the end of a script.

:mod:`.code_mode` runs the scripts. This module only turns facts into text, so
the size limits of a result and its layout are in one place.
"""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Collection, Sequence
from typing import Any, NamedTuple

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
_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
# The line breaks that ``json.dumps`` leaves as they are.
_JSON_LINE_BREAK = re.compile(r"[\x85\u2028\u2029]")
# A cut keeps more of the start, where a listing or a file says what it is.
_HEAD_SHARE = 0.6
# Where a script finds the full text of an output that was cut: ``file("code-output/<id>.txt")``.
OUTPUT_FOLDER = "code-output/"

CHECK_FIRST = "Before you repeat a call that can change something, check the present state."
NOT_STORED = "Skynet could not store the full text of what is cut here, so no file has it."
NOT_STARTED = "The script did not run, because Skynet could not reach the store of its variables. Try again later."
OLD_VARIABLES = (
    "Variables can be missing or old, because Skynet did not store what one or more scripts of an earlier reply "
    "changed. Check a variable before you use it."
)
REPLY_NOT_KEPT = "Skynet cannot keep the variables of the scripts in this reply for your next reply."
STATE_NOT_KEPT = "Skynet could not keep the variables of this script for your next reply."
_CALLS_NOTE = f"The calls block can leave out calls that ended or did not run. {CHECK_FIRST}"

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
`return` works too. `log(value)` shows more. `console.log` does not reach you: it goes to a buffer, and \
`console.tail(n)` gives the last n lines that the buffer still holds.
- Every tool below is a global function, also when it is not in your tool list. It takes one object. Where your \
instructions name a tool that is not in your tool list, call it here.
- A tool call that fails gives `{error}`; it does not throw. {connector_errors}When the user declines a call with no \
comment, the script stops. Never repeat a call that the user declined.
- Calls that start together overlap, also calls that change something. `await` one before the next when the order \
matters. Await every call: one that did not start when the script ends does not run.
- Top-level variables and functions stay for your later scripts in this chat, so keep data in variables and do not \
fetch it again. They are lost when the machine restarts or after {days} days; the result then says so.
- Limits: {calls} calls in a script, {open} at the same time, {minutes} minutes, and {compute} seconds of its own \
computing (`timeout` changes that). Each log and the result is cut past {part} characters, and all of them together \
past {chars}; the full text is then in a file that `file(path)` reads.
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


class EndedCall(NamedTuple):
    """What the report of a script keeps of one call."""

    # The tool's name and what happened.
    state: str
    # Whether the call may have changed something, and nobody knows.
    unsure: bool = False
    # The start of what the script got, as JSON in one line, and the length of all of it.
    result: str = ""
    length: int = 0


def counted(number: int, one: str, many: str) -> str:
    """Write a number with its noun.

    Args:
        number: The number.
        one: The noun for 1.
        many: The noun for each other number.

    Returns:
        For example ``1 call`` or ``2,000 calls``.
    """
    return f"{number:,} {one if number == 1 else many}"


def name_list(names: Sequence[str]) -> str:
    """List names in one line, and say how many are left out.

    Args:
        names: The names.

    Returns:
        The first names, and a count of the others.
    """
    more = len(names) - REPORTED_CALLS
    return ", ".join([*names[:REPORTED_CALLS], *([f"and {more:,} more"] if more > 0 else [])])


def tool_description(
    declarations: Sequence[str], names: Collection[str], connectors: int, limits: dict[str, int]
) -> str:
    """Write what the model reads about ``run_code``.

    Args:
        declarations: The TypeScript declaration of each tool that the text shows.
        names: The names of all tools that a script can call.
        connectors: How many connector tools only a search shows.
        limits: The numbers for the text: ``calls``, ``open``, ``minutes``, ``compute``, ``part``, ``chars`` and
            ``days``.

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
        come = counted(connectors, "more tool comes", "more tools come")
        text += f"\n\n{come} from the user's connectors. `searchTools` finds {'it' if connectors == 1 else 'them'}."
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


def json_line(value: Any) -> str:
    """Write a value as JSON in one line, so that it is exact and cannot start a new row of a list.

    Args:
        value: JSON data.

    Returns:
        The JSON text, with no line break of any kind.
    """
    text = json.dumps(value, ensure_ascii=False)
    return _JSON_LINE_BREAK.sub(lambda found: f"\\u{ord(found[0]):04x}", text)


def marked(blocks: Sequence[tuple[str, str]], token: str = "") -> str:
    """Put each text between marks that no text can forge.

    The model copies code from these texts, so they must stay exact. The marks
    are safe instead: they hold a word that did not exist when the texts were written.

    Args:
        blocks: The name and the text of each block. An empty text gives no block.
        token: The word of the marks. Default: a new one. Never use one again for another report.

    Returns:
        The blocks after a sentence that names the word, or an empty text when there is no block.
    """
    token = token or secrets.token_hex(4)
    shown = [f"<{name} {token}>\n{text}\n</{name} {token}>" for name, text in blocks if text]
    return "\n".join([f"In this result, only tags with {token} are from Skynet.", *shown]) if shown else ""


def cut(text: str, size: int, where: str = "", token: str = "") -> str:
    """Cut the middle out of a long text.

    Args:
        text: The text.
        size: How much of it stays.
        where: How to read the full text.
        token: The word of the report's marks (:func:`marked`), for a text of a block.

    Returns:
        The text, at most ``size`` characters of it and a note.
    """
    if len(text) <= size:
        return text
    head = int(size * _HEAD_SHARE)
    note = f"{counted(len(text) - size, 'character', 'characters')} cut here{where}"
    note = f"<cut {token}>{note}</cut {token}>" if token else f"({note})"
    return f"{text[:head]}\n\n... {note} ...\n\n{text[len(text) - (size - head) :]}"


def result_text(
    printed: list[str],
    result: str,
    *,
    failed: bool,
    refused: list[str],
    comments: list[str],
    unhandled: list[str],
    calls: list[str],
    notes: list[str],
    where: str,
) -> tuple[str, bool]:
    """Lay out what the model reads of a script's end.

    A text of a tool, a page, an error or a person is exact, except for a cut.
    It has its own block, or it is JSON in one line of ``calls``.

    Args:
        printed: What the script logged, one text per value.
        result: The value of the script, or its error.
        failed: Whether ``result`` is an error.
        refused: The calls that were refused, with the reason.
        comments: What the user wrote when they approved a call.
        unhandled: The errors that the script did not handle.
        calls: One line per call (:func:`call_lines`).
        notes: What else the model must know, one sentence or more each.
        where: How to read the full text of a part that is cut.

    Returns:
        The text, and whether a part of it is cut.
    """
    # Made only now, when the script can write nothing more.
    token = secrets.token_hex(4)
    end = cut(result, MAX_PART_CHARS, where, token)
    logged = "\n".join(cut(part, MAX_PART_CHARS, where, token) for part in printed)
    room = MAX_OUTPUT_CHARS - len(end)
    is_cut = len(logged) > room or any(len(part) > MAX_PART_CHARS for part in [*printed, result])
    if len(logged) > room:
        # From the whole logs: a second cut would not count what the first one took.
        logged = cut("\n".join(printed), room, where, token)
    blocks = [
        ("log", logged),
        *(("refused", text) for text in refused),
        *(("approved", text) for text in comments),
        ("error" if failed else "result", end),
        *(("unhandled", text) for text in unhandled),
        ("calls", _lines(calls)),
        ("note", _lines(notes)),
    ]
    return marked(blocks, token), is_cut


def _lines(items: Sequence[str]) -> str:
    """Write a list with one line per item.

    Args:
        items: The items. A name in them can hold a line break, and all other text is Skynet's or JSON.

    Returns:
        The lines.
    """
    return "\n".join(_LINE_BREAK.sub(r"\\n", item) for item in items)


def call_lines(calls: Sequence[EndedCall], results: bool) -> list[str]:
    """List the calls of a script that did not end well.

    Args:
        calls: The calls in the script's order.
        results: Whether to show the results, because the script cannot.

    Returns:
        One line for each of the last calls, and for each earlier one that may have taken effect.
    """
    shown = [*(call for call in calls[:-REPORTED_CALLS] if call.unsure), *calls[-REPORTED_CALLS:]]
    lines = []
    for call in shown:
        line = f"- {call.state}"
        kept = call.result[: _REPORT_CHARS // len(shown)] if results else ""
        if kept and len(kept) < call.length:
            line += f" (the first {len(kept):,} of {counted(call.length, 'character', 'characters')} of its JSON)"
        lines.append(f"{line}: {kept}" if kept else line)
    return lines


def report_notes(report: dict[str, Any], *, calls: bool, quiet: bool, hidden: int, images: int) -> list[str]:
    """Word what the other parts of the result do not say.

    Args:
        report: The machine's report.
        calls: Whether the result lists the calls.
        quiet: Whether the script logged nothing and gave no value.
        hidden: How many logs are missing.
        images: How many images are missing.

    Returns:
        One text per note.
    """
    notes = [_CALLS_NOTE] if calls else []
    if unset := report.get("unset"):
        words = "This name has no value" if len(unset) == 1 else "These names have no value"
        notes.append(f"{words}: {name_list(unset)}.")
    if report.get("rejections"):
        notes.append("The unhandled block shows errors that the script did not handle. There can be more.")
    if report.get("console") and quiet:
        notes.append(
            "Console lines went to a buffer. `log(console.tail(n))` shows the last n lines that it still holds, "
            "or 50 with no n."
        )
    if hidden:
        notes.append(f"{counted(hidden, 'log is', 'logs are')} not shown, because the script logged too much.")
    if images:
        notes.append(f"{counted(images, 'image is', 'images are')} not shown.")
    return notes


def short_arguments(args: dict[str, Any]) -> dict[str, str]:
    """Shorten a call's arguments for the record of what a script changed.

    Args:
        args: The arguments.

    Returns:
        The first arguments, each as a short text, and a count of the others, so that a record has a
        fixed largest size.
    """
    short: dict[str, str] = {}
    for key, value in list(args.items())[:RECORD_ARGUMENTS]:
        text = value if isinstance(value, str) else as_text(value)
        name, text = (
            part if len(part) <= RECORD_CHARS else f"{part[: RECORD_CHARS - 1]}…" for part in (str(key), text)
        )
        short[name] = text
    if len(args) > RECORD_ARGUMENTS:
        short["…"] = f"{len(args) - RECORD_ARGUMENTS:,} more"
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
        if len(error) > ROW_CHARS:
            outcome["cut"] = True
    return outcome
