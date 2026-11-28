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
const { CaseResult } = await import("./CaseResult");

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
});
