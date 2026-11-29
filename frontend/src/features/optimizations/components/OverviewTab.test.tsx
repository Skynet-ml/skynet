/*
 * node --test cannot load .tsx, so this runs through jiti (OverviewTab.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS='{"@/":"<abs>/src/","react-loading-skeleton/dist/skeleton.css":"<abs>/src/features/optimizations/components/__fixtures__/style-stub.ts"}' npx jiti <this file>
 */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { OverviewTab } = await import("./OverviewTab");
const { OVERVIEW_FIXTURES, overviewFixture } = await import("./__fixtures__/overview");

type Fixture = (typeof OVERVIEW_FIXTURES)[number];

function render(fixture: Fixture): string {
  const inner = (
    <OverviewTab
      job={fixture.job}
      isActive={false}
      scorePoints={fixture.scorePoints}
      payload={fixture.payload}
    />
  );
  return renderToStaticMarkup(<TooltipProvider>{inner}</TooltipProvider>);
}

// The score cards keep the current theme's colours: plain baseline card, the
// on-primary optimized card, a muted card for a non-negative change.
const BASELINE_CARD = "rounded-xl border border-border/50 bg-card p-6 text-center";
const OPTIMIZED_CARD = "rounded-xl border on-primary p-6 text-center";
const IMPROVEMENT_CARD = "border-border bg-muted/50";

void describe("finished-run Overview fixtures", () => {
  for (const fixture of OVERVIEW_FIXTURES) {
    void it(`${fixture.name} renders the Overview`, () => {
      const html = render(fixture);
      const { expect } = fixture;

      assert.ok(!html.includes("optimization.result."), "no Guided result card copy");

      assert.ok(html.includes("data-stage-tracker"), "pipeline stages");

      for (const cls of [BASELINE_CARD, OPTIMIZED_CARD, IMPROVEMENT_CARD]) {
        assert.equal(html.includes(cls), expect.scoreCards, `score card class: ${cls}`);
      }

      assert.ok(
        !html.includes("auto.features.optimizations.components.overviewtab.1<"),
        "no LM call count card",
      );
      assert.ok(!html.includes("run-overview-classic"), "no scoped 10-09 palette");
      assert.ok(!html.includes("optimization.blackbox.stats.scorer_runs"), "no scorer-run card");
      assert.equal(/stage\.hillClimbing/i.test(html), expect.climb, "hill-climb stage");
    });
  }

  void it("shows the score progression card only when there is a series", () => {
    const fixture = overviewFixture("oa-gepa");
    assert.ok(render(fixture).includes("overviewtab.4"));
    assert.ok(!render({ ...fixture, scorePoints: [] }).includes("overviewtab.4"));
  });

  void it("says no score, never 0, for a finished version with a failed case", () => {
    const fixture = overviewFixture("oa-gepa");
    const job = {
      ...fixture.job,
      blackbox_result: {
        ...fixture.job.blackbox_result!,
        baseline_score: null,
        metric_improvement: null,
      },
    };
    const html = render({ ...fixture, job });
    assert.ok(html.includes(BASELINE_CARD), "score cards");
    assert.ok(html.includes("optimization.overview.no_score"), "no score");
    assert.ok(html.includes(">0.78<"), "the scored version");
  });

  void it("says no score on both cards when a successful run scored neither version", () => {
    const fixture = overviewFixture("oa-gepa");
    const job = {
      ...fixture.job,
      blackbox_result: {
        ...fixture.job.blackbox_result!,
        baseline_score: null,
        best_score: null,
        metric_improvement: null,
      },
    };
    const html = render({ ...fixture, job });
    assert.ok(html.includes(BASELINE_CARD) && html.includes(OPTIMIZED_CARD), "score cards");
    assert.equal(html.split("optimization.overview.no_score").length - 1, 2, "no score twice");
  });

  void it("never marks the final stages skipped when a successful run scored neither version", () => {
    const fixture = overviewFixture("oa-gepa");
    assert.ok(!render(fixture).includes("pipeline.stage.skipped"), "the scored run skips nothing");
    const job = {
      ...fixture.job,
      blackbox_result: {
        ...fixture.job.blackbox_result!,
        baseline_score: null,
        best_score: null,
        metric_improvement: null,
      },
    };
    assert.ok(!render({ ...fixture, job }).includes("pipeline.stage.skipped"), "no skipped stage");
  });

  for (const status of ["failed", "cancelled"] as const) {
    void it(`shows no score cards for a ${status} run with one partial score`, () => {
      const fixture = overviewFixture("oa-gepa");
      const job = {
        ...fixture.job,
        status,
        blackbox_result: { ...fixture.job.blackbox_result!, baseline_score: null, metric_improvement: null },
      };
      const html = render({ ...fixture, job });
      assert.ok(!html.includes(BASELINE_CARD), "no score cards");
      assert.ok(!html.includes("optimization.overview.no_score"), "no 'no score' label");
    });
  }

  void it("SKY-750: says lower is better and counts a lower minimize score as a gain", () => {
    const fixture = overviewFixture("oa-gepa");
    const job = {
      ...fixture.job,
      blackbox_result: {
        ...fixture.job.blackbox_result!,
        baseline_score: 0.78,
        best_score: 0.42,
        metric_improvement: null,
        direction: "minimize" as const,
      },
    };
    const html = render({ ...fixture, job });
    assert.ok(html.includes("optimization.overview.lower_is_better"), "lower is better");
    assert.ok(html.includes("+0.36"), "the gain is positive");
    assert.ok(!html.includes("--danger-dim"), "the improvement card is not red");
    assert.ok(!render(fixture).includes("optimization.overview.lower_is_better"), "maximize");
  });

  void it("never says no score for a stopped run that missed its final score", () => {
    const fixture = overviewFixture("oa-gepa");
    const job = {
      ...fixture.job,
      status: "stopped" as const,
      blackbox_result: { ...fixture.job.blackbox_result!, best_score: null, metric_improvement: null },
    };
    const html = render({ ...fixture, job });
    assert.ok(html.includes(BASELINE_CARD), "score cards");
    assert.ok(!html.includes("optimization.overview.no_score"), "no 'no score' label");
  });

  void it("shows a count with no percent or bar for a running run with no scorer-run cap (SKY-1032)", () => {
    const fixture = overviewFixture("oa-gepa");
    const running = (latest_metrics: Record<string, unknown>) =>
      renderToStaticMarkup(
        <TooltipProvider>
          <OverviewTab
            job={{ ...fixture.job, status: "running", latest_metrics }}
            isActive
            scorePoints={fixture.scorePoints}
            payload={fixture.payload}
          />
        </TooltipProvider>,
      );
    const uncapped = running({ tqdm_desc: "scorer runs", tqdm_n: 37, tqdm_total: null, tqdm_percent: null });
    assert.ok(uncapped.includes("optimization.progress.blackbox"), "the progress card shows");
    assert.ok(uncapped.includes(">37<"), "the count shows");
    assert.ok(!uncapped.includes("/100000") && !/\d%</.test(uncapped), "no fake total or percent");
    const capped = running({ tqdm_desc: "scorer runs", tqdm_n: 50, tqdm_total: 200, tqdm_percent: 25 });
    assert.ok(capped.includes(">25%<") && capped.includes(">50/200<"), "a capped run keeps its percent and total");
  });

  void it("formats scores raw", () => {
    const html = render(overviewFixture("oa-gepa"));
    assert.ok(html.includes(">0.42<") && html.includes(">0.78<"), "raw black-box scores");
  });
});

void describe("detail page result layout", () => {
  const dir = path.dirname(new URL(import.meta.url).pathname);

  void it("no longer ships the Guided result card", () => {
    assert.ok(!fs.existsSync(path.join(dir, "RunResultCard.tsx")));
    const view = fs.readFileSync(path.join(dir, "OptimizationDetailView.tsx"), "utf8");
    assert.ok(!view.includes("RunResultCard"));
    assert.ok(!view.includes("resultCard"));
  });

  void it("shows the not-held-out notice once, just above the run summary card", () => {
    const view = fs.readFileSync(path.join(dir, "OptimizationDetailView.tsx"), "utf8");
    assert.equal(view.match(/<HeldOutNotice /g)?.length, 1);
    const notice = view.indexOf("<HeldOutNotice ");
    const summary = view.indexOf(
      '<div className="rounded-xl border border-border/40 bg-card p-4 sm:p-5">',
    );
    assert.ok(notice > 0 && notice < summary, "notice renders before the summary card");
    assert.ok(!view.slice(notice, summary).includes("<div"), "nothing else sits between them");
    const gate = view.lastIndexOf("{jobIsBlackbox", notice);
    assert.ok(
      view.slice(gate, notice).includes("isNotHeldOut("),
      "the FadeIn wrapper renders only with the notice, so no empty gap sits above the summary",
    );

    const fixture = overviewFixture("oa-gepa");
    const job = {
      ...fixture.job,
      blackbox_result: {
        ...fixture.job.blackbox_result!,
        split_counts: {
          train: 2,
          val: 1,
          test: 0,
          held_out: false,
          selection_split: "val",
          report_split: "val",
        },
      },
    } as unknown as Fixture["job"];
    assert.ok(!render({ ...fixture, job }).includes("not-held-out"), "Overview drops the notice");
  });
});
