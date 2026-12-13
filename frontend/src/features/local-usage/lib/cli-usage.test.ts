import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  formatCount,
  formatCredits,
  formatMegabytes,
  formatPercent,
  formatReset,
  formatTime,
  updateFraction,
  usableResets,
  type CliResets,
  type CliUsageReport,
} from "./cli-usage.ts";

void describe("cli usage formatting", () => {
  void it("groups counts for the locale", () => {
    assert.equal(formatCount(51234, "en"), "51,234");
  });

  void it("returns null for a time that does not parse", () => {
    assert.equal(formatTime("not a time", "en"), null);
    assert.ok(formatTime("2026-11-06T11:00:00+00:00", "en"));
  });

  void it("formats a percent as a whole number in 0 to 100", () => {
    assert.equal(formatPercent(22.4, "en"), "22%");
    assert.equal(formatPercent(130, "en"), "100%");
    assert.equal(formatPercent(-5, "en"), "0%");
  });

  void it("formats a reset time with its weekday", () => {
    assert.equal(formatReset("bad", "en"), null);
    assert.match(formatReset("2026-11-12T15:00:00+00:00", "en") ?? "", /day/);
  });
});

void describe("formatCredits", () => {
  void it("rounds a credit balance to a whole number", () => {
    assert.equal(formatCredits(2453.717819, "en"), "2,454");
    assert.equal(formatCredits(12.2, "en"), "12");
  });
});

void describe("usableResets", () => {
  const report = (resets: CliResets | null): CliUsageReport =>
    ({
      clis: [{ cli: "claude", quota: { status: "ok", windows: [], resets } }],
    }) as unknown as CliUsageReport;

  void it("returns the resets only when one is left and the CLI can use it now", () => {
    const ready = { left: 2, expires_at: null, can_use: true };
    assert.deepEqual(usableResets(report(ready), "claude"), ready);
    assert.equal(usableResets(report({ ...ready, can_use: false }), "claude"), null);
    assert.equal(usableResets(report({ ...ready, left: 0 }), "claude"), null);
    assert.equal(usableResets(report(null), "claude"), null);
    assert.equal(usableResets(report(ready), "codex"), null);
    assert.equal(usableResets(null, "claude"), null);
  });
});

void describe("update progress", () => {
  void it("gives the downloaded part only when both the count and the size are known", () => {
    assert.equal(updateFraction({ status: "running", bytes: 120_000_000, total: 300_000_000 }), 0.4);
    assert.equal(updateFraction({ status: "running", bytes: 400, total: 300 }), 1);
    assert.equal(updateFraction({ status: "running", bytes: null, total: 300 }), null);
    assert.equal(updateFraction({ status: "running", bytes: 10, total: null }), null);
    assert.equal(updateFraction({ status: "running", bytes: 10, total: 0 }), null);
    assert.equal(updateFraction(null), null);
  });

  void it("formats a download size in whole megabytes", () => {
    assert.equal(formatMegabytes(319_535_184, "en"), "320 MB");
    assert.equal(formatMegabytes(0, "en"), "0 MB");
  });
});
