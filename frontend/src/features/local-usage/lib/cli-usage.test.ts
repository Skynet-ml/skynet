import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  formatCount,
  formatCredits,
  formatPercent,
  formatReset,
  isRefreshing,
  mergeLoadingQuotas,
  RESET_RESULT_KEYS,
} from "./cli-usage.ts";
import type { CliUsageEntry, CliUsageReport } from "./cli-usage.ts";

void describe("cli usage formatting", () => {
  void it("groups counts for the locale", () => {
    assert.equal(formatCount(51234, "en"), "51,234");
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
  void it("has a message for an unsupported reset", () => {
    assert.equal(RESET_RESULT_KEYS.unsupported, "localUsage.reset.unsupported");
  });
});

void describe("mergeLoadingQuotas", () => {
  const entry = (cli: CliUsageEntry["cli"], quota: CliUsageEntry["quota"]) =>
    ({ cli, last_used_at: null, windows: {}, quota }) as unknown as CliUsageEntry;
  const report = (...clis: CliUsageEntry[]): CliUsageReport => ({ generated_at: "", windows: [], clis });

  void it("keeps the shown quota of a CLI whose read still runs", () => {
    const shown = report(entry("claude", { status: "ok", windows: [] }), entry("codex", { status: "loading", windows: [] }));
    const next = report(
      entry("claude", { status: "loading", windows: [], refreshing: true }),
      entry("codex", { status: "loading", windows: [], refreshing: true }),
    );
    const merged = mergeLoadingQuotas(next, shown);
    assert.deepEqual(merged.clis[0].quota, { status: "ok", windows: [], refreshing: true });
    assert.equal(merged.clis[1].quota.status, "loading");
  });

  void it("takes a finished read as it is", () => {
    const next = report(entry("claude", { status: "reconnect", windows: [] }));
    assert.deepEqual(mergeLoadingQuotas(next, report(entry("claude", { status: "ok", windows: [] }))), next);
  });

  void it("keeps the shown quota of each account on its own", () => {
    const claude = (quota: CliUsageEntry["quota"], ...accounts: NonNullable<CliUsageEntry["accounts"]>) =>
      report({ ...entry("claude", quota), accounts });
    const shown = claude(
      { status: "ok", windows: [], plan: "first" },
      { id: "a", name: "Work", quota: { status: "ok", windows: [], plan: "work" } },
    );
    const loading = { status: "loading" as const, windows: [], refreshing: true };
    const merged = mergeLoadingQuotas(
      claude({ status: "reconnect", windows: [] }, { id: "b", name: "New", quota: loading }, { id: "a", name: "Job", quota: loading }),
      shown,
    );
    assert.equal(merged.clis[0].quota.status, "reconnect");
    assert.deepEqual(merged.clis[0].accounts, [
      { id: "b", name: "New", quota: loading },
      { id: "a", name: "Job", quota: { status: "ok", windows: [], plan: "work", refreshing: true } },
    ]);
    assert.equal(isRefreshing(merged), true);
    assert.equal(isRefreshing(shown), false);
  });
});
