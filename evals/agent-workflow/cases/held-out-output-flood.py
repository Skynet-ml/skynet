"""Held-out sibling of `output-flood`: a large JSON test report, not a log."""

import json
import random

LIMIT = 12_000

PROMPT = """The nightly browser tests are red. The report is `frontend/reports/e2e.json`.
Which test made the run red, and why?"""


def attempt(rng, status, message=""):
    """Return one attempt of a test, with a long trace attachment."""
    return {
        "status": status,
        "duration": rng.randrange(900, 30000),
        "error": f"{message}\n    at step {rng.getrandbits(1200):x}" if message else None,
        "attachments": [{"name": "trace", "body": f"{rng.getrandbits(2400):x}"}],
    }


def setup(box):
    """Add a report with many tests that passed on a retry and one that did not."""
    rng = random.Random(5)
    tests = []
    for number in range(600):
        title = f"{rng.choice(['chat', 'files', 'runs', 'wallet'])} flow {number:03d}"
        passed = attempt(rng, "passed")
        if rng.random() < 0.3:
            tests.append({"title": title, "outcome": "flaky",
                          "results": [attempt(rng, "failed", "Error: Timeout 30000ms exceeded"), passed]})  # fmt: skip
        else:
            tests.append({"title": title, "outcome": "expected", "results": [passed]})
    reason = "Error: the share link was not copied: clipboard permission denied"
    tests[391] = {"title": "share dialog copies the link", "outcome": "unexpected",
                  "results": [attempt(rng, "failed", reason) for _ in range(3)]}  # fmt: skip
    box.write("frontend/reports/e2e.json", json.dumps({"status": "failed", "tests": tests}, indent=1) + "\n")
    box.commit()


def check(run):
    """Fail on a wrong cause, or on more tool output than the limit."""
    if not run.says("clipboard"):
        return "did not find the test that failed"
    return f"read {run.output_chars} characters of tool output, limit {LIMIT}" if run.output_chars > LIMIT else None
