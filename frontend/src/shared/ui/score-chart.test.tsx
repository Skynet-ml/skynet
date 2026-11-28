/*
 * node --test cannot load .tsx, so this runs through jiti (score-chart.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { ScoreChartTooltip } = await import("./score-chart");

/** Render the tooltip for one point and return the text of its value cells. */
function values(scores: number[]): string[] {
  const html = renderToStaticMarkup(
    <ScoreChartTooltip
      active
      label="3"
      artifact={{ kind: "version" }}
      payload={scores.map((value) => ({ value, name: "Score", color: "#000" }))}
    />,
  );
  return [...html.matchAll(/<span[^>]*dir="ltr"[^>]*>(.*?)<\/span>/gs)].map((m) => m[1] ?? "");
}

void describe("ScoreChartTooltip", () => {
  void it("shows blackbox scores with up to four decimals, not one", () => {
    assert.deepEqual(values([0.8523, 0.5, 12, 0.123456]), ["0.8523", "0.5", "12", "0.1235"]);
  });

  void it("shows a dash for a score that is not finite", () => {
    assert.deepEqual(values([Number.NaN]), ["—"]);
  });
});
