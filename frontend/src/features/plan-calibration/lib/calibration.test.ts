import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  SCHEDULE_DAYS,
  SCHEDULE_KEYS,
  formatDate,
  formatRatePercent,
  formatWhen,
  lastMeasuredAt,
  scheduleDays,
  scheduleValue,
  type CalibrationRate,
} from "./calibration.ts";

const rate = (measured_at: string): CalibrationRate => ({
  cli: "claude",
  limit: "weekly",
  model: "opus",
  percent_per_million_tokens: 0.35,
  measured_at,
});

void describe("schedule values", () => {
  void it("maps each schedule choice to a segment and back", () => {
    for (const days of SCHEDULE_DAYS) {
      const value = scheduleValue(days);
      assert.ok(value);
      assert.ok(SCHEDULE_KEYS[value]);
      assert.equal(scheduleDays(value), days);
    }
  });

  void it("turns off as null and matches no segment for an unknown day count", () => {
    assert.equal(scheduleValue(null), "off");
    assert.equal(scheduleDays("off"), null);
    assert.equal(scheduleValue(3), null);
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
