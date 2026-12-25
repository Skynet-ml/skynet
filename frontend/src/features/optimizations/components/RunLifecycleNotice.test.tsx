/*
 * node --test cannot load .tsx, so this runs through jiti (RunLifecycleNotice.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS='{"@/":"<abs>/src/","react-loading-skeleton/dist/skeleton.css":"<abs>/src/features/optimizations/components/__fixtures__/style-stub.ts"}' npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it, mock } from "node:test";
import { JSDOM } from "jsdom";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { toast } from "react-toastify";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { RunLifecycleNotice } = await import("./RunLifecycleNotice");
const { StatusBadge } = await import("@/shared/ui/status-badge");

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

void describe("RunLifecycleNotice on a This Mac run", () => {
  void it("keeps the raise form when a capped run reaches its usage limit", () => {
    const html = renderNotice({ execution_budget: budget() }, { local: true, source: "local" });
    assert.match(html, /optimization\.budget_reached\.title/);
    assert.match(html, /<form\b/);
    assert.doesNotMatch(html, /optimization\.account_empty/);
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

void describe("RunLifecycleNotice after a sandbox traffic stop", () => {
  const stops = [
    ["sandbox_traffic", "used"],
    ["sandbox_traffic_unmeasured", "unmeasured"],
  ] as const;

  void it("tells the true reason and gives no budget or funds advice", () => {
    for (const [cause, reason] of stops) {
      for (const uncapped of [false, true]) {
        const html = renderNotice(
          {
            result_availability: "none",
            execution_budget: budget({ uncapped }),
            terminal_evidence: {
              stop_cause: cause,
              final_evaluation_reason: "budget_reached",
              final_evaluation_completed: false,
            },
          },
          { local: false },
        );
        assert.match(html, /optimization\.traffic_stop\.title/);
        assert.match(html, new RegExp(`optimization\\.traffic_stop\\.${reason}`));
        assert.match(html, /optimization\.traffic_stop\.no_result/);
        assert.match(html, /optimization\.traffic_stop\.final_not_run/);
        assert.doesNotMatch(html, /optimization\.(budget_|account_empty)/);
        assert.doesNotMatch(html, /<form\b/);
      }
    }
  });

  void it("still says which version is saved", () => {
    const html = renderNotice(
      { execution_budget: budget(), terminal_evidence: { stop_cause: "sandbox_traffic" } },
      { local: false },
    );
    assert.match(html, /optimization\.traffic_stop\.used/);
    assert.match(html, /optimization\.budget_reached\.saved/);
  });

  void it("keeps the budget notice for a cause it does not know", () => {
    const html = renderNotice(
      { execution_budget: budget(), terminal_evidence: { stop_cause: "other" } },
      { local: false },
    );
    assert.match(html, /optimization\.budget_reached\.title/);
    assert.match(html, /<form\b/);
  });

  void it("shows the given label in the badge, not the status word", () => {
    const html = renderToStaticMarkup(<StatusBadge status="stopped" label="Halted" />);
    assert.match(html, /Halted/);
    assert.doesNotMatch(renderToStaticMarkup(<StatusBadge status="stopped" />), /Halted/);
  });

  void it("names the traffic in the toast when a running run stops", async () => {
    const dom = new JSDOM("<!doctype html><html><body></body></html>");
    Object.assign(dom.window, {
      __APP_MESSAGES__: {
        "optimization.budget_stop.toast": "{title}. {result}",
        "optimization.traffic_stop.title": "Halted",
        "optimization.traffic_stop.used": "Traffic used",
      },
    });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const info = mock.method(toast, "info", () => "toast");
    const { createRoot } = await import("react-dom/client");
    const root = createRoot(dom.window.document.body);
    const show = (job: Record<string, unknown>) =>
      React.act(async () =>
        root.render(<RunLifecycleNotice job={{ optimization_id: "run-1", ...job } as never} />),
      );
    try {
      await show({ status: "running" });
      await show({
        status: "stopped",
        stop_reason: "budget_reached",
        terminal_evidence: { stop_cause: "sandbox_traffic" },
      });
      assert.deepEqual(
        info.mock.calls.map((call) => (call.arguments as unknown[])[0]),
        ["Halted. Traffic used"],
      );
    } finally {
      await React.act(async () => root.unmount());
      info.mock.restore();
      for (const name of ["window", "document", "IS_REACT_ACT_ENVIRONMENT"])
        Reflect.deleteProperty(globalThis, name);
      dom.window.close();
    }
  });
});
