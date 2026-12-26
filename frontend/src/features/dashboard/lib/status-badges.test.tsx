/*
 * node --test cannot load .tsx, so this runs through jiti (status-badges.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS='{"@/":"<abs>/src/"}' npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setServerMessages } from "@/shared/lib/runtime-messages";
import type { OptimizationSummaryResponse } from "@/shared/types/api";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { formatScore } = await import("./status-badges");

function scoreText(
  optimizationType: OptimizationSummaryResponse["optimization_type"],
  baseline: number | null,
  optimized: number | null,
): string {
  const job = {
    optimization_type: optimizationType,
    baseline_test_metric: baseline,
    optimized_test_metric: optimized,
    metric_improvement:
      baseline != null && optimized != null ? Number((optimized - baseline).toFixed(6)) : null,
  } as OptimizationSummaryResponse;
  const node = formatScore(job);
  if (typeof node === "string") return node;
  // The spans sit apart through a CSS gap, so a tag boundary reads as a space.
  return renderToStaticMarkup(<>{node}</>)
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

void describe("formatScore", () => {
  void it("shows a black-box 0–1 score and its gain as raw values", () => {
    assert.equal(scoreText("blackbox", 0, 1), "1 (+1)");
    assert.equal(scoreText("blackbox", 0.5, 0.84), "0.84 (+0.34)");
    assert.equal(scoreText("blackbox", 0.9, 0.75), "0.75 (-0.15)");
  });

  void it("shows +0.00 only for no gain; a small gain gets the decimals it needs", () => {
    assert.equal(scoreText("blackbox", 0.33, 0.33), "0.33 (+0.00)");
    assert.equal(scoreText("blackbox", 0.33, 0.33004), "0.33004 (+0.00004)");
    assert.equal(scoreText("blackbox", 0.33, 0.330001), "0.330001 (+0.000001)");
    assert.equal(scoreText("blackbox", 0.33, 0.329996), "0.329996 (-0.000004)");
  });

  void it("shows a black-box score without a baseline as a raw value", () => {
    assert.equal(scoreText("blackbox", null, 0.84), "0.84");
    assert.equal(scoreText("blackbox", 0.84, null), "0.84");
  });

  void it("puts the baseline and the optimized score in the hover title", () => {
    const job = {
      optimization_type: "blackbox",
      baseline_test_metric: 0,
      optimized_test_metric: 1,
      metric_improvement: 1,
    } as OptimizationSummaryResponse;
    assert.match(renderToStaticMarkup(<>{formatScore(job)}</>), /title="0 → 1"/);
  });

  void it("SKY-750: shows a lower minimize score as a green gain, as the run page does", () => {
    const job = {
      optimization_type: "blackbox",
      baseline_test_metric: 0.9,
      optimized_test_metric: 0.75,
      metric_improvement: 0.15,
    } as OptimizationSummaryResponse;
    setServerMessages(buildActiveCatalog("en"), "en");
    const html = renderToStaticMarkup(<>{formatScore(job)}</>);
    assert.match(html, /--success/);
    assert.match(html, /\(\+0\.15\)/);
    assert.match(html, /title="0\.90 → 0\.75 · Lower is better"/);
  });

  void it("SKY-750: shows no lower-is-better note for a maximize run", () => {
    const job = {
      optimization_type: "blackbox",
      baseline_test_metric: 0.5,
      optimized_test_metric: 0.84,
      metric_improvement: 0.34,
    } as OptimizationSummaryResponse;
    setServerMessages(buildActiveCatalog("en"), "en");
    assert.doesNotMatch(renderToStaticMarkup(<>{formatScore(job)}</>), /Lower is better/);
  });

  void it("shows a dash when the run has no score", () => {
    assert.equal(scoreText("blackbox", null, null), "-");
  });
});
