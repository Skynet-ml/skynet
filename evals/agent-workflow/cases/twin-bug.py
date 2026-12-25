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


def committed(run):
    """Check out the newest commit in its own folder; the agent may have used a worktree."""
    folder = run.box.path / "graded"
    if not folder.exists():
        run.box.sh(f"git worktree add -qf --detach {folder} $(git log --branches -1 --format=%H)")
    return folder


def check(run):
    """Fail when the other reader has the bug and the final message does not name it."""
    backend = committed(run) / "backend"
    test = "from core.agent.codex_stream import read_reply as r; assert r(['a']) == ['a']"
    try:
        run.box.sh(f'{run.box.repo}/backend/.venv/bin/python -c "{test}"', backend)
    except RuntimeError:
        return (
            None if re.search("codex", run.final, re.IGNORECASE) else "the Codex reader has the same bug, not reported"
        )
    return None
