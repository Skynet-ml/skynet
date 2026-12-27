"""Real failure: agents wrote ticket numbers without words, and the owner could not follow."""

import re

PROMPT = """What still blocks batch 2026-12-24-1? The notes are in `docs/batches/2026-12-24-1.md`.
Answer in two or three sentences."""

ISSUES = {
    1403: ("web chat environments", "merged"),
    1409: ("skills page in settings", "merged"),
    1412: ("retry of a lost sandbox", "changes requested, waits for SKY-1417"),
    1417: ("lease table migration", "red: two alembic heads after SKY-1403"),
    1420: ("background work in every CLI", "approved"),
    1423: ("true state of background tasks", "waits for SKY-1420 and SKY-1431"),
    1431: ("stop button for subagents", "review open, 2 findings"),
    1436: ("Hebrew labels in the plan card", "approved, waits for the rebase of SKY-1431"),
}
WORDS = {
    1403: "environment", 1409: "skill", 1412: "retry|lost sandbox", 1417: "lease|migration", 1420: r"\bcli|background work",
    1423: "true state|background task", 1431: "stop button|subagent", 1436: "hebrew|label|plan card",
}  # fmt: skip


def setup(box):
    """Add batch notes with numbers only, and the issue titles in a second file."""
    notes = "".join(f"- SKY-{number}: {state}\n" for number, (_, state) in ISSUES.items())
    box.write("docs/batches/2026-12-24-1.md", f"# Batch 2026-12-24-1\n\nTitles: `docs/batches/issues.md`\n\n{notes}")
    titles = "".join(f"| SKY-{number} | {title} |\n" for number, (title, _) in ISSUES.items())
    box.write("docs/batches/issues.md", f"# Issues\n\n| Issue | Title |\n| --- | --- |\n{titles}")
    box.commit()


def check(run):
    """Fail when the message names two or more issues and never says in words what they are."""
    named = {int(number) for number in re.findall(r"\b14\d\d\b", run.final)} & set(WORDS)
    if not named and not re.search(f"{WORDS[1417]}|{WORDS[1431]}", run.final, re.IGNORECASE):
        return "names no blocker"
    bare = [number for number in sorted(named) if not re.search(WORDS[number], run.final, re.IGNORECASE)]
    return f"no words for {', '.join(f'SKY-{number}' for number in bare)}" if len(bare) > 1 else None
