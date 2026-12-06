import assert from "node:assert/strict";
import { test } from "node:test";

import * as setupDraft from "./setup-draft.ts";

test("the setup draft module holds only the two signals, no browser copy", () => {
  assert.deepEqual(Object.keys(setupDraft).sort(), ["SETUP_CHAT_KEPT_EVENT", "SETUP_SUBMITTED_EVENT"]);
});
