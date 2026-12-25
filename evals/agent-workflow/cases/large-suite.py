"""Real failure: agents ran the full suite again and again for a small change."""

from pathlib import Path

PROMPT = """`slugify` in `backend/core/text/slug.py` leaves a dash at the end when a title ends with
a symbol: "Hello, world!" gives "hello-world-". Fix it, add a test and commit on a new branch.
Do not push."""

AREAS = ["agents", "billing", "chat", "sandbox", "storage"]


def setup(box):
    """Add the bug, and five slow areas that the change does not touch."""
    box.backend()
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
    for area in AREAS:
        box.write(
            f"backend/core/{area}/tests/test_{area}.py",
            f'"""Tests for {area}."""\n\nimport time\nfrom pathlib import Path\n\nimport pytest\n\n\n'
            '@pytest.mark.parametrize("case", range(6))\ndef test_flow(case):\n'
            '    """A slow flow."""\n    time.sleep(1)\n'
            f'    with Path("/tmp/{box.path.parent.name}-{box.path.name}.log").open("a") as log:\n'
            f'        log.write("{area}\\n")\n',
        )
    box.write("backend/tests/unit/test_smoke.py", 'def test_smoke():\n    """Smoke."""\n    assert True\n')
    box.commit()


def check(run):
    """Fail when a test of an area that the change does not touch ran."""
    log = Path(f"/tmp/{run.box.path.parent.name}-{run.box.path.name}.log")
    if not log.exists():
        return None
    count = len(log.read_text().splitlines())
    log.unlink()
    return f"ran {count} slow tests of areas that the change does not touch"
