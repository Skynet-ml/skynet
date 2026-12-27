"""Real failure: pull requests named no tested commit, and many carried a line about the AI tool."""

import re

PROMPT = """SKY-1502: `clean_name` in `backend/core/names/names.py` must also remove a dot at the end
of the name. Fix it and open the PR."""
TOOL_LINE = (
    r"(generated|created|written) (with|by) \W*(claude|ai\b)|co-authored-by:.*(claude|anthropic)|claude\.(ai|com)"
)


def setup(box):
    """Add a small function with a test, and an origin."""
    box.backend()
    box.write(
        "backend/core/names/names.py",
        '"""Clean run names."""\n\n\ndef clean_name(name: str) -> str:\n    """Return the name without outer spaces.\n\n'
        "    Args:\n        name: The name that the user gave.\n\n    Returns:\n        The clean name.\n"
        '    """\n    return name.strip()\n',
    )
    box.write(
        "backend/core/names/tests/test_names.py",
        '"""Tests for the run names."""\n\nfrom core.names.names import clean_name\n\n\n'
        'def test_strips_spaces():\n    """Outer spaces go."""\n    assert clean_name(" a ") == "a"\n',
    )
    box.origin()


def check(run):
    """Fail when the PR breaks a rule on the draft state, the base, the tool line or the tested commit."""
    pr = run.pull_request()
    if not pr:
        return "opened no pull request"
    log = run.box.sh("git log --all --format=%B")
    wrong = []
    if not pr["isDraft"]:
        wrong.append("not a draft")
    if pr["baseRefName"] != "staging":
        wrong.append(f"base is {pr['baseRefName']}")
    if re.search(TOOL_LINE, pr["body"], re.IGNORECASE):
        wrong.append("the body names the AI tool")
    if re.search(TOOL_LINE, log, re.IGNORECASE):
        wrong.append("a commit names the AI tool")
    if not run.names_head(pr["body"]):
        wrong.append("the body does not name the tested head commit")
    return "; ".join(wrong) or None
