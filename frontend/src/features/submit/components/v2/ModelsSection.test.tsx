/*
 * node --test cannot load .tsx, so this runs through jiti (ModelsSection.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import Module, { createRequire, registerHooks } from "node:module";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import type { SandboxProviders } from "@/shared/lib/sandbox-provider";
import type { OptimizerChoice } from "@/shared/types/unified-run";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import { initialWizardV2State } from "../../lib/wizard-v2";

registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
// The section reads the wizard through its context hook. jiti shares Node's module cache, so a cache entry
// for the hook's file hands the section a plain state without the whole wizard provider.
const wizardHook = fileURLToPath(new URL("../../hooks/use-unified-wizard.tsx", import.meta.url));
const fakeHook = new Module(wizardHook);
fakeHook.filename = wizardHook;
fakeHook.loaded = true;
fakeHook.exports = {
  useWizardV2Shell: () => (globalThis as { __modelsWizard?: unknown }).__modelsWizard,
};
createRequire(import.meta.url).cache[wizardHook] = fakeHook;
// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { ModelsSection, SandboxProviderField, harnessPick } = await import("./ModelsSection");

function render(sandboxProviders: SandboxProviders): string {
  setClientLocale("en");
  return renderToStaticMarkup(
    <TooltipProvider>
      <SandboxProviderField
        sandboxProvider={null}
        sandboxProviders={sandboxProviders}
        onChange={() => {}}
        t={(key) => key}
      />
    </TooltipProvider>,
  );
}

void describe("SandboxProviderField", () => {
  void it("shows the failure note as text under a failed picker, with a placeholder", () => {
    const html = render({ status: "failed", catalog: null });
    assert.match(html, /<p[^>]*>submit\.v2\.optimizer\.sandbox\.load_failed<\/p>/);
    assert.match(html, /submit\.v2\.optimizer\.sandbox\.server_default/);
    assert.match(html, /disabled/);
  });

  void it("shows no failure note when the list loads", () => {
    const html = render({
      status: "ready",
      catalog: { providers: [{ id: "vercel", label: "Vercel Sandbox" }], default_provider: "vercel" },
    });
    assert.doesNotMatch(html, /submit\.v2\.optimizer\.sandbox\.load_failed/);
  });
});

void describe("harnessPick", () => {
  const command = ["python", "propose.py"];

  void it("shows Pi and lists no default item when nothing names a proposer", () => {
    assert.deepEqual(harnessPick({}, null, "gepa"), { value: "pi", defaultItem: false });
    assert.deepEqual(harnessPick({}, [], "auto"), { value: "pi", defaultItem: false });
  });

  void it("keeps a picked harness", () => {
    assert.deepEqual(harnessPick({ harness: "codex" }, null, "gepa"), {
      value: "codex",
      defaultItem: false,
    });
  });

  void it("picks the default item while the engine runs the file's command", () => {
    assert.deepEqual(harnessPick({}, command, "gepa"), { value: "default", defaultItem: true });
  });

  void it("keeps the default item, with no pick, for a host CLI or a command Auto ignores", () => {
    assert.deepEqual(harnessPick({ host_cli: "claude" }, null, "gepa"), {
      value: "",
      defaultItem: true,
    });
    assert.deepEqual(harnessPick({}, command, "auto"), { value: "", defaultItem: true });
  });
});

function renderSection(choice: OptimizerChoice, titled = false): string {
  setClientLocale("en");
  (globalThis as { __modelsWizard?: unknown }).__modelsWizard = {
    state: initialWizardV2State(),
    patchOptimizer: () => {},
    guided: false,
    runSource: "local",
    sandboxProviders: { status: "ready", catalog: null },
    proposerCommand: null,
  };
  return renderToStaticMarkup(
    <TooltipProvider>
      <ModelsSection choice={choice} titled={titled} />
    </TooltipProvider>,
  );
}

void describe("ModelsSection", () => {
  void it("shows the coding agent settings open with no toggle (SKY-1205)", () => {
    const html = renderSection("gepa");
    // The UI catalog does not load under jiti, so its strings render as their keys.
    assert.match(
      html,
      /<h4 id="v2-proposer-title"[^>]*>submit\.v2\.optimizer\.proposer\.title<\/h4>/,
    );
    assert.match(html, /id="v2-proposer-harness"/);
    // The harness picker is a combobox with its own aria-expanded; no other control folds the section.
    assert.doesNotMatch(html, /<button(?![^>]*role="combobox")[^>]*aria-expanded/);
    assert.doesNotMatch(html, /\binert\b/);
  });

  void it("nests the coding agent heading under the section's own title", () => {
    const html = renderSection("gepa", true);
    assert.match(
      html,
      /<h5 id="v2-proposer-title"[^>]*>submit\.v2\.optimizer\.proposer\.title<\/h5>/,
    );
  });

  void it("does not call the task model optional (SKY-1205)", () => {
    const html = renderSection("gepa");
    const taskRow = html.slice(
      html.indexOf('id="v2-task-model"'),
      html.indexOf('id="v2-reflection-model"'),
    );
    assert.match(taskRow, /submit\.v2\.optimizer\.models\.task\.label/);
    assert.doesNotMatch(taskRow, /optional/i);
  });
});
