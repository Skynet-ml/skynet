/*
 * The computer-use card and bar in jsdom, with a fake Mac bridge. node --test cannot load .tsx, so a
 * jiti child runs it. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

// A shared module reaches a stylesheet, which Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  Node: dom.window.Node,
  Element: dom.window.Element,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
const { ComputerAccessCards, ComputerUseBar, useChatComputer } = await import("./ComputerUse");

const calls: Array<[string, ...unknown[]]> = [];
let emit: (state: unknown) => void = () => {};
(dom.window as unknown as { skynetDesktop: unknown }).skynetDesktop = {
  computer: {
    state: async () => ({
      pending: [
        {
          id: "r1",
          chat: "c1",
          reason: "Write the list in Notes",
          apps: [
            { name: "Notes", bundleId: "com.apple.Notes", tier: "full" },
            { name: "Safari", bundleId: "com.apple.Safari", tier: "read" },
          ],
        },
        { id: "r2", chat: "other", reason: "", apps: [{ name: "Maps", tier: "full" }] },
      ],
      using: null,
    }),
    respond: async (id: string, allow: boolean) => {
      calls.push(["respond", id, allow]);
      return true;
    },
    stop: async () => {
      calls.push(["stop"]);
      return true;
    },
    onChanged: (listener: (state: unknown) => void) => {
      emit = listener;
      return () => {
        emit = () => {};
      };
    },
  },
};

/** One chat's cards above its bar, as the chat panel shows them. */
function Chat() {
  const computer = useChatComputer("c1");
  return (
    <>
      <ComputerAccessCards requests={computer.pending} />
      <ComputerUseBar app={computer.using?.name} access={computer.access} />
    </>
  );
}

const host = document.createElement("div");
document.body.append(host);
const root = createRoot(host);
after(() => act(() => root.unmount()));

/** Find a button by its label or its text. */
function button(text: string): HTMLButtonElement {
  const found = [...host.querySelectorAll("button")].find((b) =>
    (b.getAttribute("aria-label") ?? b.textContent ?? "").includes(text),
  );
  assert.ok(found, `no ${text} button in: ${host.textContent}`);
  return found;
}

void it("shows only this chat's card, with each app's tier, and sends the answer", async () => {
  await act(async () => root.render(<Chat />));
  const text = host.textContent ?? "";
  assert.match(text, /wants to use 2 apps/);
  assert.match(text, /Write the list in Notes/);
  assert.match(text, /Full control/);
  assert.match(text, /View only/);
  assert.doesNotMatch(text, /Maps/);
  assert.equal(host.querySelector('[role="status"]'), null);
  await act(async () =>
    button("Allow for this chat").dispatchEvent(new MouseEvent("click", { bubbles: true })),
  );
  assert.deepEqual(calls, [["respond", "r1", true]]);
});

void it("names the app only in its own chat, and Stop stops from each chat", async () => {
  await act(async () =>
    emit({ pending: [], using: { chat: "other", name: "Maps", bundleId: "" } }),
  );
  assert.equal(
    host.querySelector('[role="status"]')?.textContent?.replace("Stop", ""),
    "Skynet has access to your computer",
  );
  await act(async () =>
    emit({ pending: [], using: { chat: "c1", name: "Notes", bundleId: "com.apple.Notes" } }),
  );
  assert.match(host.querySelector('[role="status"]')?.textContent ?? "", /is using Notes/);
  await act(async () => button("Stop").dispatchEvent(new MouseEvent("click", { bubbles: true })));
  assert.deepEqual(calls.at(-1), ["stop"]);
});

void it("shows a full-screen card and a clipboard card with their own warnings", async () => {
  await act(async () =>
    emit({
      pending: [
        { id: "s1", chat: "c1", kind: "screen", reason: "Drag the file to the Dock", apps: [] },
        { id: "k1", chat: "c1", kind: "clipboard", reason: "Read the copied code", apps: [] },
      ],
      using: null,
    }),
  );
  const text = host.textContent ?? "";
  assert.match(text, /wants to control your whole screen/);
  assert.match(text, /until this reply ends or you press Stop/);
  assert.match(text, /wants to use your clipboard/);
  assert.match(text, /Never leave private data on the clipboard/);
  assert.doesNotMatch(text, /Full control|View only/);
  const deny = [...host.querySelectorAll("button")].filter((b) => b.textContent === "Deny");
  assert.equal(deny.length, 2);
  await act(async () => deny[1]!.dispatchEvent(new MouseEvent("click", { bubbles: true })));
  assert.deepEqual(calls.at(-1), ["respond", "k1", false]);
});

void it("shows the screen bar while the agent holds the whole screen", async () => {
  await act(async () =>
    emit({ pending: [], using: { chat: "c1", name: "", bundleId: "", screen: true } }),
  );
  assert.equal(
    host.querySelector('[role="status"]')?.textContent?.replace("Stop", ""),
    "Skynet is controlling your screen",
  );
});

void it("keeps Stop while a chat has idle access, and hides the bar when the access ends", async () => {
  await act(async () => emit({ pending: [], using: null, access: true }));
  assert.match(host.textContent ?? "", /Skynet has access to your computer/);
  await act(async () => button("Stop").dispatchEvent(new MouseEvent("click", { bubbles: true })));
  assert.deepEqual(calls.at(-1), ["stop"]);
  await act(async () => emit({ pending: [], using: null, access: false }));
  assert.equal(host.textContent, "");
});
