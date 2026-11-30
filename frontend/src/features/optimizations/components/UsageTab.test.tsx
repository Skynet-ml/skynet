/*
 * node --test cannot load .tsx, so this runs through jiti (UsageTab.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS='{"@/":"<abs>/src/","react-loading-skeleton/dist/skeleton.css":"<abs>/src/features/optimizations/components/__fixtures__/style-stub.ts"}' npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { Summary, UsageTabSkeleton } = await import("./UsageTab");

const shape = (patch: { apiRate?: boolean; cache?: boolean; splitCost?: boolean } = {}) => ({
  groupings: ["role" as const],
  grouping: "role" as const,
  rows: 2,
  splitCost: false,
  notModelAt: -1,
  ...patch,
});

const count = (html: string, pattern: RegExp) => html.match(pattern)?.length ?? 0;
const tiles = (html: string) => count(html, /min-w-0 space-y-1/g);

void describe("UsageTabSkeleton", () => {
  void it("draws the API-rate column a settled subscription run showed, with no summary strip", () => {
    const plain = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} shape={shape()} summary={false} />,
    );
    const apiRate = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} shape={shape({ apiRate: true })} summary={false} />,
    );
    assert.equal(count(apiRate, /<th\b/g), count(plain, /<th\b/g) + 1);
    assert.equal(count(apiRate, /<td\b/g), count(plain, /<td\b/g) + 3);
    assert.equal(tiles(apiRate), 0);
    assert.equal(tiles(plain), 0);
  });

  void it("draws the summary strip only for an active run", () => {
    const html = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} shape={shape({ apiRate: true })} summary />,
    );
    assert.equal(tiles(html), 3);
  });

  void it("draws the No limit tile of a This Mac run with no limit", () => {
    const html = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} noLimit shape={shape()} summary />,
    );
    assert.equal(tiles(html), 3);
  });

  void it("draws the plan share card and no money tiles or columns of a plan run", () => {
    const hosted = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} shape={shape({ cache: true, splitCost: true })} summary />,
    );
    const plan = renderToStaticMarkup(
      <UsageTabSkeleton
        budgeted={false}
        planShares={2}
        shape={shape({ cache: true, splitCost: true })}
        summary
      />,
    );
    assert.equal(count(plan, /<li\b/g), 2);
    assert.equal(count(hosted, /<li\b/g), 0);
    // Calls and tokens only; a hosted run adds spent so far and provider.
    assert.equal(tiles(plan), 2);
    assert.equal(tiles(hosted), 4);
    // No cost, provider or cache savings column.
    assert.equal(count(plan, /<th\b/g), count(hosted, /<th\b/g) - 3);
  });

  void it("draws no money tiles or columns of a This Mac run with no limit", () => {
    const html = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} noLimit shape={shape({ splitCost: true })} summary />,
    );
    const hosted = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} shape={shape({ splitCost: true })} summary />,
    );
    assert.equal(tiles(html), 3);
    assert.equal(count(html, /<li\b/g), 0);
    assert.equal(count(html, /<th\b/g), count(hosted, /<th\b/g) - 2);
  });

  void it("draws the Cached input and Cache savings columns the table showed", () => {
    const plain = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} shape={shape()} summary={false} />,
    );
    const cache = renderToStaticMarkup(
      <UsageTabSkeleton budgeted={false} shape={shape({ cache: true })} summary={false} />,
    );
    assert.equal(count(cache, /<th\b/g), count(plain, /<th\b/g) + 2);
    assert.equal(count(cache, /<td\b/g), count(plain, /<td\b/g) + 6);
  });
});

void describe("Summary budget tiles", () => {
  const row = {
    role: "task",
    model: "gpt",
    stage: null,
    candidate: null,
    billing: "byok",
    charged_cents: 123,
    provider_cents: 456,
    calls: 2,
    input_tokens: 10,
    output_tokens: 5,
    unpriced_calls: 0,
  };
  const usage = { rows: [row], settling: false, proposer: false };
  const budget = (patch: Record<string, unknown> = {}) => ({
    total_cents: 500,
    uncapped: false,
    reserved_cents: "50",
    available_cents: "350",
    ...patch,
  });

  function renderSummary(
    job: Record<string, unknown>,
    local: boolean,
    source?: "local" | "hosted",
  ): string {
    const before = process.env.APP_LOCAL_MODE;
    if (local) process.env.APP_LOCAL_MODE = "1";
    else delete process.env.APP_LOCAL_MODE;
    try {
      return renderToStaticMarkup(
        <TooltipProvider>
          <Summary
            job={{ optimization_id: "run-1", status: "running", ...job } as never}
            usage={usage as never}
            splitCost
            apiRatesNote={false}
            source={source}
          />
        </TooltipProvider>,
      );
    } finally {
      if (before === undefined) delete process.env.APP_LOCAL_MODE;
      else process.env.APP_LOCAL_MODE = before;
    }
  }

  void it("keeps a hosted run's limit, spent, provider, reserved and available tiles", () => {
    for (const local of [false, true]) {
      const html = renderSummary({ execution_budget: budget() }, local);
      assert.equal(tiles(html), 7);
      assert.match(html, /usage_tab\.summary\.spent_so_far/);
      assert.match(html, /\$1\.23/);
      assert.match(html, /usage_tab\.provider/);
      assert.match(html, /\$4\.56/);
      assert.match(html, /\$5\.00/);
      assert.match(html, /usage_tab\.summary\.reserved/);
      assert.match(html, /usage_tab\.summary\.available/);
    }
  });

  void it("keeps the money tiles of a hosted run with no limit in the Mac app", () => {
    const uncapped = { execution_budget: budget({ uncapped: true, total_cents: 100_000_000 }) };
    const hosted = renderSummary(uncapped, true, "hosted");
    assert.equal(tiles(hosted), 7);
    assert.match(hosted, /submit\.budget\.uncapped_short/);
    assert.match(hosted, /usage_tab\.summary\.spent_so_far/);
    assert.doesNotMatch(hosted, /submit\.v2\.optimizer\.budget\.no_limit/);
    const local = renderSummary(uncapped, true, "local");
    assert.equal(tiles(local), 3);
    assert.doesNotMatch(local, /\$/);
    assert.match(local, /submit\.v2\.optimizer\.budget\.no_limit/);
  });

  void it("shows no money limit, hold or balance for a plan run", () => {
    const shares = [
      { cli: "codex", limit: "weekly", percent: 20, used_percent: 5, stopped: false },
    ];
    const html = renderSummary(
      {
        execution_budget: budget({ uncapped: true, total_cents: 100_000_000, plan_shares: shares }),
      },
      true,
    );
    assert.doesNotMatch(html, /\$/);
    assert.doesNotMatch(
      html,
      /usage_tab\.summary\.(limit|spent_so_far|reserved|available)|usage_tab\.provider/,
    );
    assert.match(html, /usage_tab\.summary\.calls/);
    assert.match(html, /usage_tab\.summary\.tokens/);
  });

  void it("shows No limit once for a This Mac run without plan shares", () => {
    const html = renderSummary(
      { execution_budget: budget({ uncapped: true, total_cents: 100_000_000 }) },
      true,
    );
    assert.equal(tiles(html), 3);
    assert.doesNotMatch(html, /\$/);
    assert.equal(html.match(/submit\.v2\.optimizer\.budget\.no_limit/g)?.length, 1);
    assert.doesNotMatch(html, /submit\.budget\.uncapped_short/);
    assert.doesNotMatch(html, /usage_tab\.summary\.(reserved|available)/);
  });
});

void describe("PlanShareBars", () => {
  void it("draws one bar per share and marks the share that stopped the run", async () => {
    const { PlanShareBars } = await import("./PlanShareBars");
    const html = renderToStaticMarkup(
      <PlanShareBars
        shares={[
          { cli: "codex", limit: "weekly", percent: 20, used_percent: 5, stopped: false },
          { cli: "claude", limit: "model:opus", percent: 10, used_percent: 12, stopped: true },
        ]}
      />,
    );
    assert.equal(count(html, /role="progressbar"/g), 2);
    assert.match(html, /aria-valuemax="20" aria-valuenow="5"/);
    assert.equal(count(html, /usage_tab\.plan_share\.stopped_badge/g), 1);
    assert.equal(count(html, /usage_tab\.plan_share\.stopped</g), 1);
    assert.equal(count(html, /bg-destructive/g), 1);
  });
});
