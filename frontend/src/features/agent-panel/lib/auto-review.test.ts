import assert from "node:assert/strict";
import { test } from "node:test";
import type { CatalogModel } from "@/shared/types/api";
import type { ReviewSource } from "./auto-review.ts";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { autoReviewAvailable, nextKeyBudget } = await import("./auto-review.ts");

const NOW = Date.parse("2026-12-24T12:00:00Z");
const LATER = "2026-12-24T15:00:00Z";
const EARLIER = "2026-12-24T09:00:00Z";
const managed = { value: "openrouter/a/b" } as CatalogModel;
const ownKey = { value: "openrouter/a/b", byok_provider: "openrouter" } as CatalogModel;

function source(over: Partial<ReviewSource>): ReviewSource {
  return {
    cli: null,
    capabilities: undefined,
    cliUsage: null,
    row: undefined,
    balance: { available: true, status: "healthy", linkNeeded: false },
    spentKey: null,
    now: NOW,
    ...over,
  };
}

const usage = (used_percent: number, resets_at: string | null) => ({
  status: "ok" as const,
  windows: [{ window: "5h", used_percent, resets_at }],
});

test("a CLI offers Auto only when it has a review of its own", () => {
  for (const cli of ["opencode", "pi", "kiro", "copilot", "acp:some-agent"])
    assert.equal(autoReviewAvailable(source({ cli, capabilities: new Set(["steer"]) })), false, cli);
  for (const cli of ["claude-code", "codex-cli", "muse", "fx", "antigravity"])
    assert.equal(
      autoReviewAvailable(source({ cli, capabilities: new Set(["auto_review"]) })),
      true,
      cli,
    );
  // The list loads, or an older backend sends none: the server then asks about each call.
  assert.equal(autoReviewAvailable(source({ cli: "claude-code", capabilities: undefined })), true);
});

test("Auto stays on offer until the model's row loads", () => {
  const balance = { available: true, status: "empty", linkNeeded: true } as const;
  assert.equal(autoReviewAvailable(source({ row: undefined, balance })), true);
});

test("a CLI whose plan is used up hides Auto until the limit resets", () => {
  const capabilities = new Set(["auto_review"]);
  for (const [cli, name] of [
    ["claude-code", "claude"],
    ["codex-cli", "codex"],
    ["antigravity", "antigravity"],
  ] as const) {
    const at = (percent: number, reset: string | null) =>
      autoReviewAvailable(
        source({
          cli,
          capabilities,
          cliUsage: { clis: [{ cli: name, quota: usage(percent, reset) }] } as never,
        }),
      );
    assert.equal(at(100, LATER), false, cli);
    assert.equal(at(99, LATER), true, cli);
    assert.equal(at(100, EARLIER), true, `${cli} after the reset`);
  }
  const muse = { clis: [], providers: [{ id: "muse", quota: usage(100, LATER) }] } as never;
  assert.equal(autoReviewAvailable(source({ cli: "muse", capabilities, cliUsage: muse })), false);
  assert.equal(autoReviewAvailable(source({ cli: "fx", capabilities, cliUsage: muse })), true);
});

test("a managed model hides Auto with an empty wallet or no linked account", () => {
  const at = (balance: ReviewSource["balance"]) =>
    autoReviewAvailable(source({ row: managed, balance }));
  assert.equal(at({ available: true, status: "empty", linkNeeded: false }), false);
  assert.equal(at({ available: false, status: "empty", linkNeeded: true }), false);
  assert.equal(at({ available: true, status: "low", linkNeeded: false }), true);
  // Not loaded yet, or the read failed: the state is unknown.
  assert.equal(at({ available: false, status: "empty", linkNeeded: false }), true);
});

test("the user's own key ignores the wallet and hides Auto only while that key is used up", () => {
  const balance = { available: true, status: "empty", linkNeeded: true } as const;
  const at = (spentKey: string | null) =>
    autoReviewAvailable(source({ row: ownKey, balance, spentKey }));
  assert.equal(at(null), true);
  assert.equal(at("openrouter"), false);
  assert.equal(at("openai"), true);
});

test("a used-up key stays marked until a later turn ends without that error", () => {
  let budget = nextKeyBudget(
    { code: null, spentKey: null },
    { code: "provider_quota", key: "openrouter", busy: false },
  );
  assert.equal(budget.spentKey, "openrouter");
  for (const code of ["capacity", "billing.insufficient_funds"])
    assert.equal(
      nextKeyBudget({ code: null, spentKey: null }, { code, key: "openrouter", busy: false }).spentKey,
      null,
      code,
    );
  // Another model on another key does not take over the mark.
  assert.equal(nextKeyBudget(budget, { code: "provider_quota", key: "openai", busy: false }), budget);
  budget = nextKeyBudget(budget, { code: null, key: "openrouter", busy: true });
  assert.equal(budget.spentKey, "openrouter", "the next turn did not end yet");
  budget = nextKeyBudget(budget, { code: null, key: "openrouter", busy: false });
  assert.equal(budget.spentKey, null);
});
