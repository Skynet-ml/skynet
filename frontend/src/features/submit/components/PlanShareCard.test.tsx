/*
 * node --test cannot load .tsx, so this runs through jiti (PlanShareCard.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import type { PlanRemainder, PlanShare } from "../lib/plan-share";

(globalThis as { React?: typeof React }).React = React;
const { PlanShareCard } = await import("./PlanShareCard");

function render(
  planShares: PlanShare[],
  planRemainders: PlanRemainder[] = [],
  planShareUncapped = false,
): string {
  setClientLocale("en");
  return renderToStaticMarkup(
    <TooltipProvider>
      <PlanShareCard
        w={{
          planShares,
          setPlanShares: () => {},
          planRemainders,
          planShareUncapped,
          setPlanShareUncapped: () => {},
        }}
      />
    </TooltipProvider>,
  );
}

const codex: PlanShare = { cli: "codex", limit: "weekly", percent: 5 };
const opus: PlanShare = { cli: "claude", limit: "model:Opus", percent: 30 };

void describe("PlanShareCard", () => {
  void it("shows one 1-100 slider per plan limit, with its remainder and the estimate note", () => {
    const html = render([codex, opus], [{ cli: "codex", limit: "weekly", remaining_percent: 60 }]);
    // The UI catalog does not load under jiti, so its strings render as their keys.
    assert.equal(html.match(/type="range"/g)?.length, 2);
    assert.match(html, /min="1" max="100" step="1"/);
    assert.match(html, /value="5"/);
    assert.match(html, /submit\.budget\.plan_share\.model</);
    // Only the limit with a reading names a remainder.
    assert.equal(html.match(/submit\.budget\.plan_share\.remaining</g)?.length, 1);
    assert.match(html, /submit\.budget\.plan_share\.estimate_note</);
    assert.doesNotMatch(html, /aria-invalid/);
  });

  void it("marks a share above its remainder as invalid", () => {
    const html = render([opus], [{ cli: "claude", limit: "model:Opus", remaining_percent: 20 }]);
    assert.match(html, /aria-invalid="true"/);
    assert.match(html, /submit\.budget\.plan_share\.error\.above_remainder</);
  });

  void it("shows no sliders with No limit on", () => {
    const html = render([codex], [], true);
    assert.doesNotMatch(html, /type="range"/);
    assert.match(html, /submit\.budget\.plan_share\.mode\.uncapped/);
  });
});
