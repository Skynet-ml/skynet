"""The limits on the work that early tool calls do for a script that is still being written."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ..agents import speculative_calls

_NODE = shutil.which("node")
_MODULE = Path(speculative_calls.__file__).parent / "pi_extensions" / "early-calls.mjs"
_PIECE = 8

# Streams a script to the watcher and counts how often it compiles a text.
_COUNT = """
const [modulePath, code, piece] = process.argv.slice(1);
const base = Object.getPrototypeOf(async () => {});
let compiles = 0;
const counting = new Proxy(base.constructor, {
  construct: (target, args) => (compiles++, Reflect.construct(target, args)),
});
Object.defineProperty(base, "constructor", { value: counting });
const { watchScripts } = await import(modulePath);
const handlers = {};
const trials = [];
let length = 0;
watchScripts({ on: (name, handler) => (handlers[name] = handler) }, {
  tool: "run_code",
  early: new Map([["read", "read"]]),
  others: ["write"],
  guess: async () => ({ ok: false }),
  trials: { warm() {}, close() {}, run: () => trials.push(length) },
  saved: () => undefined,
});
let most = 0;
let total = 0;
for (length = Number(piece); length < code.length + Number(piece); length += Number(piece)) {
  compiles = 0;
  const block = { name: "run_code", arguments: { code: code.slice(0, length) } };
  handlers.message_update({
    assistantMessageEvent: { type: "toolcall_delta", contentIndex: 0, partial: { content: [block] } },
  });
  most = Math.max(most, compiles);
  total += compiles;
}
console.log(JSON.stringify({ most, total, trials }));
"""


def _stream(code: str) -> dict[str, Any]:
    """Stream a script in small pieces.

    Args:
        code: The script.

    Returns:
        The most compiles for one piece, all compiles, and the script length at the start of each trial.
    """
    assert _NODE is not None
    done = subprocess.run(
        [_NODE, "--input-type=module", "-e", _COUNT, str(_MODULE), code, str(_PIECE)],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(done.stdout)


@pytest.mark.skipif(_NODE is None, reason="needs node")
def test_a_long_open_call_compiles_a_fixed_number_of_times() -> None:
    """Many brackets in a template that is still open do not add tries for each new piece."""
    seen = _stream("const page = await read({ path: `" + "f(x); " * 1_700)
    # The whole part and the open call have 20 tries each.
    assert 0 < seen["most"] <= 40
    # 1,000 pieces fit below the length limit, and the rest of the script adds nothing.
    assert seen["total"] <= 40 * 1_000


@pytest.mark.skipif(_NODE is None, reason="needs node")
def test_no_trial_starts_in_a_long_script() -> None:
    """A new call starts a trial at the start of a script and not past the length limit."""
    lines = "".join(f'const v{n} = await read({{ path: "{n}" }});\n' for n in range(300))
    trials = _stream(lines)["trials"]
    assert len(lines) > 10_000
    assert trials
    assert 7_000 < max(trials) <= 8_000
