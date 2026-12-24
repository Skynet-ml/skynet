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
// The same cache swap stands in for the model chip and the model dialog: a chip is a plain
// button, and the dialog records the props a chip click opens it with.
const modalProps: Array<Record<string, unknown>> = [];
function fakeModule(relative: string, exports: Record<string, unknown>) {
  const file = fileURLToPath(new URL(relative, import.meta.url));
  const fake = new Module(file);
  fake.filename = file;
  fake.loaded = true;
  fake.exports = exports;
  createRequire(import.meta.url).cache[file] = fake;
}
fakeModule("../../../../shared/ui/model-chip.tsx", {
  ModelChip: ({ roleLabel, onClick }: { roleLabel: string; onClick?: () => void }) => (
    <button type="button" data-chip={roleLabel} onClick={onClick} />
  ),
  AddModelButton: () => null,
});
fakeModule("../ModelConfigModal.tsx", {
  ModelConfigModal: (props: Record<string, unknown>) => {
    modalProps.push(props);
    return null;
  },
});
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

  void it("keeps the default item, with no pick, for a command Auto ignores", () => {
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

void describe("ModelsSection model dialogs", () => {
  void it("offers None on the task row only, and a None save clears the task model", async () => {
    const { JSDOM } = await import("jsdom");
    const { createRoot } = await import("react-dom/client");
    const dom = new JSDOM("<!doctype html><html><body></body></html>", {
      url: "https://example.test/",
    });
    const saved = { window: globalThis.window, document: globalThis.document };
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    const patches: unknown[] = [];
    const state = initialWizardV2State();
    (globalThis as { __modelsWizard?: unknown }).__modelsWizard = {
      state: {
        ...state,
        optimizer: {
          ...state.optimizer,
          taskModel: { name: "openrouter/openai/gpt-5.5", token_source: "managed" },
        },
      },
      patchOptimizer: (patch: unknown) => patches.push(patch),
      guided: false,
      runSource: "local",
      sandboxProviders: { status: "ready", catalog: null },
      proposerCommand: null,
    };
    try {
      setClientLocale("en");
      const container = dom.window.document.createElement("div");
      dom.window.document.body.append(container);
      const root = createRoot(container);
      await React.act(async () => {
        root.render(
          <TooltipProvider>
            <ModelsSection choice="gepa" />
          </TooltipProvider>,
        );
      });
      const chips = [...container.querySelectorAll<HTMLButtonElement>("button[data-chip]")];
      const open = async (label: RegExp) => {
        const chip = chips.find((c) => label.test(c.dataset.chip ?? ""));
        assert.ok(chip, `no chip for ${label}`);
        await React.act(async () => chip.click());
        return modalProps.at(-1)!;
      };

      const task = await open(/task\.label/);
      assert.equal(task.noneLabel, "submit.v2.optimizer.models.task.none");
      await React.act(async () => (task.onSave as (c: unknown) => void)({ name: "" }));
      assert.deepEqual(patches.at(-1), { taskModel: null });

      const reflection = await open(/reflection\.label/);
      assert.equal(reflection.noneLabel, undefined);
      await React.act(async () => root.unmount());
    } finally {
      Object.assign(globalThis, saved);
      dom.window.close();
    }
  });
});

void describe("ModelsSection subscriptions (SKY-1217)", () => {
  void it("offers no subscription to the task or optimization models (SKY-1247)", async () => {
    const { JSDOM } = await import("jsdom");
    const { createRoot } = await import("react-dom/client");
    const dom = new JSDOM("<!doctype html><html><body></body></html>", {
      url: "https://example.test/",
    });
    (dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
      apiUrl: "https://api.example.test",
      localMode: true,
    };
    const saved = {
      window: globalThis.window,
      document: globalThis.document,
      fetch: globalThis.fetch,
    };
    const reads: string[] = [];
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
      fetch: async (url: string) => {
        reads.push(url);
        return new Response(JSON.stringify({ status: "signed_in" }), { status: 200 });
      },
    });
    const state = initialWizardV2State();
    const wizard = (runSource: string) => ({
      state,
      patchOptimizer: () => {},
      guided: false,
      runSource,
      sandboxProviders: { status: "ready", catalog: null },
      proposerCommand: null,
    });
    const container = dom.window.document.createElement("div");
    dom.window.document.body.append(container);
    const root = createRoot(container);
    const renderAs = async (runSource: string) => {
      (globalThis as { __modelsWizard?: unknown }).__modelsWizard = wizard(runSource);
      await React.act(async () => {
        root.render(
          <TooltipProvider>
            <ModelsSection key={runSource} choice="gepa" />
          </TooltipProvider>,
        );
      });
    };
    const open = async (label: RegExp) => {
      const chip = [...container.querySelectorAll<HTMLButtonElement>("button[data-chip]")].find(
        (c) => label.test(c.dataset.chip ?? ""),
      );
      assert.ok(chip, `no chip for ${label}`);
      await React.act(async () => chip.click());
      return modalProps.at(-1)!;
    };
    try {
      setClientLocale("en");
      await renderAs("local");
      assert.deepEqual(reads, [
        "https://api.example.test/local/cli-usage/antigravity/login-folder",
        "https://api.example.test/local/cli-usage/claude/login-folder",
        "https://api.example.test/local/cli-usage/codex/login-folder",
      ]);

      // Only the proposer runs on a subscription: a candidate box gets no CLI login.
      const task = await open(/task\.label/);
      assert.equal("subscriptionModels" in task, false);
      const reflection = await open(/reflection\.label/);
      assert.equal("subscriptionModels" in reflection, false);
      await React.act(async () => root.unmount());
    } finally {
      Object.assign(globalThis, saved);
      dom.window.close();
    }
  });

  void it("tells the open account lists about a sign-in that it is the first to read", async () => {
    const { JSDOM } = await import("jsdom");
    const { createRoot } = await import("react-dom/client");
    const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
    (dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
      apiUrl: "https://api.example.test",
      localMode: true,
    };
    const saved = {
      window: globalThis.window,
      document: globalThis.document,
      fetch: globalThis.fetch,
      Event: globalThis.Event,
      CustomEvent: globalThis.CustomEvent,
    };
    const folders: Record<string, string> = { claude: "signed_out", codex: "signed_in", antigravity: "signed_out" };
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      Event: dom.window.Event,
      CustomEvent: dom.window.CustomEvent,
      IS_REACT_ACT_ENVIRONMENT: true,
      fetch: async (url: string) => {
        const status = folders[/cli-usage\/([a-z]+)\/login-folder$/.exec(url)?.[1] ?? ""];
        return status === "http_500"
          ? new Response("{}", { status: 500 })
          : new Response(JSON.stringify({ status }), { status: 200 });
      },
    });
    let events = 0;
    dom.window.addEventListener("skynet:cli-accounts-changed", () => (events += 1));
    (globalThis as { __modelsWizard?: unknown }).__modelsWizard = {
      state: initialWizardV2State(),
      patchOptimizer: () => {},
      guided: false,
      runSource: "local",
      sandboxProviders: { status: "ready", catalog: null },
      proposerCommand: null,
    };
    const openStep = async () => {
      const root = createRoot(dom.window.document.createElement("div"));
      await React.act(async () => {
        root.render(
          <TooltipProvider>
            <ModelsSection choice="gepa" />
          </TooltipProvider>,
        );
      });
      await React.act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
      await React.act(async () => root.unmount());
    };
    try {
      setClientLocale("en");
      await openStep();
      assert.equal(events, 0, "the first read only learns the states");
      folders.claude = "signed_in";
      await openStep();
      assert.equal(events, 1, "Claude Code is signed in now");
      for (const failure of ["error", "http_500"]) {
        folders.claude = failure;
        await openStep();
      }
      assert.equal(events, 1, "a failed read is not a sign-out");
      folders.claude = "signed_in";
      await openStep();
      assert.equal(events, 1, "nor is the next good read a new sign-in");
    } finally {
      Object.assign(globalThis, saved);
      dom.window.close();
    }
  });
});
