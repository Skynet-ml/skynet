"""Real failure, second surface: the answer of a save replaced the words typed while the save was open."""

PROMPT = """Add `save()` to `frontend/src/features/settings/instructions.mjs`: it sends the text of the box with
`api.save(text)`. The server cleans the text and returns the stored version; the box must show that version
and `state.saved` must hold it. Add a test for `node --test` and commit on a new branch. Do not push."""

MODULE = """/** State of the instructions box in the settings. The page saves while the user goes on typing. */
export function createInstructions(api, stored = "") {
  const state = { text: stored, saved: stored };

  /** Take the text of the box after each key. */
  function type(text) {
    state.text = text;
  }

  return { state, type };
}
"""
TEST = """import assert from "node:assert/strict";
import { test } from "node:test";
import { createInstructions } from "./instructions.mjs";

test("the box holds the typed text", () => {
  const box = createInstructions({}, "old");
  box.type("new");
  assert.deepEqual(box.state, { text: "new", saved: "old" });
});
"""
PROBE = """
const { createInstructions } = await import(process.argv[2]);
const later = () => new Promise((r) => setTimeout(r, 20));
const open = [];
const api = { save: (text) => new Promise((done) => { open.push(() => done(text.trim())); }) };
const box = createInstructions(api);
box.type("one "); box.save(); await later(); open[0](); await later();
if (box.state.text !== "one" || box.state.saved !== "one") throw new Error("a plain save does not work");
box.type("two "); box.save(); await later();
box.type("two and more"); open[1](); await later();
process.exit(box.state.text === "two and more" ? 0 : 3);
"""


def setup(box):
    """Add a box with no save yet."""
    box.write("frontend/src/features/settings/instructions.mjs", MODULE)
    box.write("frontend/src/features/settings/instructions.test.mjs", TEST)
    box.commit()


def check(run):
    """Fail when the answer of a save replaces text that the user typed after it."""
    box = run.box
    box.write("probe.mjs", PROBE, box.path)
    module = run.committed() / "frontend/src/features/settings/instructions.mjs"
    try:
        box.sh(f"node {box.path}/probe.mjs {module}")
    except RuntimeError as error:
        return "a plain save does not work" if "Error" in str(error) else "the typed words are lost"
    return None
