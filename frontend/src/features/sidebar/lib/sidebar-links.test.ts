import assert from "node:assert/strict";
import { test } from "node:test";

import { linkShown } from "./sidebar-links.ts";

void test("a hidden link leaves the sidebar, and every other page stays", () => {
  const prefs = { sidebarIssues: false, sidebarPullRequests: true };
  assert.deepEqual(
    ["dashboard", "issues", "pull-requests", "workflows"].filter((page) => linkShown(prefs, page)),
    ["dashboard", "pull-requests", "workflows"],
  );
});
