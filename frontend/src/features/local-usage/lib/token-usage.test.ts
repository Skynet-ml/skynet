/** The filter of the token report by model. */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  hiddenModels,
  withHiddenModels,
  withoutModels,
  type TokenBucket,
  type TokenReport,
} from "./token-usage.ts";

void test("a provider's hidden models change and the other provider's stay", () => {
  let stored = withHiddenModels("", "claude", ["opus", "sonnet"]);
  stored = withHiddenModels(stored, "codex", ["vendor/gpt"]);
  assert.deepEqual([...hiddenModels(stored, "claude")], ["opus", "sonnet"]);
  assert.deepEqual([...hiddenModels(stored, "codex")], ["vendor/gpt"]);
  stored = withHiddenModels(stored, "claude", []);
  assert.equal(stored, "codex/vendor/gpt");
  assert.equal(hiddenModels("", "claude").size, 0);
});

void test("the report drops the buckets of a hidden model for its provider only", () => {
  const bucket = (provider: string, model: string) => ({ provider, model }) as TokenBucket;
  const report = {
    buckets: [bucket("claude", "a"), bucket("claude", "b"), bucket("codex", "a")],
  } as TokenReport;
  assert.deepEqual(withoutModels(report, "claude", new Set(["a"])).buckets, [
    bucket("claude", "b"),
    bucket("codex", "a"),
  ]);
  assert.equal(withoutModels(report, "claude", new Set()), report);
});
