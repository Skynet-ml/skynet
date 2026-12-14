import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  formatCount,
  formatCredits,
  formatPercent,
  formatReset,
  formatTime,
  lowerModel,
  RESET_RESULT_KEYS,
  usableResets,
  type CliQuota,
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

void describe("limit resets", () => {
  const report = (cli: "claude" | "codex", resets: number): CliUsageReport => ({
    generated_at: "2026-12-14T12:00:00+00:00",
    windows: ["5h", "7d"],
    clis: [
      {
        cli,
        last_used_at: null,
        cap: null,
        windows: {
          "5h": { calls: 0, failed_calls: 0, runs: 0, input_tokens: 0, output_tokens: 0 },
          "7d": { calls: 0, failed_calls: 0, runs: 0, input_tokens: 0, output_tokens: 0 },
        },
        quota: {
          status: "ok",
          windows: [],
          credits: { balance: null, resets_available: resets, resets_expire_at: null },
        },
      },
    ],
  });

  void it("offers only Codex resets, and only when one is left", () => {
    assert.deepEqual(usableResets(report("codex", 2), "codex"), { left: 2 });
    assert.equal(usableResets(report("codex", 0), "codex"), null);
    assert.equal(usableResets(report("claude", 2), "claude"), null);
    assert.equal(usableResets(null, "codex"), null);
  });

  void it("has a message for an unsupported reset", () => {
    assert.equal(RESET_RESULT_KEYS.unsupported, "localUsage.reset.unsupported");
  });
});

void describe("lowerModel", () => {
  const rows = [
    { value: "anthropic/claude-fable-5", name: "Claude Fable 5" },
    { value: "anthropic/claude-sonnet-5.5", name: "Claude Sonnet 5.5" },
  ];
  const quota = (week: number, fable: number): CliQuota => ({
    status: "ok",
    windows: [{ window: "7d", used_percent: week, resets_at: null }],
    models: [{ name: "Fable", used_percent: fable, resets_at: null }],
  });

  void it("offers a model that the full model limit does not cover", () => {
    assert.equal(lowerModel(quota(73, 100), "Claude Fable 5", rows)?.value, "anthropic/claude-sonnet-5.5");
  });

  void it("offers nothing when a shared window is full, or no model limit stopped the model", () => {
    assert.equal(lowerModel(quota(100, 100), "Claude Fable 5", rows), null);
    assert.equal(lowerModel(quota(73, 40), "Claude Fable 5", rows), null);
    assert.equal(lowerModel(quota(73, 100), "Claude Sonnet 5.5", rows), null);
    assert.equal(lowerModel({ status: "unknown", windows: [] }, "Claude Fable 5", rows), null);
    assert.equal(lowerModel(undefined, "Claude Fable 5", rows), null);
  });
});
