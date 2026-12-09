/*
 * node --test cannot load .tsx, so this runs through jiti (MetricFilesHint.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { MetricFilesHint } = await import("./MetricFilesHint");

// The test loads no catalog, so `msg` returns each key; the checks read the keys.
function render(onOpenFiles?: () => void): string {
  return renderToStaticMarkup(<MetricFilesHint onOpenFiles={onOpenFiles} />);
}

void describe("MetricFilesHint", () => {
  void it("offers the Files tab only where a pane can open it", () => {
    const inPane = render(() => undefined);
    assert.match(inPane, /<p>submit\.v2\.metric\.code_in_changes<\/p>/);
    assert.match(inPane, /<button[^>]*>submit\.v2\.metric\.open_changes<\/button>/);

    // The /submit page has no pane, so a button there would do nothing.
    const page = render();
    assert.doesNotMatch(page, /<button/);
    assert.doesNotMatch(page, /code_in_changes/);
    assert.match(page, /<p>submit\.v2\.metric\.code_by_agent<\/p>/);
  });

  void it("gives the button only to the wizard in a chat's pane", () => {
    const wizard = readFileSync(new URL("./UnifiedWizard.tsx", import.meta.url), "utf8");
    assert.match(
      wizard,
      /metric: \(page, back, pane\) => <MetricStep page=\{page\} onBack=\{back\} pane=\{pane\} \/>/,
    );
    assert.match(wizard, /STEP_VIEWS\[step\]\([^\n]*, back, pane\)/);
    const step = readFileSync(new URL("./MetricStep.tsx", import.meta.url), "utf8");
    assert.match(step, /pane \? \(\) => openPaneTab\(\{ kind: "changes"[^}]*\}\) : undefined/);
  });
});
