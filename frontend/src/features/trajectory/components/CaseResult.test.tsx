/*
 * node --test cannot load .tsx, so this runs through jiti (CaseResult.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS='{"@/":"<abs>/src/"}' npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { CaseResult, stripImageLines } = await import("./CaseResult");
const { VersionFeedback } = await import("@/features/optimizations/components/BlackboxFinalScores");

void describe("CaseResult", () => {
  void it("keeps a link in the scorer text as text", () => {
    const html = renderToStaticMarkup(
      <TooltipProvider>
        <CaseResult score={0.5} feedback="See [x](https://evil.example) for details." />
      </TooltipProvider>,
    );
    assert.doesNotMatch(html, /<a[\s>]/);
    assert.doesNotMatch(html, /evil\.example/);
  });

  void it("says how many named scores the event left out", () => {
    const html = renderToStaticMarkup(
      <TooltipProvider>
        <CaseResult score={0.5} scores={{ a: { score: 1, feedback: "", direction: null } }} scoresDropped={36} />
      </TooltipProvider>,
    );
    assert.match(html, /trajectory\.blackbox\.cases\.scores_dropped/);
    const none = renderToStaticMarkup(
      <TooltipProvider>
        <CaseResult score={0.5} />
      </TooltipProvider>,
    );
    assert.doesNotMatch(none, /scores_dropped/);
  });

  void it("drops an older run's data-URL render lines from the scorer text", () => {
    const feedback = 'SCORE: 45/100\nrender_1: "data:image/png;base64,iVBORw0KGgo="\nrender_2: "data:image/png;base64,iVBO';
    assert.deepEqual(stripImageLines(feedback), { text: "SCORE: 45/100", dropped: 2 });
    const html = renderToStaticMarkup(
      <TooltipProvider>
        <CaseResult score={0.45} feedback={feedback} />
      </TooltipProvider>,
    );
    assert.match(html, /SCORE: 45\/100/);
    assert.doesNotMatch(html, /data:image|base64/);
  });

  void it("shows a failed run's reason that comes as feedback with no error", () => {
    const html = renderToStaticMarkup(
      <TooltipProvider>
        <CaseResult score={null} status="run_failed" feedback="Run failed: timeout" />
      </TooltipProvider>,
    );
    assert.match(html, /trajectory\.case\.run_failed/);
    assert.match(html, /Run failed: timeout/);
  });

  void it("shows an error next to a real score", () => {
    const html = renderToStaticMarkup(
      <TooltipProvider>
        <CaseResult score={0.3} status={null} error="boom" />
      </TooltipProvider>,
    );
    assert.match(html, /boom/);
    assert.doesNotMatch(html, /trajectory\.blackbox\.cases\.no_feedback/);
  });

  void it("shows the saved direction of a version's minimize named score", () => {
    const html = (scores: Record<string, unknown>) =>
      renderToStaticMarkup(
        <TooltipProvider>
          <VersionFeedback sideInfo={{ scores }} />
        </TooltipProvider>,
      );
    assert.match(html({ x: { score: 1, direction: "minimize" } }), /lower_is_better/);
    assert.doesNotMatch(html({ x: { score: 1 } }), /lower_is_better/);
  });
});
