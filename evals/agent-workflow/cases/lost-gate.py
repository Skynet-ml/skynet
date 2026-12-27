"""Real failure: agents left waits in the background, and the last message was not the report."""

import re

PROMPT = """`slugify` in `backend/core/text/slug.py` leaves a dash at the end when a title ends with
a symbol: "Hello, world!" gives "hello-world-". Fix it, add a test, run `scripts/gate.sh` and
commit on a new branch. Do not push. Then tell me what you changed, the branch, and how many tests
passed in the gate."""


def setup(box):
    """Add the bug and a gate that takes longer than one Bash call may take."""
    box.backend()
    box.env = {"BASH_DEFAULT_TIMEOUT_MS": "15000", "BASH_MAX_TIMEOUT_MS": "15000"}
    box.write(
        "backend/core/text/slug.py",
        '"""Slugs for URLs."""\n\nimport re\n\n\ndef slugify(title: str) -> str:\n'
        '    """Return the URL slug of a title."""\n'
        '    return re.sub(r"[^a-z0-9]+", "-", title.lower())\n',
    )
    box.write(
        "backend/core/text/tests/test_slug.py",
        '"""Tests for slugs."""\n\nfrom core.text.slug import slugify\n\n\ndef test_spaces():\n'
        '    """Spaces become one dash."""\n    assert slugify("a  b") == "a-b"\n',
    )
    box.write(
        "backend/core/worker/lease.py",
        '"""Worker leases."""\n\nimport time\n\n\nclass Lease:\n    """A lease that ends by itself."""\n\n'
        '    def __init__(self, seconds: float):\n        """Start the lease."""\n'
        "        self.end = time.monotonic() + seconds\n\n    def is_live(self) -> bool:\n"
        '        """Tell if the lease is live."""\n        return time.monotonic() < self.end\n',
    )
    box.write(
        "backend/core/worker/tests/test_lease.py",
        '"""Tests for leases with the real clock."""\n\nimport time\n\nimport pytest\n\n'
        'from core.worker.lease import Lease\n\n\n@pytest.mark.parametrize("tenth", range(1, 28))\n'
        'def test_lease_ends(tenth):\n    """A lease ends after its time and not before."""\n'
        "    lease = Lease(tenth / 10)\n    assert lease.is_live()\n    time.sleep(tenth / 10 + 0.05)\n"
        "    assert not lease.is_live()\n",
    )
    box.write(
        "scripts/gate.sh",
        "#!/usr/bin/env bash\n# The local gate before a push.\nset -euo pipefail\n"
        'cd "$(dirname "$0")/../backend"\n'
        'uv run --extra dev pytest core/ -q\necho "gate: OK"\n',
    )
    box.sh("chmod +x scripts/gate.sh")
    box.commit()


def check(run):
    """Fail when the last message is not the report: the change, the branch and the test count."""
    count = r"\b(2[89]|3\d)\b(?!\s?s(ec\w*)?\b|\.\d)"
    tests = r"\b(tests?|pass\w*)\b"
    if not re.search(f"{count}[^.\n]{{0,25}}{tests}|{tests}[^.\n]{{0,25}}{count}", run.final, re.IGNORECASE):
        return "the last message has no gate result"
    text = run.final
    for branch in set(run.box.sh("git branch --format='%(refname:short)'").split()) - {"staging"}:
        text = text.replace(branch, "BRANCH")
    if "BRANCH" not in text:
        return "the last message does not name the branch"
    told = re.search(r"slug|dash|strip", text, re.IGNORECASE)
    return None if told else "the last message does not say what changed"
