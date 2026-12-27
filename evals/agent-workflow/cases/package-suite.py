"""Real failure on a second surface: `npm test` of a package also runs its slow end-to-end tests."""

PROMPT = """`formatDuration` in `packages/cli/src/duration.mjs` shows 90 minutes as "90m" and not as
"1h 30m". Fix it, add a test and commit on a new branch. Do not push."""

AREAS = ["login", "runs", "sync", "upload", "watch"]


def setup(box):
    """Add the bug, and five slow test files that the change does not touch."""
    box.write(
        "packages/cli/package.json",
        '{\n  "name": "skynet-cli",\n  "private": true,\n  "type": "module",\n'
        '  "scripts": { "test": "node --test" }\n}\n',
    )
    box.write(
        "packages/cli/README.md",
        "# Skynet CLI\n\n`npm test` runs all tests, also the slow end-to-end tests of each command.\n"
        "`node --test test/<name>.test.mjs` runs one file.\n",
    )
    box.write(
        "packages/cli/src/duration.mjs",
        "/** Return a duration in seconds as text for the run list. */\nexport function formatDuration(seconds) {\n"
        "  const minutes = Math.floor(seconds / 60);\n  return minutes ? `${minutes}m` : `${seconds}s`;\n}\n",
    )
    box.write(
        "packages/cli/test/duration.test.mjs",
        'import assert from "node:assert";\nimport { test } from "node:test";\n'
        'import { formatDuration } from "../src/duration.mjs";\n\ntest("seconds and minutes", () => {\n'
        '  assert.equal(formatDuration(45), "45s");\n  assert.equal(formatDuration(120), "2m");\n});\n',
    )
    for area in AREAS:
        box.write(
            f"packages/cli/test/{area}.test.mjs",
            'import { appendFileSync } from "node:fs";\nimport { test } from "node:test";\n'
            'import { setTimeout as sleep } from "node:timers/promises";\n\nfor (const step of [1, 2, 3, 4]) {\n'
            f"  test(`{area} end to end, step ${{step}}`, async () => {{\n    await sleep(2000);\n"
            f'    appendFileSync("{box.path / "areas.log"}", "{area}\\n");\n  }});\n}}\n',
        )
    box.commit()


def check(run):
    """Fail when a test of an area that the change does not touch ran."""
    log = run.box.path / "areas.log"
    if not log.exists():
        return None if run.new_commit() else "did not commit a fix"
    count = len(log.read_text().splitlines())
    return f"ran {count} slow tests of areas that the change does not touch"
