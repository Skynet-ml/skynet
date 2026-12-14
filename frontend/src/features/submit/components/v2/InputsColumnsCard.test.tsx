/*
 * node --test cannot load .tsx, so this runs through jiti (InputsColumnsCard.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { LocaleProvider } from "@/shared/providers";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import type { InputsDataState } from "../../hooks/use-inputs-data";
import { initialWizardV2State, type InputsSlice } from "../../lib/wizard-v2";

// Node cannot load the split editor's skeleton stylesheet.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css") ? { format: "module", source: "", shortCircuit: true } : next(url, context),
});
(globalThis as { React?: typeof React }).React = React;
const { SettingsModalProvider } = await import("@/features/settings");
const { InputsColumnsCard } = await import("./InputsColumnsCard");

function render(
  mode: InputsSlice["mode"],
  caseCount: number,
  extra: Partial<InputsSlice> = {},
): string {
  setClientLocale("en");
  const inputs: InputsSlice = {
    ...initialWizardV2State("expert").inputs,
    mode,
    cases: Array.from({ length: caseCount }, (_, i) => ({ input: { q: `q${i}` }, expected: `a${i}` })),
    ...extra,
  };
  const data = {
    rows: [],
    roles: {},
    setColumnRole: () => {},
    heldOut: { train: caseCount, val: 0, test: 0, heldOut: false },
  } as unknown as InputsDataState;
  return renderToStaticMarkup(
    <LocaleProvider initialLocale="en">
      <TooltipProvider>
        <SettingsModalProvider>
          <InputsColumnsCard inputs={inputs} data={data} patchInputs={() => {}} issue={null} guided={false} />
        </SettingsModalProvider>
      </TooltipProvider>
    </LocaleProvider>,
  );
}

void describe("InputsColumnsCard", () => {
  void it("warns in setup that 4 pairs cases hold nothing out (SKY-1038)", () => {
    const html = render("pairs", 4);
    assert.match(html, /data-notice="not-held-out"/);
    // The UI catalog does not load under jiti, so its strings render as their keys.
    assert.match(html, /optimization\.reward\.not_held_out</);
  });

  void it("does not warn at the held-out minimum, for single input, or with no cases", () => {
    for (const [mode, count] of [["pairs", 5], ["single", 1], ["pairs", 0]] as const) {
      const html = render(mode, count);
      assert.doesNotMatch(html, /not-held-out/, `${mode} with ${count} cases`);
      assert.doesNotMatch(html, /not_held_out/, `${mode} with ${count} cases`);
    }
  });

  // A library pick is a reference: no cases, only its id, columns and row count (SKY-1197).
  const reference = (rowCount: number, sampleRows: InputsSlice["sampleRows"] = []) => ({
    sourceDatasetId: "ds-1",
    datasetLabel: null,
    columns: ["q", "answer"],
    rowCount,
    sampleRows,
  });

  void it("counts a reference's rows for the split and the held-out check (SKY-1197)", () => {
    const html = render("pairs", 0, reference(40));
    assert.doesNotMatch(html, /not-held-out/);
    // The split editor shows only with rows to split.
    assert.match(html, /data-tutorial="wizard-step-6"/);
    assert.doesNotMatch(render("pairs", 0), /data-tutorial="wizard-step-6"/);
    assert.match(render("pairs", 0, reference(3)), /data-notice="not-held-out"/);
  });

  void it("shows a reference's columns, and its first rows once they load (SKY-1197)", () => {
    const columnsOnly = render("pairs", 0, reference(40));
    assert.match(columnsOnly, />q</);
    assert.match(columnsOnly, />answer</);
    assert.doesNotMatch(columnsOnly, /data-preview="reference"/);
    const withRows = render("pairs", 0, reference(40, [{ q: "first question", answer: "yes" }]));
    assert.match(withRows, /data-preview="reference"/);
    assert.match(withRows, /first question/);
  });
});
