/*
 * node --test cannot load .tsx, so this runs through jiti (ShinkaSettingsPanel.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import { DEFAULT_SHINKA_SETTINGS } from "../../lib/shinka-settings";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { ShinkaSettingsPanel } = await import("./ShinkaSettingsPanel");

const SHARED_GRID = "grid grid-cols-[repeat(auto-fill,minmax(9.5rem,1fr))]";

function render(subscriptionCli?: "codex"): string {
  setClientLocale("en");
  return renderToStaticMarkup(
    <TooltipProvider>
      <ShinkaSettingsPanel
        settings={{ ...DEFAULT_SHINKA_SETTINGS, novelty: true, meta_notes: true }}
        onChange={() => {}}
        open
        onOpenChange={() => {}}
        subscriptionCli={subscriptionCli}
      />
    </TooltipProvider>,
  );
}

/** The class lists of the elements that hold a stepper. */
function stepperRows(html: string): string[] {
  return [
    ...html.matchAll(/<div class="([^"]*)">(?=<div class="flex flex-col gap-2"><label)/g),
  ].map((match) => match[1] ?? "");
}

void describe("ShinkaSettingsPanel", () => {
  void it("puts every stepper on the shared grid (SKY-1205)", () => {
    const rows = stepperRows(render());
    assert.equal(rows.length, 7);
    for (const row of rows) assert.ok(row.startsWith(SHARED_GRID), row);
  });

  void it("draws no grey box around the toggled fields (SKY-1205)", () => {
    const html = render();
    assert.match(html, /bb-shinka-code_embed_sim_threshold/);
    assert.match(html, /bb-shinka-meta_rec_interval/);
    // The parent-selection control keeps its own muted track; only the stepper rows matter here.
    for (const row of stepperRows(html)) assert.doesNotMatch(row, /\bbg-muted/, row);
  });

  void it("caps the parallel proposals at the subscription's session limit (SKY-1248)", () => {
    // The default of 2 is under the stepper's own max, but over Codex's one session.
    const increase = (html: string) =>
      /id="bb-shinka-max_parallel_proposals"[^>]*\/><button([^>]*)>/.exec(html)?.[1] ?? "";
    assert.doesNotMatch(increase(render()), /disabled=""/);
    assert.match(increase(render("codex")), /disabled=""/);
  });

  void it("shows the capped parallel proposals that the run sends (SKY-1248)", () => {
    const shown = (html: string) =>
      /<input[^>]*id="bb-shinka-max_parallel_proposals"[^>]*>/.exec(html)?.[0] ?? "";
    assert.match(shown(render()), /value="2"/);
    assert.match(shown(render("codex")), /value="1"/);
  });
});
