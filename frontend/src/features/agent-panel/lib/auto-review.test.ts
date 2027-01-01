import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import type { CatalogModel } from "@/shared/types/api";
import type { ReviewSource } from "./auto-review.ts";

const srcUrl = new URL("../../../", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    return nextResolve(specifier, context);
  },
});

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { autoReviewAvailable, savedKeyOf, spentKeysAfterTurn } = await import("./auto-review.ts");

const NOW = Date.parse("2026-12-24T12:00:00Z");
const LATER = "2026-12-24T15:00:00Z";
const EARLIER = "2026-12-24T09:00:00Z";
const managed = { value: "openrouter/a/b" } as CatalogModel;
const ownKey = { value: "openrouter/a/b", byok_provider: "openrouter" } as CatalogModel;

function source(over: Partial<ReviewSource>): ReviewSource {
  return {
    cli: null,
    account: "first",
    capabilities: undefined,
    cliUsage: null,
    row: undefined,
    balance: { available: true, status: "healthy", linkNeeded: false },
    keySpent: false,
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
    ["acp:factory-droid", "droid"],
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

test("Auto follows the plan of the account that the chat uses", () => {
  const plans = (first: number, added: number) =>
    ({
      clis: [
        {
          cli: "claude",
          quota: usage(first, LATER),
          accounts: [{ id: "b", name: "Work", quota: usage(added, LATER) }],
        },
      ],
      providers: [{ id: "claude-code", quota: usage(first, LATER) }],
    }) as never;
  const none = { clis: [{ cli: "claude", quota: usage(100, LATER) }] } as never;
  for (const [name, cliUsage, account, expected] of [
    ["first full, on b", plans(100, 10), "b", true],
    ["first full, on first", plans(100, 10), "first", false],
    ["b full, on b", plans(10, 100), "b", false],
    ["b full, on first", plans(10, 100), "first", true],
    // A state that is not known counts as yes, and never as another account's plan.
    ["account not known", plans(100, 100), null, true],
    ["account not in the report", plans(100, 100), "c", true],
    ["a report with no added accounts", none, "b", true],
  ] as const)
    assert.equal(
      autoReviewAvailable(
        source({ cli: "claude-code", capabilities: new Set(["auto_review"]), cliUsage, account }),
      ),
      expected,
      name,
    );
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
  assert.equal(autoReviewAvailable(source({ row: ownKey, balance })), true);
  assert.equal(autoReviewAvailable(source({ row: ownKey, balance, keySpent: true })), false);
});

test("a turn's end marks or clears only the key that it ran on", () => {
  const openai = new Map([["web:openai", Symbol()]]);
  const both = new Map([...openai, ["web:openrouter", Symbol()]]);
  for (const [name, spent, key, code, after] of [
    ["a used-up key", openai, "web:openrouter", "provider_quota", both],
    ["a second failure", both, "web:openrouter", "provider_quota", both],
    ["a good turn", both, "web:openrouter", null, openai],
    ["a good turn on an unmarked key", openai, "web:openrouter", null, openai],
    ["no provider capacity", both, "web:openrouter", "capacity", both],
    ["an empty wallet", openai, "web:openrouter", "billing.insufficient_funds", openai],
    ["an error with no code", both, "web:openrouter", "", both],
    ["a turn that no saved key pays", both, null, "provider_quota", both],
  ] as const) {
    const next = spentKeysAfterTurn(spent, key, code, spent);
    assert.deepEqual([...next.keys()].sort(), [...after.keys()].sort(), name);
    // The same map means no new render.
    if (after === spent && code !== "provider_quota") assert.equal(next, spent, name);
  }
});

test("a good end clears only the mark that existed when its turn started", () => {
  const key = "web:openai";
  const none = new Map<string, symbol>();
  const first = spentKeysAfterTurn(none, key, "provider_quota", none);
  const second = spentKeysAfterTurn(first, key, "provider_quota", none);
  assert.equal(spentKeysAfterTurn(first, key, null, none), first, "no mark at the start");
  assert.equal(spentKeysAfterTurn(second, key, null, first), second, "a newer mark");
  assert.equal(spentKeysAfterTurn(second, key, null, second).size, 0, "the same mark");
});

test("a key's name tells the Web side's key from the Mac's key of the same provider", () => {
  assert.equal(savedKeyOf(ownKey, undefined), "web:openrouter");
  assert.equal(savedKeyOf(ownKey, "web"), "web:openrouter");
  assert.equal(savedKeyOf(ownKey, "local"), "local:openrouter");
  assert.equal(savedKeyOf(managed, "web"), null);
  assert.equal(savedKeyOf(undefined, "web"), null);
});
