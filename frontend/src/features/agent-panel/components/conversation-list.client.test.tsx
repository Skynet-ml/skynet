/*
 * Mounts the sidebar chat list in jsdom (SKY-1021).
 * conversation-list.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  FocusEvent: dom.window.FocusEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real list still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { ConversationList } = await import("./ConversationDrawer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");

after(() => dom.window.close());

const NOW = new Date().toISOString();
const ROWS = [
  { id: "a", title: "Tune the ranking prompt", pinned: false, updatedAt: NOW },
  { id: "b", title: "Fix the flaky metric", pinned: false, updatedAt: NOW },
];

/** Mount the list with two chats; `show` renders it again with other rows. */
async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const noop = () => {};
  const show = (rows: typeof ROWS, loading = false) =>
    React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <ConversationList
            conversations={rows as never}
            loading={loading}
            activeId={null}
            unreadIds={new Set()}
            busyIds={new Set()}
            query=""
            onPick={noop}
            onRename={noop}
            onTogglePin={noop}
            onDelete={noop}
          />
        </LocaleProvider>,
      ),
    );
  await show(ROWS);
  return { container, root, show };
}

/** Open row `index`'s menu and pick the action named `label`. */
async function pickAction(container: Element, index: number, label: string) {
  await click(container.querySelectorAll('button[aria-label="More actions"]')[index]!);
  const item = [...document.querySelectorAll("button")].find((b) => b.textContent === label);
  assert.ok(item, document.body.innerHTML);
  await click(item);
}

const renameInput = () =>
  document.querySelector<HTMLInputElement>('input[aria-label="Rename chat"]');
/** True when a dialog that shows `text` is open. */
const dialogShows = (text: string) =>
  [...document.querySelectorAll('[role="dialog"]')].some((d) => d.textContent?.includes(text));

/** Click `el` inside act. */
async function click(el: Element) {
  await React.act(async () => {
    (el as HTMLElement).click();
  });
}

void test("hidden row actions take no clicks until hover or focus, and show on touch", async () => {
  const { container, root } = await mount();
  const pin = container.querySelector('button[aria-label="Pin"]');
  assert.ok(pin, container.innerHTML);
  const actions = pin.parentElement!.className.split(/\s+/);
  for (const cls of [
    "pointer-events-none",
    "opacity-0",
    "group-hover/row:pointer-events-auto",
    "group-focus-within/row:pointer-events-auto",
    "pointer-coarse:pointer-events-auto",
    "pointer-coarse:opacity-100",
  ]) {
    assert.ok(actions.includes(cls), `missing ${cls}`);
  }
  const row = container.querySelector("li > button")!.className.split(/\s+/);
  assert.ok(row.includes("h-11") && row.includes("lg:h-[30px]"));
  await React.act(async () => root.unmount());
  container.remove();
});

void test("each rename opens with that chat's full title in the draft", async () => {
  const { container, root } = await mount();
  for (const [index, title] of [
    [0, "Tune the ranking prompt"],
    [1, "Fix the flaky metric"],
  ] as const) {
    const menus = container.querySelectorAll('button[aria-label="More actions"]');
    assert.equal(menus.length, 2, container.innerHTML);
    await click(menus[index]!);
    const rename = [...document.querySelectorAll("button")].find(
      (b) => b.textContent === "Rename chat",
    );
    assert.ok(rename, document.body.innerHTML);
    await click(rename);
    const input = document.querySelector<HTMLInputElement>('input[aria-label="Rename chat"]');
    assert.ok(input, document.body.innerHTML);
    assert.equal(input.value, title);
    assert.deepEqual([input.selectionStart, input.selectionEnd], [0, title.length]);
    const cancel = [...document.querySelectorAll("button")].find((b) => b.textContent === "Cancel");
    await click(cancel!);
  }
  await React.act(async () => root.unmount());
  container.remove();
});

void test("a chat that leaves the list closes its dialog, and the dialog does not come back", async () => {
  const { container, root, show } = await mount();
  for (const [label, text] of [
    ["Rename chat", "Keep it short and recognizable"],
    ["Delete…", "Delete chat?"],
  ] as const) {
    await pickAction(container, 0, label);
    assert.ok(dialogShows(text), document.body.innerHTML);
    await show([], true);
    assert.equal(dialogShows(text), false);
    await show(ROWS);
    assert.equal(dialogShows(text), false);
    await pickAction(container, 0, label);
    assert.ok(dialogShows(text));
    await show(ROWS.slice(1));
    assert.equal(dialogShows(text), false);
    await show(ROWS);
    assert.equal(dialogShows(text), false);
  }
  await React.act(async () => root.unmount());
  container.remove();
});

void test("opening the same chat's rename again drops the last draft", async () => {
  const { container, root } = await mount();
  await pickAction(container, 0, "Rename chat");
  await React.act(async () => {
    const input = renameInput()!;
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    set.call(input, "Half typed");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  assert.equal(renameInput()!.value, "Half typed");
  await click([...document.querySelectorAll("button")].find((b) => b.textContent === "Cancel")!);
  await pickAction(container, 0, "Rename chat");
  assert.equal(renameInput()!.value, "Tune the ranking prompt");
  await React.act(async () => root.unmount());
  container.remove();
});
