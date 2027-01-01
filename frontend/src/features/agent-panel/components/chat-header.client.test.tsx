/*
 * Mounts the chat header in jsdom: its title clips with a fade, and only a clipped title has a tip.
 * chat-header.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

// CSS has no behavior in this DOM test.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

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
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The session provider listens on a BroadcastChannel, which keeps Node alive after the tests.
  BroadcastChannel: undefined,
  // ClippedTitle measures only when ResizeObserver exists; jsdom has none.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
const { ChatHeader } = await import("./ChatHeader");
const { SessionProvider } = await import("next-auth/react");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

after(() => dom.window.close());

const TITLE = "Tune the ranking prompt";

/** Mount the header with one message; `rename` false gives the read-only title. */
async function mount(
  rename: boolean,
  forkedFrom?: React.ComponentProps<typeof ChatHeader>["forkedFrom"],
  actions?: React.ReactNode,
) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      // The Share menu reads the session.
      <SessionProvider
        session={{ user: { email: "fixture@example.test" }, expires: "2099-01-01" }}
        refetchOnWindowFocus={false}
      >
        <TooltipProvider>
          <ChatHeader
            title={TITLE}
            messages={[{ role: "user", content: "hi" }]}
            onRename={rename ? () => {} : null}
            conversationId="c1"
            forkedFrom={forkedFrom}
            workspace={{ open: false, toggle: () => {} }}
            actions={actions}
          />
        </TooltipProvider>
      </SessionProvider>,
    ),
  );
  return {
    container,
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

/** Make every element `width` px wide; jsdom does no layout, and every box is 0 px wide. */
function withTextWidth(width: number): () => void {
  const proto = dom.window.HTMLElement.prototype;
  const saved = Object.getOwnPropertyDescriptor(proto, "offsetWidth");
  Object.defineProperty(proto, "offsetWidth", { configurable: true, get: () => width });
  return () => {
    if (saved) Object.defineProperty(proto, "offsetWidth", saved);
    else delete (proto as unknown as { offsetWidth?: number }).offsetWidth;
  };
}

void test("a header title that fits keeps the rename tip and has no title tip", async () => {
  const { container, unmount } = await mount(true);
  const button = container.querySelector("button")!;
  assert.equal(button.getAttribute("title"), "Rename chat");
  assert.equal(container.querySelector(`[title="${TITLE}"]`), null, container.innerHTML);
  assert.ok(container.textContent!.includes(TITLE));
  await unmount();
});

void test("a clipped header title shows the full title as its tip", async () => {
  const restore = withTextWidth(500);
  try {
    for (const rename of [true, false]) {
      const { container, unmount } = await mount(rename);
      const tip = container.querySelector(`[title="${TITLE}"]`);
      assert.ok(tip, container.innerHTML);
      assert.ok(tip.className.includes("flex-1"), tip.className);
      if (rename) {
        // The tip is on the clipped title, inside the rename button that keeps its own tip.
        assert.equal(tip.closest("button")?.getAttribute("title"), "Rename chat");
      }
      await unmount();
    }
  } finally {
    restore();
  }
});

void test("the actions show before the Share button", async () => {
  const { container, unmount } = await mount(true, null, <button type="button" aria-label="Run" />);
  const names = [...container.querySelectorAll("button")].map(
    (b) => b.getAttribute("aria-label") ?? b.textContent,
  );
  assert.deepEqual(names.slice(-3), ["Run", "Share", "Show workspace"]);
  await unmount();
});

void test("a fork's header names its source, and opens it only when it is still there", async () => {
  let opened = 0;
  for (const onOpen of [() => void opened++, null]) {
    const { container, unmount } = await mount(true, { title: "Old chat", onOpen });
    const text = (el: Element) => el.textContent!.replace(/[\u2066-\u2069]/g, "");
    assert.match(text(container), /Forked from Old chat/);
    const button = [...container.querySelectorAll("button")].find((b) => text(b) === "Forked from Old chat");
    assert.equal(Boolean(button), onOpen !== null);
    await React.act(async () => button?.click());
    await unmount();
  }
  assert.equal(opened, 1);
  const { container, unmount } = await mount(true);
  assert.doesNotMatch(container.textContent!, /Forked from/);
  await unmount();
});

void test("a link that only reads shows the title without a rename", async () => {
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  const { container, unmount } = await mount(true);
  try {
    assert.ok(container.textContent!.includes(TITLE));
    assert.equal(container.querySelector('[title="Rename chat"]'), null);
  } finally {
    await unmount();
    page.__APP_ENV__ = before;
  }
});
