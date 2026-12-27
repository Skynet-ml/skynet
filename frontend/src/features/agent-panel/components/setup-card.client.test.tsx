/*
 * Mounts the chat's setup card in jsdom (SKY-1164).
 * setup-card.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { SetupSummary } from "../hooks/use-wizard-state";
import type { AgentToolCall } from "@/shared/ui/agent/types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { SetupCard } = await import("./ToolResultCards");
const { PANE_TAB_OPEN_EVENT } = await import("@/features/artifacts");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { WizardStateProvider, useWizardStateOptional } = await import("../hooks/use-wizard-state");

after(() => dom.window.close());

// Every tab request the card sends to the pane.
const opened: unknown[] = [];
dom.window.addEventListener(PANE_TAB_OPEN_EVENT, (e) => opened.push((e as CustomEvent).detail));

function call(result: unknown, status: AgentToolCall["status"] = "done"): AgentToolCall {
  return {
    id: "c1",
    tool: "start_optimization",
    reason: "",
    status,
    startedAt: 0,
    endedAt: 1,
    payload: { arguments: {}, result },
  };
}

const QUEUED = { status: "queued", tab: { kind: "setup", ref: null, preview: true } };

/** Publish a setup summary, as the chat's Setup wizard does. */
function PublishSummary({ summary }: { summary: SetupSummary | null }) {
  const publish = useWizardStateOptional()?.setSetupSummary;
  React.useEffect(() => publish?.(summary), [publish, summary]);
  return null;
}

/** Mount the card under the shared wizard state, with a setup summary or none. */
async function mount(toolCall: AgentToolCall, summary: SetupSummary | null) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const render = (next: SetupSummary | null) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <WizardStateProvider>
            <PublishSummary summary={next} />
            <SetupCard call={toolCall} />
          </WizardStateProvider>
        </LocaleProvider>,
      ),
    );
  await render(summary);
  return { container, root, render };
}

void test("the card shows the setup's title and live step progress, and a click opens the Setup tab", async () => {
  opened.length = 0;
  const summary = { title: "Support bot", done: 2, total: 4, budgetCents: null, budgetUncapped: false };
  const { container, root, render } = await mount(call(QUEUED), summary);
  const button = container.querySelector("button");
  assert.ok(button, container.innerHTML);
  assert.match(button.textContent ?? "", /Support bot/);
  assert.match(button.textContent ?? "", /Setup · 2 of 4 steps done/);
  // A mount opens nothing: the live result opens the preview, so a saved chat stays shut.
  assert.deepEqual(opened, []);
  await render({ ...summary, done: 3 });
  assert.match(button.textContent ?? "", /Setup · 3 of 4 steps done/);
  await React.act(async () => button.click());
  assert.deepEqual(opened, [{ kind: "setup", ref: null, preview: false }]);
  root.unmount();
});

void test("with no summary yet, the card shows the fallback title and the Setup label", async () => {
  const { container, root } = await mount(call(QUEUED), null);
  const text = container.querySelector("button")?.textContent ?? "";
  assert.match(text, /Optimization setup/);
  assert.match(text, /Setup$/);
  root.unmount();
});

void test("a start that failed keeps the failure row, with no card to open", async () => {
  const { container, root } = await mount(
    call({ status: "error", code: "storage_full" }),
    { title: "Support bot", done: 1, total: 4, budgetCents: null, budgetUncapped: false },
  );
  // The failure row is the step row with the tool's title.
  assert.match(container.textContent ?? "", /Start an optimization setup/);
  assert.doesNotMatch(container.textContent ?? "", /Support bot|steps done/);
  assert.equal(container.querySelector("button[class*='rounded-xl']"), null);
  root.unmount();
});
