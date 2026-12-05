import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  formatDate,
  formatDuration,
  formatRatePercent,
  formatWhen,
  lastMeasuredAt,
  modelRate,
  type CalibrationRate,
} from "./calibration.ts";

const rate = (measured_at: string): CalibrationRate => ({
  cli: "claude",
  limit: "weekly",
  model: "opus",
  percent_per_million_tokens: 0.35,
  measured_at,
});

void describe("modelRate", () => {
  void it("returns only the model's weekly plan rate, never a model-limit rate", () => {
    const modelLimit: CalibrationRate = { ...rate("2026-11-20T10:00:00Z"), limit: "model:opus", percent_per_million_tokens: 4 };
    const weekly = rate("2026-11-20T10:00:00Z");
    assert.equal(modelRate([modelLimit], "claude", "opus"), null);
    assert.equal(modelRate([modelLimit, weekly], "claude", "opus"), weekly);
    assert.equal(modelRate([weekly], "codex", "opus"), null);
  });
});

void describe("lastMeasuredAt", () => {
  void it("returns the newest measured time, or null with no rate", () => {
    assert.equal(lastMeasuredAt([]), null);
    assert.equal(
      lastMeasuredAt([rate("2026-11-01T10:00:00Z"), rate("2026-11-20T10:00:00Z"), rate("2026-11-05T10:00:00Z")]),
      "2026-11-20T10:00:00Z",
    );
  });
});

void describe("calibration formatting", () => {
  void it("formats a percent of a limit with up to two decimals", () => {
    assert.equal(formatRatePercent(0.35, "en"), "0.35%");
    assert.equal(formatRatePercent(12, "en"), "12%");
    assert.equal(formatRatePercent(0.1234, "en"), "0.12%");
  });

  void it("returns null for a missing or bad time", () => {
    assert.equal(formatWhen(null, "en"), null);
    assert.equal(formatWhen("not a time", "en"), null);
    assert.equal(formatDate("not a time", "en"), null);
    assert.ok(formatWhen("2026-11-20T10:00:00Z", "en"));
    assert.match(formatDate("2026-11-20T10:00:00Z", "en") ?? "", /2026/);
  });
});

void describe("formatDuration", () => {
  void it("says seconds, then whole minutes, then hours from one hour", () => {
    const start = "2026-11-20T10:00:00Z";
    assert.equal(formatDuration(start, "2026-11-20T10:00:42Z", "en"), "42 seconds");
    assert.equal(formatDuration(start, "2026-11-20T10:45:00Z", "en"), "45 minutes");
    assert.equal(formatDuration(start, "2026-11-20T10:59:35Z", "en"), "1 hour");
    assert.equal(formatDuration(start, "2026-11-20T14:05:00Z", "en"), "4.1 hours");
    assert.equal(formatDuration(start, "not a time", "en"), null);
  });
});
