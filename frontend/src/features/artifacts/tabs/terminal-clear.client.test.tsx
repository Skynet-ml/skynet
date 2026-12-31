/*
 * Mounts the pane's Terminal tab in jsdom with a fake xterm.js and a fake backend that keeps the
 * output by offset, as app_terminal.py does. terminal-clear.render.test.ts spawns it through jiti.
 */
import assert from "node:assert/strict";
import { createRequire, registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { act } from "react";
import { JSDOM } from "jsdom";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

// Node cannot load a stylesheet.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

/** What the user sees: xterm.js keeps its lines after a form feed, and drops them on `clear`. */
class FakeTerminal {
  static last: FakeTerminal | null = null;
  cols = 80;
  rows = 24;
  text = "";
  parser = { registerOscHandler: () => ({ dispose() {} }) };
  constructor() {
    FakeTerminal.last = this;
  }
  loadAddon() {}
  area = document.createElement("textarea");
  open(host: HTMLElement) {
    const xterm = document.createElement("div");
    xterm.className = "xterm";
    xterm.append(this.area);
    host.append(xterm);
  }
  onData() {}
  onSelectionChange() {}
  registerLinkProvider() {}
  focus() {
    this.area.focus();
  }
  write(data: string) {
    this.text += data;
  }
  clear() {
    this.text = "";
  }
  dispose() {}
}

/** The kept output of the shell, and how much of it a clear dropped. */
const kept = { output: "old line\n$ ", dropped: 0 };
/** The backend has no clear route, as an older app. */
let noRoute = false;

async function backend(url: URL, init?: RequestInit): Promise<Response> {
  const [, , root, , action] = url.pathname.split("/");
  const state = { id: "s1", status: "running", exit_code: null };
  if (root !== "terminal") return new Promise(() => {});
  if (action === "output") {
    // The real route waits for new output.
    await new Promise((resolve) => setTimeout(resolve, 10));
    const since = Math.max(Number(url.searchParams.get("since")), kept.dropped);
    return Response.json({
      ...state,
      data: kept.output.slice(since - kept.dropped),
      offset: kept.dropped + kept.output.length,
    });
  }
  if (action === "clear") {
    if (noRoute) return Response.json({}, { status: 404 });
    kept.dropped += kept.output.length;
    kept.output = "";
  }
  if (action === "input" && JSON.parse(String(init?.body)).data === "\u000c") kept.output += "$ ";
  return Response.json(state);
}

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { apiUrl: "http://mac.test", localMode: true },
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
});
dom.window.HTMLCanvasElement.prototype.getContext = () => null;
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  matchMedia: (dom.window as unknown as { matchMedia: unknown }).matchMedia,
  HTMLElement: dom.window.HTMLElement,
  CustomEvent: dom.window.CustomEvent,
  Node: dom.window.Node,
  Element: dom.window.Element,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  fetch: (url: string, init?: RequestInit) => backend(new URL(String(url)), init),
});
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: { userAgent: "Mac", platform: "MacIntel" },
});

/** Put a fake in the module cache, so the view's own import gets it. */
const require = createRequire(import.meta.url);
function fakeModule(id: string, exports: object) {
  const file = require.resolve(id);
  require.cache[file] = { id: file, filename: file, loaded: true, exports } as NodeJS.Module;
}
fakeModule("@xterm/xterm", { Terminal: FakeTerminal });
fakeModule("@xterm/addon-fit", {
  FitAddon: class {
    fit() {}
  },
});

const { createRoot } = await import("react-dom/client");
const { PaneHost } = await import("../components/PaneHost");
const { openPaneTab } = await import("./registry");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

after(() => dom.window.close());

const wait = (ms: number) => act(() => new Promise<void>((resolve) => setTimeout(resolve, ms)));

/** Open the Terminal tab of the chat in a new view, and wait until its output is on the screen. */
async function view() {
  FakeTerminal.last = null;
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () =>
    root.render(
      <TooltipProvider>
        <PaneHost
          changes={<p />}
          chatKey="A"
          conversationId="A"
          folder={null}
          saved={{ tabs: [], active: null }}
        />
      </TooltipProvider>,
    ),
  );
  await act(async () => openPaneTab({ kind: "terminal", ref: null, preview: false }));
  const text = () => FakeTerminal.last?.text ?? "";
  for (let i = 0; i < 100 && !text().includes("$ "); i++) await wait(20);
  assert.match(text(), /\$ /, "the terminal starts");
  return {
    text,
    clear: async () => {
      const area = document.createElement("textarea");
      host.querySelector('[data-shell] [dir="ltr"]')!.append(area);
      await act(async () => area.focus());
      const key = { key: "k", code: "KeyK", metaKey: true, bubbles: true, cancelable: true };
      await act(async () => void area.dispatchEvent(new dom.window.KeyboardEvent("keydown", key)));
      await wait(100);
    },
    close: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

void test("Cmd+K clears the view, and a new view of the same shell does not bring the old output back", async () => {
  const first = await view();
  assert.match(first.text(), /old line/);
  await first.clear();
  assert.equal(first.text(), "$ ");
  await first.close();
  const second = await view();
  assert.equal(second.text(), "$ ");
  await second.close();
});

void test("the view also clears when the backend cannot", async () => {
  Object.assign(kept, { output: "old line\n$ ", dropped: 0 });
  noRoute = true;
  const first = await view();
  await first.clear();
  assert.equal(first.text(), "$ ");
  await first.close();
});

void test("after Cmd+W closes a terminal, the terminal that shows next has the focus", async () => {
  setKeyRules([
    {
      command: "terminal.close",
      key: "mod+w",
      condition: { type: "identifier", name: "terminalFocus" },
    },
    { command: "terminal.new", key: "mod+n" },
    { command: "terminal.split", key: "mod+d" },
  ]);
  const hit = async (letter: string) => {
    const key = { key: letter, code: `Key${letter.toUpperCase()}`, metaKey: true };
    const event = new dom.window.KeyboardEvent("keydown", {
      ...key,
      bubbles: true,
      cancelable: true,
    });
    await act(async () => void document.activeElement!.dispatchEvent(event));
    await wait(200);
    return event.defaultPrevented;
  };
  const shell = () =>
    document.activeElement?.closest(".xterm")?.closest<HTMLElement>("[data-shell]")?.dataset.shell;
  const pane = await view();
  await hit("n");
  await hit("d");
  assert.equal(document.querySelectorAll(".xterm").length, 3);
  assert.equal(shell(), "99", "the new split has the focus");
  assert.equal(await hit("w"), true);
  assert.equal(shell(), "1", "the other shell of the tab has the focus");
  assert.equal(await hit("w"), true);
  assert.equal(shell(), "0", "the other Terminal tab has the focus");
  assert.equal(await hit("w"), true, "and the key closes it too");
  assert.equal(document.querySelectorAll(".xterm").length, 0);
  setKeyRules(null);
  await pane.close();
});
