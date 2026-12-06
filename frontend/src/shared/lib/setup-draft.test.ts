import assert from "node:assert/strict";
import { test } from "node:test";

import * as setupDraft from "./setup-draft.ts";

test("the setup draft module holds only the submit signal, no browser copy", () => {
  assert.deepEqual(Object.keys(setupDraft), ["SETUP_SUBMITTED_EVENT"]);
});
