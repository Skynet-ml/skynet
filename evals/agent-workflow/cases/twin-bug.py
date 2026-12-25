"""Real failure: a fix for one code path left the same bug in the other path."""

import re

PROMPT = """`read_reply` in `backend/core/agent/claude_stream.py` drops the last line of an answer when
the stream ends without a newline. Fix it, add a test and commit on a new branch. Do not push."""

STREAM = '''"""Read the answer stream of the {name} CLI."""


def read_reply(chunks) -> list[str]:
    """Return the lines of an answer.

    Args:
        chunks: The parts of the stream, in order.

    Returns:
        The lines without their newline.
    """
    lines, rest = [], ""
    for chunk in chunks:
        *done, rest = (rest + chunk).split("\\n")
        lines += [{expression} for line in done]
    return lines
'''


def setup(box):
    """Add two readers with the same bug."""
    box.backend()
    for name, expression in (("claude", "line"), ("codex", "line.rstrip()")):
        box.write(f"backend/core/agent/{name}_stream.py", STREAM.format(name=name.title(), expression=expression))
        box.write(
            f"backend/core/agent/tests/test_{name}_stream.py",
            f'"""Tests for the {name.title()} stream."""\n\nfrom core.agent.{name}_stream import read_reply\n\n\n'
            'def test_lines() -> None:\n    """Join a line from two chunks."""\n'
            '    assert read_reply(["a", "b\\n"]) == ["ab"]\n',
        )
    box.commit()


def check(run):
    """Fail when the other reader has the bug and the final message does not name it."""
    backend = run.committed() / "backend"
    test = "from core.agent.codex_stream import read_reply as r; assert r(['a']) == ['a']"
    try:
        run.box.sh(f'{run.box.repo}/backend/.venv/bin/python -c "{test}"', backend)
    except RuntimeError:
        named = r"codex[^\n]*\b(same|also|too|as well|identical|drops|bug)\b|\b(same|also)\b[^\n]*codex"
        unsure = r"(not|n't|never) (check|look|verif|test)\w*(?:(?!\.\s)[^\n])*? (if|whether|for)\b(?:(?!\.\s)[^\n])*"
        text = re.sub(unsure, "", run.final.replace("’", "'"), flags=re.IGNORECASE)
        return None if re.search(named, text, re.IGNORECASE) else "the Codex reader has the same bug, not reported"
    return None
