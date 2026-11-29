/*
 * node --test cannot load .tsx, so this runs through jiti (RunLifecycleNotice.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS='{"@/":"<abs>/src/","react-loading-skeleton/dist/skeleton.css":"<abs>/src/features/optimizations/components/__fixtures__/style-stub.ts"}' npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { RunLifecycleNotice } = await import("./RunLifecycleNotice");

const budget = (patch: Record<string, unknown> = {}) => ({
  id: "budget-1",
  revision: 1,
  total_cents: 500,
  uncapped: false,
  run_spent_cents: "500",
  reserved_cents: "0",
  available_cents: "0",
  pending_operations: 0,
  ...patch,
});

const shares = (stopped: boolean) => [
  { cli: "codex", limit: "weekly", percent: 20, used_percent: stopped ? 20 : 5, stopped },
];

function renderNotice(
  job: Record<string, unknown>,
  { local, source }: { local: boolean; source?: "local" | "hosted" },
): string {
  const before = process.env.APP_LOCAL_MODE;
  if (local) process.env.APP_LOCAL_MODE = "1";
  else delete process.env.APP_LOCAL_MODE;
  try {
    return renderToStaticMarkup(
      <RunLifecycleNotice
        job={
          {
            optimization_id: "run-1",
            status: "stopped",
            stop_reason: "budget_reached",
            result_availability: "evaluated",
            resumable: true,
            ...job,
          } as never
        }
        canEdit
        source={source}
      />,
    );
  } finally {
    if (before === undefined) delete process.env.APP_LOCAL_MODE;
    else process.env.APP_LOCAL_MODE = before;
  }
}

const planBudget = (stopped: boolean) =>
  budget({ uncapped: true, total_cents: 100_000_000, plan_shares: shares(stopped) });

void describe("RunLifecycleNotice on a This Mac run", () => {
  void it("titles a plan stop by the plan share and shows its bars", () => {
    const html = renderNotice(
      { status: "failed", stop_reason: null, execution_budget: planBudget(true) },
      { local: true, source: "local" },
    );
    assert.match(html, /usage_tab\.plan_share\.stopped_title/);
    assert.doesNotMatch(html, /optimization\.budget_reached\.title/);
    // The stopped bar says the run kept its best result, so the body is not repeated.
    assert.doesNotMatch(html, /optimization\.budget_reached\.saved/);
    assert.match(html, /role="progressbar"/);
    assert.match(html, /usage_tab\.plan_share\.stopped</);
  });

  void it("offers no account top-up, raise or continue for a plan stop", () => {
    const html = renderNotice(
      { execution_budget: planBudget(true) },
      { local: true, source: "local" },
    );
    assert.doesNotMatch(html, /optimization\.account_empty/);
    assert.doesNotMatch(html, /optimization\.budget_raise/);
    assert.doesNotMatch(html, /optimization\.budget_reached\.raise_hint/);
    assert.doesNotMatch(html, /<form\b/);
    assert.doesNotMatch(html, /\$/);
  });

  void it("shows nothing while no plan share stopped the run", () => {
    const html = renderNotice(
      { status: "failed", stop_reason: null, execution_budget: planBudget(false) },
      { local: true, source: "local" },
    );
    assert.equal(html, "");
  });

  void it("offers no account top-up or raise for a budget stop with no limit", () => {
    const html = renderNotice(
      { execution_budget: budget({ uncapped: true, total_cents: 100_000_000 }) },
      { local: true, source: "local" },
    );
    assert.match(html, /optimization\.budget_reached\.title/);
    assert.doesNotMatch(html, /optimization\.account_empty/);
    assert.doesNotMatch(html, /optimization\.budget_raise/);
    assert.doesNotMatch(html, /<form\b/);
  });

  void it("shows no pause notice for a projection pause", () => {
    const html = renderNotice(
      {
        status: "paused",
        stop_reason: "budget_projected",
        execution_budget: budget({ uncapped: true, total_cents: 100_000_000 }),
      },
      { local: true, source: "local" },
    );
    assert.equal(html, "");
  });
});

void describe("RunLifecycleNotice on a hosted run", () => {
  void it("keeps the raise form of a capped budget stop, also in the Mac app", () => {
    for (const local of [false, true]) {
      const html = renderNotice(
        { execution_budget: budget() },
        { local, source: local ? "hosted" : undefined },
      );
      assert.match(html, /optimization\.budget_reached\.title/);
      assert.match(html, /optimization\.budget_reached\.saved/);
      assert.match(html, /optimization\.budget_reached\.raise_hint/);
      assert.match(html, /<form\b/);
      assert.match(html, /optimization\.budget_raise\.action/);
      assert.doesNotMatch(html, /usage_tab\.plan_share/);
    }
  });

  void it("tells a hosted run with no limit in the Mac app to top up the account", () => {
    const html = renderNotice(
      { execution_budget: budget({ uncapped: true, total_cents: 100_000_000 }) },
      { local: true, source: "hosted" },
    );
    assert.match(html, /optimization\.account_empty\.title/);
    assert.match(html, /optimization\.account_empty\.body/);
    assert.doesNotMatch(html, /<form\b/);
  });

  void it("keeps the projection pause notice and raise form", () => {
    const html = renderNotice(
      {
        status: "paused",
        stop_reason: "budget_projected",
        execution_budget: budget(),
        terminal_evidence: {
          budget_projection: {
            done_calls: 4,
            planned_calls: 10,
            spent_cents: 200,
            projected_cents: 600,
            limit_cents: 500,
          },
        },
      },
      { local: false },
    );
    assert.match(html, /optimization\.budget_projected\.title/);
    assert.match(html, /optimization\.budget_projected\.body/);
    assert.match(html, /<form\b/);
  });
});
