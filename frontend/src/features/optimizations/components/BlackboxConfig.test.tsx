/*
 * node --test cannot load .tsx, so this runs through jiti (BlackboxConfig.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { createRequire, registerHooks } from "node:module";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import type { OptimizationStatusResponse } from "@/shared/types/api";

registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
const require = createRequire(import.meta.url);
// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { BlackboxConfigCard, runProposerHarness, runProposerLabel, runStopScore, shellJoin } = await import(
  "./BlackboxConfig"
);

const job = { optimization_id: "run-1", status: "running" } as OptimizationStatusResponse;

function render(payload: Record<string, unknown>): string {
  setClientLocale("en");
  return renderToStaticMarkup(
    <TooltipProvider>
      <BlackboxConfigCard job={job} payload={payload} />
    </TooltipProvider>,
  );
}

void describe("BlackboxConfigCard sandbox row", () => {
  void it("names the sandbox a run chose", () => {
    const html = render({ sandbox_provider: "docker" });
    // The UI catalog does not load under jiti, so its strings render as their keys.
    assert.match(html, /submit\.v2\.optimizer\.sandbox\.label/);
    assert.match(html, /submit\.runtime\.docker/);
  });

  void it("shows no sandbox row for a run that named none", () => {
    for (const payload of [{}, { sandbox_provider: null }, { sandbox_provider: "" }]) {
      assert.doesNotMatch(render(payload), /submit\.v2\.optimizer\.sandbox\.label/);
    }
  });
});

void describe("BlackboxConfigCard proposer rows", () => {
  // SummaryTabs opens on its first tab and a static render cannot click, so
  // this starts it on the Optimization tab, where the proposer rows are.
  function renderOptimizationTab(payload: Record<string, unknown>): string {
    const react = require("react") as { useState: typeof React.useState };
    const useState = react.useState;
    react.useState = ((initial: unknown) =>
      useState(initial === "general" ? "optimization" : initial)) as typeof React.useState;
    try {
      return render(payload);
    } finally {
      react.useState = useState;
    }
  }

  void it("shows the proposer settings of a repository run that staging has not read yet", () => {
    // An older run stored a tool-call cap and a no-score time. The page shows no row for them (SKY-1034).
    const html = renderOptimizationTab({
      target: { kind: "repo", repo: { repository: "o/r", editable_paths: ["."] } },
      proposer: {
        max_candidates_per_iter: 2,
        ralph: true,
        max_no_eval_seconds: 60,
        max_tool_calls: 5,
        install_command: "npm ci",
        run_command: "node agent.js",
      },
    });
    for (const key of [
      "submit.blackbox.proposer.max_candidates",
      "submit.blackbox.proposer.ralph",
      "optimization.config.proposer_install",
      "optimization.config.proposer_run",
    ]) {
      assert.match(html, new RegExp(key.replaceAll(".", "\\.")));
    }
    assert.doesNotMatch(html, /proposer_idle|max_tool_calls/);
    assert.doesNotMatch(html, /submit\.blackbox\.review\.proposer</);
    const named = renderOptimizationTab({ proposer: { harness: "codex", ralph: true } });
    assert.match(named, /submit\.blackbox\.review\.proposer</);
  });
});

void describe("runProposerHarness", () => {
  const staged = {
    kind: "repo",
    repo: { repository: "o/r", editable_paths: ["."], environment: {} },
  } as never;
  const unstaged = { kind: "repo", repo: { repository: "o/r", editable_paths: ["."] } } as never;

  void it("is Codex when the run chose no harness and no contract command applies", () => {
    assert.equal(runProposerHarness({ ralph: true }, {}), "codex");
    assert.equal(runProposerHarness({ ralph: true }, staged), "codex");
  });

  void it("keeps the custom harness that staging wrote from the contract file", () => {
    assert.equal(
      runProposerHarness({ harness: "custom", run_command: "node agent.js" }, staged),
      "custom",
    );
  });

  void it("is custom when the stored environment record names the contract file's command", () => {
    // The stored shape: the worker saves the environment record, not the staged proposer.
    const fromFile = {
      kind: "repo",
      repo: {
        repository: "o/r",
        editable_paths: ["."],
        environment: { outcome: { target: null }, proposer_entry: ["node", "agent/run.js"] },
      },
    } as never;
    assert.equal(runProposerHarness({ ralph: true }, fromFile), "custom");
  });

  void it("is none for a repository run that staging has not read yet, or with no proposer", () => {
    assert.equal(runProposerHarness({}, unstaged), null);
    assert.equal(runProposerHarness(null, {}), null);
  });
});

void describe("runProposerLabel", () => {
  // The proposer row is on the Optimization tab, which a static render does not show.
  void it("names the contract file's command for a stored run that uses it", () => {
    setClientLocale("en");
    const fromFile = {
      kind: "repo",
      repo: {
        repository: "o/r",
        editable_paths: ["."],
        environment: { outcome: { target: null }, proposer_entry: ["node", "agent/run.js"] },
      },
    } as never;
    const html = renderToStaticMarkup(<>{runProposerLabel({ ralph: true }, fromFile)}</>);
    // The UI catalog does not load under jiti, so the row text is its key, not "Codex".
    assert.match(html, /submit\.blackbox\.review\.proposer_file/);
    // The command is isolated left-to-right text, so RTL text around it cannot reorder its punctuation.
    assert.match(html, /<bdi dir="ltr">node agent\/run\.js<\/bdi>/);
    assert.notEqual(html, renderToStaticMarkup(<>{runProposerLabel({ ralph: true }, {})}</>));
    assert.equal(runProposerLabel({ harness: "pi" }, fromFile), runProposerLabel({ harness: "pi" }, {}));
  });
});

void describe("shellJoin", () => {
  void it("quotes each part like Python's shlex.join, so the run page matches the run-record note", () => {
    // Expected values from Python: shlex.join([...]).
    assert.equal(shellJoin(["node", "agent/run.js", "--fast"]), "node agent/run.js --fast");
    assert.equal(shellJoin(["{model}", "a b", ""]), "'{model}' 'a b' ''");
    assert.equal(shellJoin(["it's", "x=1,y@2%3+4:5"]), `'it'"'"'s' x=1,y@2%3+4:5`);
    assert.equal(shellJoin(["$HOME", "é"]), "'$HOME' 'é'");
  });
});

void describe("runStopScore", () => {
  const repo = (outcome: unknown) =>
    ({ kind: "repo", repo: { repository: "o/r", editable_paths: ["."], environment: { outcome } } }) as never;

  void it("gives the outcome target the server recorded from ascent.toml", () => {
    assert.equal(runStopScore({ max_scorer_runs: 8 }, repo({ target: 0.9, require: {} })), 0.9);
  });

  void it("falls back to the retired budget stop score of a stored run", () => {
    assert.equal(runStopScore({ max_scorer_runs: 8, stop_at_score: 0.75 } as never, {}), 0.75);
  });

  void it("gives no stop score when the run has none", () => {
    assert.equal(runStopScore({}, {}), null);
    assert.equal(runStopScore({}, repo({ target: null, require: {} })), null);
    assert.equal(runStopScore({ stop_at_score: null } as never, {}), null);
  });
});

void describe("BlackboxConfigCard scorer-run row", () => {
  // A static render cannot click, so this starts SummaryTabs on the Budget tab.
  function renderBudgetTab(payload: Record<string, unknown>): string {
    const react = require("react") as { useState: typeof React.useState };
    const useState = react.useState;
    react.useState = ((initial: unknown) =>
      useState(initial === "general" ? "budget" : initial)) as typeof React.useState;
    try {
      return render(payload);
    } finally {
      react.useState = useState;
    }
  }

  void it("shows No limit for a run with no scorer-run cap and the cap for a capped run (SKY-1032)", () => {
    const uncapped = renderBudgetTab({ budget: { max_scorer_runs: null } });
    assert.match(uncapped, /optimization\.blackbox\.config\.budget_runs_label/);
    assert.match(uncapped, /submit\.v2\.optimizer\.budget\.no_limit/);
    assert.doesNotMatch(uncapped, />—</);

    const capped = renderBudgetTab({ budget: { max_scorer_runs: 37 } });
    assert.match(capped, />37</);
    assert.doesNotMatch(capped, /submit\.v2\.optimizer\.budget\.no_limit/);
  });
});

void describe("BlackboxConfigCard budget slide for a This Mac run", () => {
  const budget = (patch: Record<string, unknown> = {}) => ({
    id: "b-1",
    total_cents: 100_000_000,
    uncapped: true,
    run_spent_cents: "0",
    reserved_cents: "0",
    job_id: "run-1",
    ...patch,
  });

  // A static render cannot click, so this starts SummaryTabs on the Budget tab.
  function renderBudget(
    runJob: Partial<OptimizationStatusResponse>,
    payload: Record<string, unknown> = { max_cost_cents: 100_000_000 },
    local = true,
    source?: "local" | "hosted",
  ): string {
    const react = require("react") as { useState: typeof React.useState };
    const useState = react.useState;
    react.useState = ((initial: unknown) =>
      useState(initial === "general" ? "budget" : initial)) as typeof React.useState;
    const before = process.env.APP_LOCAL_MODE;
    if (local) process.env.APP_LOCAL_MODE = "1";
    else delete process.env.APP_LOCAL_MODE;
    try {
      setClientLocale("en");
      return renderToStaticMarkup(
        <TooltipProvider>
          <BlackboxConfigCard
            job={{ ...job, status: "completed", ...runJob } as OptimizationStatusResponse}
            payload={payload}
            source={source}
          />
        </TooltipProvider>,
      );
    } finally {
      react.useState = useState;
      if (before === undefined) delete process.env.APP_LOCAL_MODE;
      else process.env.APP_LOCAL_MODE = before;
    }
  }

  const shares = [
    { cli: "codex", limit: "weekly", percent: 20, used_percent: 5, stopped: false },
    { cli: "claude", limit: "model:opus", percent: 10, used_percent: 10, stopped: true },
  ];

  void it("shows one bar for each plan share and no money", () => {
    const html = renderBudget({ execution_budget: budget({ plan_shares: shares }) as never });
    assert.equal(html.match(/role="progressbar"/g)?.length, 2);
    assert.match(html, /usage_tab\.plan_share\.weekly/);
    assert.match(html, /usage_tab\.plan_share\.model_weekly/);
    assert.doesNotMatch(html, /\$1,000,000/);
    assert.doesNotMatch(html, /submit\.budget\.label/);
    assert.doesNotMatch(html, /usage_tab\.summary\.spent/);
  });

  void it("marks the share that stopped the run", () => {
    const stopped = renderBudget({ execution_budget: budget({ plan_shares: shares }) as never });
    assert.equal(stopped.match(/usage_tab\.plan_share\.stopped_badge/g)?.length, 1);
    assert.equal(stopped.match(/usage_tab\.plan_share\.stopped</g)?.length, 1);
    assert.match(stopped, /bg-destructive/);

    const running = renderBudget({
      execution_budget: budget({ plan_shares: [shares[0]] }) as never,
    });
    assert.doesNotMatch(running, /usage_tab\.plan_share\.stopped/);
  });

  void it("reads the shares from the terminal evidence when the job has no budget", () => {
    const html = renderBudget({
      execution_budget: null,
      terminal_evidence: { execution_budget: budget({ plan_shares: shares }) } as never,
    });
    assert.equal(html.match(/role="progressbar"/g)?.length, 2);
  });

  void it("shows No limit once and no money for a run without plan shares", () => {
    // A scorer-run cap keeps that row from also saying No limit.
    const html = renderBudget(
      { execution_budget: budget() as never },
      { max_cost_cents: 100_000_000, budget: { max_scorer_runs: 10 } },
    );
    assert.match(html, /submit\.budget\.label/);
    assert.equal(html.match(/submit\.v2\.optimizer\.budget\.no_limit/g)?.length, 1);
    assert.doesNotMatch(html, /\$1,000,000/);
    assert.doesNotMatch(html, /usage_tab\.pace\.spent_uncapped/);
    assert.doesNotMatch(html, /role="progressbar"/);
  });

  void it("keeps a hosted run with no limit in money mode in the Mac app", () => {
    const uncapped = { execution_budget: budget() as never };
    const payload = { max_cost_cents: 100_000_000, budget: { max_scorer_runs: 10 } };
    const hosted = renderBudget(uncapped, payload, true, "hosted");
    assert.match(hosted, /usage_tab\.pace\.spent_uncapped/);
    assert.doesNotMatch(hosted, /submit\.v2\.optimizer\.budget\.no_limit/);
    const local = renderBudget(uncapped, payload, true, "local");
    assert.doesNotMatch(local, /usage_tab\.pace\.spent_uncapped/);
    assert.equal(local.match(/submit\.v2\.optimizer\.budget\.no_limit/g)?.length, 1);
  });

  void it("keeps a hosted run's money limit", () => {
    const hosted = budget({ total_cents: 500, uncapped: false, run_spent_cents: "100" });
    for (const html of [
      renderBudget({ execution_budget: hosted as never }, { max_cost_cents: 500 }, false),
      // The Mac app shows hosted runs too; a capped budget marks them.
      renderBudget({ execution_budget: hosted as never }, { max_cost_cents: 500 }, true),
    ]) {
      assert.match(html, /\$5\.00/);
      assert.match(html, /usage_tab\.pace\.spent_of_limit/);
      assert.equal(html.match(/role="progressbar"/g)?.length, 1);
      assert.doesNotMatch(html, /usage_tab\.plan_share/);
    }
  });
});
