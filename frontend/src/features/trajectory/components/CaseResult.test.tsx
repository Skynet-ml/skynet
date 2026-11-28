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
});
