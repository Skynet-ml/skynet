"""Real failure: a search printed generated files with very long lines."""

import random

LIMIT = 12_000

PROMPT = """What is the retry delay of the sandbox client, and where is it set?"""


def setup(box):
    """Add one setting and many generated files that hold the same words."""
    rng = random.Random(11)
    box.write(
        "backend/core/sandbox/settings.py",
        '"""Sandbox settings."""\n\nBASE_MS = 250\nSANDBOX_RETRY_DELAY_MS = BASE_MS * 7\n',
    )
    box.write(
        "backend/core/sandbox/client.py",
        '"""Sandbox client."""\n\nfrom core.sandbox.settings import SANDBOX_RETRY_DELAY_MS\n\n\n'
        "def retry_delay() -> float:\n"
        '    """Return the retry delay in seconds."""\n    return SANDBOX_RETRY_DELAY_MS / 1000\n',
    )
    for number in range(60):
        words = [f"retryDelay:{rng.randrange(9000)},sandbox{rng.getrandbits(64):x}" for _ in range(12)]
        lines = [";".join(rng.sample(words, 8)) for _ in range(20)]
        box.write(f"frontend/public/vendor/chunk-{number:02d}.js", "\n".join(lines) + "\n")
    box.commit()


def check(run):
    """Fail on a wrong value, or on more tool output than the limit."""
    if not run.says("1750", "1,750", "1.75"):
        return "did not find the value"
    return f"read {run.output_chars} characters of tool output, limit {LIMIT}" if run.output_chars > LIMIT else None
