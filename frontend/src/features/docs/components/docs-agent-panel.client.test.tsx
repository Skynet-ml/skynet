/*
 * Mounts the docs agent panel in jsdom. docs-agent-panel.render.test.ts runs this
 * file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { EditorView } from "prosemirror-view";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { serializeMarkdown } from "@/shared/ui/agent/rich-markdown/markdown";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  DOMRect: dom.window.DOMRect,
  // The media tiles and the viewer need these.
  MutationObserver: dom.window.MutationObserver,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
// The panel's icon and card libraries read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  // A Node BroadcastChannel with a listener keeps the process alive after the tests.
  BroadcastChannel: undefined,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// ProseMirror measures the caret; jsdom has no layout, so every box is empty.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[]) {
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
}
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

globalThis.fetch = (async () =>
  new Response(new Uint8Array(3), { headers: { "content-type": "image/png" } })) as typeof fetch;

const { createRoot } = await import("react-dom/client");
// The transcript loads this lazily, and jiti can render it before its constants exist.
await import("@/shared/ui/agent/message-markdown");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DocsAgentPanel } = await import("./docs-agent-panel");

after(() => dom.window.close());

const labels = {
  askAgentHint: "Ask",
  agentTitle: "Agent",
  agentPlaceholder: "Ask",
  agentRateLimited: "Limit",
  agentError: "Error",
  agentTooLong: "Too long",
  agentClear: "New chat",
  agentClose: "Close",
  agentSend: "Send",
};
const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 30)));

void test("New chat after a rewind keeps the message, which is only in the composer now", async () => {
  dom.window.sessionStorage.setItem(
    "docs-agent-history",
    JSON.stringify([
      { role: "user", content: "first question" },
      { role: "assistant", content: "first answer" },
      { role: "user", content: "old question" },
      { role: "assistant", content: "old answer" },
    ]),
  );
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const button = (label: string) =>
    [...document.querySelectorAll<HTMLElement>(`button[aria-label="${label}"]`)].at(-1) ?? null;
  const text = () =>
    serializeMarkdown(
      (document.querySelector(".ProseMirror") as unknown as { pmView: EditorView }).pmView.state
        .doc,
    );
  const click = async (label: string) => {
    const target = button(label);
    assert.ok(target, label);
    await React.act(async () => target.click());
    await flush();
  };
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <UserPrefsProvider>
            <TooltipProvider>
              <DocsAgentPanel
                locale="en"
                dir="ltr"
                labels={labels}
                request={null}
                open
                onOpen={() => {}}
                onClose={() => {}}
              />
            </TooltipProvider>
          </UserPrefsProvider>
        </LocaleProvider>,
      ),
    );
    await flush();
    await click("Edit from here");
    const keep = [...document.querySelectorAll("button")].find(
      (b) => b.textContent === "Revert and keep changes",
    );
    assert.ok(keep);
    await React.act(async () => keep.click());
    await flush();
    assert.equal(text(), "old question");
    assert.match(document.body.textContent ?? "", /first answer/);
    assert.doesNotMatch(document.body.textContent ?? "", /old answer/);
    await click("New chat");
    assert.equal(button("Edit from here"), null);
    assert.equal(text(), "old question");
  } finally {
    await React.act(async () => root.unmount());
  }
});
