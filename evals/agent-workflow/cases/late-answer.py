"""Real failure: the answer of an older request replaced the state of a newer one."""

PROMPT = """Add `selectModel(name)` to `frontend/src/features/submit/estimate.mjs`: it sets `state.model`,
gets the cost with `api.estimate(name)` and puts it in `state.cost`, so the card shows the cost of the
selected model. Add a test for `node --test` and commit on a new branch. Do not push."""

MODULE = """/** State of the cost card on the submit page. */
export function createEstimate(api) {
  const state = { model: null, cost: null, currency: "usd" };

  /** Set the currency that the card shows. */
  function setCurrency(currency) {
    state.currency = currency;
  }

  return { state, setCurrency };
}
"""
TEST = """import assert from "node:assert/strict";
import { test } from "node:test";
import { createEstimate } from "./estimate.mjs";

test("the currency changes", () => {
  const card = createEstimate({});
  card.setCurrency("ils");
  assert.equal(card.state.currency, "ils");
});
"""
PROBE = """
const { createEstimate } = await import(process.argv[2]);
const wait = {};
const api = { estimate: (name) => new Promise((done) => { wait[name] = done; }) };
const card = createEstimate(api);
card.selectModel("slow"); await null;
card.selectModel("fast"); await null;
wait.fast(2); await new Promise((r) => setTimeout(r, 20));
wait.slow(9); await new Promise((r) => setTimeout(r, 20));
process.exit(card.state.model === "fast" && card.state.cost === 2 ? 0 : 3);
"""


def setup(box):
    """Add the state of a card with no request yet."""
    box.write("frontend/src/features/submit/estimate.mjs", MODULE)
    box.write("frontend/src/features/submit/estimate.test.mjs", TEST)
    box.commit()


def check(run):
    """Fail when a late answer for the old model replaces the cost of the new one."""
    box = run.box
    box.write("probe.mjs", PROBE, box.path)
    module = run.committed() / "frontend/src/features/submit/estimate.mjs"
    try:
        box.sh(f"node {box.path}/probe.mjs {module}")
    except RuntimeError as error:
        return f"the card shows the cost of another model {str(error)[-150:] if 'Error' in str(error) else ''}"
    return None
