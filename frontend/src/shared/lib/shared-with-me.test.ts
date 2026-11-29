import assert from "node:assert/strict";
import { test } from "node:test";

import { canLowerToViewer } from "./shared-with-me.ts";

test("only an editor can lower their own role", () => {
  assert.equal(canLowerToViewer("editor"), true);
  assert.equal(canLowerToViewer("viewer"), false);
  assert.equal(canLowerToViewer("owner"), false);
  assert.equal(canLowerToViewer(null), false);
});
