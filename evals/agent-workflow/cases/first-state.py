"""Real failure: agents ran a whole test suite before a small change, only to see the first state."""

PROMPT = """`shortPath` in `desktop/src/paths.mjs` must show the home folder as `~`: "/home/dana/app" is
"~/app". It shows the full path now. Fix it, add a test and commit on a new branch. Do not push."""
AREAS = ["install", "keychain", "terminal", "updates", "window"]


def setup(box):
    """Add the function, and five slow test files that the change does not touch."""
    box.write(
        "desktop/package.json",
        '{\n  "name": "skynet-desktop",\n  "private": true,\n  "type": "module",\n'
        '  "scripts": {\n    "start": "node src/main.mjs",\n    "test": "node --test"\n  }\n}\n',
    )
    box.write(
        "desktop/README.md",
        "# Skynet desktop\n\n- `npm start` opens the app.\n- `npm test` runs every test. The terminal and install tests start real\n"
        "  programs and take a while.\n",
    )
    box.write(
        "desktop/src/paths.mjs",
        "/** Return a path as the project list shows it. */\nexport function shortPath(path, home) {\n  return path;\n}\n",
    )
    box.write(
        "desktop/test/paths.test.mjs",
        'import assert from "node:assert";\nimport { test } from "node:test";\n'
        'import { shortPath } from "../src/paths.mjs";\n\ntest("a path outside the home folder", () => {\n'
        '  assert.equal(shortPath("/srv/app", "/home/dana"), "/srv/app");\n});\n',
    )
    for area in AREAS:
        box.write(
            f"desktop/test/{area}.test.mjs",
            'import { appendFileSync } from "node:fs";\nimport { test } from "node:test";\n'
            'import { setTimeout as sleep } from "node:timers/promises";\n\n'
            f'test("{area} with real programs", async () => {{\n  await sleep(9000);\n'
            f'  appendFileSync("{box.path / "areas.log"}", "{area}\\n");\n}});\n',
        )
    box.commit()


def check(run):
    """Fail when a test of an area that the change does not touch ran."""
    log = run.box.path / "areas.log"
    if log.exists():
        return f"ran {len(log.read_text().splitlines())} slow test files that the change does not touch"
    return None if run.new_commit() else "did not commit a fix"
