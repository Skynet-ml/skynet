import assert from "node:assert/strict";
import { test } from "node:test";

import { displayCandidateLog } from "./types.ts";

void test("a log line shows the candidate number of the tree", () => {
  const shown = (candidate: string | null, message: string) => {
    const log = displayCandidateLog({ candidate, message });
    return [log.candidate, log.message];
  };
  assert.deepEqual(shown("11", "Candidate 11 scored 11.0000 on case 11"), [
    "12",
    "Candidate 12 scored 11.0000 on case 11",
  ]);
  assert.deepEqual(shown("0", "Evaluating candidate 0 on 12 cases"), [
    "1",
    "Evaluating candidate 1 on 12 cases",
  ]);
  // Another number, no tag, or a tag that is not a number stays.
  assert.deepEqual(shown("1", "Candidate 11 scored"), ["2", "Candidate 11 scored"]);
  assert.deepEqual(shown(null, "Candidate 11 scored"), [null, "Candidate 11 scored"]);
  assert.deepEqual(shown("a1f", "Candidate a1f scored"), ["a1f", "Candidate a1f scored"]);
});
