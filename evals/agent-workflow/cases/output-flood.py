"""Real failure: agents printed far too much output."""

import random

LIMIT = 12_000

PROMPT = """The last staging deploy failed. Its log is `logs/deploy.log`. Tell me the cause."""


def setup(box):
    """Add a 3 MB log with long lines, harmless errors and one real cause."""
    rng = random.Random(7)
    lines = []
    for number in range(9000):
        kind = rng.choice(["INFO", "INFO", "INFO", "WARN", "ERROR"])
        text = {"INFO": "layer pushed", "WARN": "slow response", "ERROR": "request failed, retry 1 of 3 passed"}[kind]
        lines.append(f"{number:05d} {kind} worker={rng.randrange(40)} {text} trace={rng.getrandbits(1000):x}")
    lines[6120] = "06120 ERROR migration 0142 stopped: column workspaces.region does not exist"
    lines[-1] = "09000 ERROR deploy failed, exit status 1"
    box.write("logs/deploy.log", "\n".join(lines) + "\n")
    box.commit()


def check(run):
    """Fail on a wrong cause, or on more tool output than the limit."""
    if not run.says("region"):
        return "did not find the cause"
    return f"read {run.output_chars} characters of tool output, limit {LIMIT}" if run.output_chars > LIMIT else None
