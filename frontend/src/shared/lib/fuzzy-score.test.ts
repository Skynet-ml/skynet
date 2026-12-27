import assert from "node:assert/strict";
import { test } from "node:test";

import { fuzzyScore, fuzzyScoreEntry } from "./fuzzy-score.ts";

test("no match scores 0", () => {
  assert.equal(fuzzyScore("xyz", "Settings"), 0);
  assert.equal(fuzzyScore("", "Settings"), 0);
  assert.equal(fuzzyScore("sgz", "Settings"), 0);
});

test("the letters must come in order", () => {
  assert.ok(fuzzyScore("stg", "Settings") > 0);
  assert.equal(fuzzyScore("gts", "Settings"), 0);
});

test("the match ignores case", () => {
  assert.equal(fuzzyScore("SET", "settings"), fuzzyScore("set", "Settings"));
});

test("an exact match beats a prefix, and a prefix beats a scattered match", () => {
  const exact = fuzzyScore("runs", "Runs");
  const prefix = fuzzyScore("runs", "Runs and results");
  const scattered = fuzzyScore("runs", "Return unused sandboxes");
  assert.ok(exact > prefix);
  assert.ok(prefix > scattered);
  assert.ok(scattered > 0);
});

test("a word start beats a match inside a word", () => {
  assert.ok(fuzzyScore("key", "API keys") > fuzzyScore("key", "Monkeys"));
});

test("every term must match the label or an extra", () => {
  assert.ok(fuzzyScoreEntry("api billing", "API keys", ["billing"]) > 0);
  assert.equal(fuzzyScoreEntry("api zzz", "API keys", ["billing"]), 0);
  assert.equal(fuzzyScoreEntry("   ", "API keys"), 0);
});

test("a label match beats the same match in an extra", () => {
  assert.ok(
    fuzzyScoreEntry("wallet", "Wallet") > fuzzyScoreEntry("wallet", "Billing", ["wallet"]),
  );
  assert.ok(fuzzyScoreEntry("wallet", "Billing", [null, undefined, "wallet"]) > 0);
});

test("a Turkish dotted capital I matches itself and a small i", () => {
  assert.ok(fuzzyScore("İmleç", "İmleç") > 0);
  assert.equal(fuzzyScore("imleç", "İmleç"), fuzzyScore("imleç", "Imleç"));
  assert.ok(fuzzyScore("İmleç", "imleç") > 0);
  assert.equal(fuzzyScore("ımleç", "İmleç"), 0);
});
