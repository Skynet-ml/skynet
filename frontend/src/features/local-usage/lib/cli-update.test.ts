import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { formatMegabytes, updateFraction, updateId, type CliUpdateProgress } from "./cli-update.ts";

const at = (bytes: number | null, total: number | null): CliUpdateProgress => ({
  status: "running",
  bytes,
  total,
  version: null,
  reason: null,
});

void describe("CLI update values", () => {
  void it("gives a fraction only when both numbers are known", () => {
    assert.equal(updateFraction(at(50, 200)), 0.25);
    assert.equal(updateFraction(at(0, 200)), 0);
    assert.equal(updateFraction(at(300, 200)), 1);
    assert.equal(updateFraction(at(null, 200)), null);
    assert.equal(updateFraction(at(50, null)), null);
    assert.equal(updateFraction(at(50, 0)), null);
  });

  void it("writes sizes in whole megabytes of the locale", () => {
    assert.equal(formatMegabytes(177_929_905, "en"), "178 MB");
    assert.match(formatMegabytes(1_234_000_000, "de"), /^1\.234\sMB$/);
  });

  void it("maps a usage tab to its host provider", () => {
    assert.equal(updateId("claude"), "claude-code");
    assert.equal(updateId("codex"), "codex-cli");
    assert.equal(updateId("droid"), "acp:factory-droid");
    assert.equal(updateId("antigravity"), "antigravity");
    assert.equal(updateId("acp:demo"), "acp:demo");
  });
});
