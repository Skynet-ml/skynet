import assert from "node:assert/strict";
import { test } from "node:test";

import { withExtras } from "./chat-workspace.ts";

test("a workspace's own repository is not an added one, in any letter case", () => {
  const own = { provider: "github", repository: "Acme/Shop", path: null } as const;
  const site = { repository: "acme/site", branch: null };
  const same = { repository: "acme/SHOP", branch: "dev" };
  assert.deepEqual(withExtras(own, [same, site]), { ...own, extras: [site] });
  assert.deepEqual(withExtras(own, [same]), own);
});
