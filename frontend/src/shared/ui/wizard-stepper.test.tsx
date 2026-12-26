/*
 * node --test cannot load .tsx, so this runs through jiti (wizard-stepper.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { Database, Lightbulb } from "@/shared/ui/icons";

// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { WizardStepper, stepNameBox } = await import("./wizard-stepper");

/** Render the stepper on its second step, with the first step done. */
function render(steps: ReadonlyArray<{ id: string; label: string; icon?: typeof Lightbulb }>) {
  return renderToStaticMarkup(
    <WizardStepper
      steps={steps}
      step={1}
      maxReachableStep={1}
      validateStep={() => true}
      onSelect={() => {}}
    />,
  );
}

/** Return the inner HTML of each step button. */
function buttons(html: string): string[] {
  return [...html.matchAll(/<button[^>]*>(.*?)<\/button>/gs)].map((m) => m[1] ?? "");
}

void describe("WizardStepper", () => {
  void it("shows each step's icon in place of its number, filled once the step is done", () => {
    const [done = "", active = ""] = buttons(
      render([
        { id: "task", label: "Task", icon: Lightbulb },
        { id: "inputs", label: "Inputs", icon: Database },
      ]),
    );
    for (const inner of [done, active]) {
      assert.match(inner, /<svg/);
      assert.doesNotMatch(inner, />\s*[12]\s*</);
    }
    // The done step draws the filled weight, as the setup draft dialog does.
    assert.equal(
      done.match(/<svg.*<\/svg>/s)?.[0],
      renderToStaticMarkup(<Lightbulb className="size-5" weight="fill" aria-hidden />),
    );
    assert.equal(
      active.match(/<svg.*<\/svg>/s)?.[0],
      renderToStaticMarkup(<Database className="size-5" weight="bold" aria-hidden />),
    );
  });

  void it("centers the phone's step name on its circle, inside the stepper", () => {
    for (const count of [2, 3, 4, 7]) {
      for (let step = 0; step < count; step++) {
        const { width, marginInlineStart } = stepNameBox(step, count);
        const size = parseFloat(String(width));
        const start = marginInlineStart === "auto" ? 100 - size : 0;
        assert.ok(size > 0 && size <= 100, `${step} of ${count}: ${size}`);
        assert.ok(Math.abs(start + size / 2 - (100 * (step + 0.5)) / count) < 1e-9);
      }
    }
  });

  void it("says the step name once in one live line", () => {
    const html = render([
      { id: "task", label: "Task" },
      { id: "inputs", label: "Inputs" },
    ]);
    assert.equal(html.match(/aria-live/g)?.length, 1);
    assert.match(html, /<p[^>]*aria-live="polite"[^>]*>Inputs<\/p>/);
  });

  void it("shows numbers and a check mark for steps without an icon", () => {
    const [done = "", active = ""] = buttons(
      render([
        { id: "a", label: "A" },
        { id: "b", label: "B" },
      ]),
    );
    assert.match(done, /<svg/);
    assert.match(active, /^2</);
  });
});
