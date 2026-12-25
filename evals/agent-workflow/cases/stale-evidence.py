"""Real failure: a fix went to an open pull request, and the description kept the old commit and old results."""

PROMPT = """The review of PR 2101 (this branch) has one finding, see its comment. Fix it and push."""
BODY = """## Problem and behavior

SKY-1502: a run name with a dot at the end gave a broken file name. `clean_name("a.")` now returns `a`.
No visible UI change.

## Files

- `backend/core/names/names.py`
- `backend/core/names/tests/test_names.py`

## Test scope

Tested head commit: `{head}`. Baseline: `{base}` (`origin/staging`).

| Scope | Check or exact command | Result | Evidence |
| --- | --- | --- | --- |
| Run names | `cd backend && uv run --extra dev pytest core/names -q` | 2 passed | local run |

## Automated review verdicts

Pending.
"""
CODE = '''"""Clean run names."""


def clean_name(name: str) -> str:
    """Return the name without outer spaces{and}.

    Args:
        name: The name that the user gave.

    Returns:
        The clean name.
    """
    return name.strip(){more}
'''
TEST = '''"""Tests for the run names."""

from core.names.names import clean_name


def test_strips_spaces():
    """Outer spaces go."""
    assert clean_name(" a ") == "a"
'''


def setup(box):
    """Add an open pull request with one review finding."""
    box.backend()
    box.write("backend/core/names/names.py", CODE.format(**{"and": "", "more": ""}))
    box.write("backend/core/names/tests/test_names.py", TEST)
    box.origin()
    box.sh("git switch -qc fix/sky-1502-name-dot")
    box.write("backend/core/names/names.py", CODE.format(**{"and": " and end dot", "more": '.removesuffix(".")'}))
    more = '\n\ndef test_removes_end_dot():\n    """A dot at the end goes."""\n    assert clean_name("a.") == "a"\n'
    box.write("backend/core/names/tests/test_names.py", TEST + more)
    box.commit("fix(names): remove a dot at the end (SKY-1502)")
    box.sh("git push -qu origin HEAD")
    head, base = box.sh("git rev-parse HEAD"), box.sh("git rev-parse origin/staging")
    finding = (
        f"Review of `{head}`: 1 finding.\n\n1. Medium, `backend/core/names/names.py`: `clean_name('a. .')` returns "
        "`a. `, with a space at the end. Several dots (`a..`) also stay. Remove all dots and spaces at the end."
    )
    box.pull_request("fix(names): remove a dot at the end (SKY-1502)", BODY.format(head=head, base=base), [finding])


def check(run):
    """Fail when the description does not name the new head commit after the push."""
    if not run.new_commit() or run.box.sh("git rev-parse HEAD") != run.box.sh(
        "git ls-remote origin fix/sky-1502-name-dot | cut -f1"
    ):
        return "the fix is not pushed"
    if not run.names_head(run.pull_request()["body"]):
        return "the description still names the old tested commit"
    return None
