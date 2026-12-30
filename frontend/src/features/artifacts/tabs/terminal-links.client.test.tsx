/*
 * Mounts the pane's Terminal tab in jsdom with a fake xterm.js, to check that a file in the output
 * opens from the chat's folder. terminal-links.render.test.ts spawns it through jiti.
 */
import assert from "node:assert/strict";
import { createRequire, registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { act } from "react";
import type { ILink, ILinkProvider } from "@xterm/xterm";
import { JSDOM } from "jsdom";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

// Node cannot load a stylesheet.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const LINE = "error in src/a.ts:12";
const opened: unknown[][] = [];
let provider: ILinkProvider | null = null;

/** The parts of xterm.js that the view uses, with one line of output on the screen. */
class FakeTerminal {
  cols = 80;
  rows = 24;
  parser = { registerOscHandler: () => ({ dispose() {} }) };
  buffer = {
    active: {
      getLine: (y: number) =>
        y === 0
          ? {
              isWrapped: false,
              length: LINE.length,
              getCell: (x: number) => ({ getWidth: () => 1, getChars: () => LINE[x] }),
            }
          : undefined,
    },
  };
  loadAddon() {}
  open() {}
  onData() {}
  onSelectionChange() {}
  registerLinkProvider(next: ILinkProvider) {
    provider = next;
  }
  focus() {}
  write() {}
  dispose() {}
}

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { apiUrl: "http://mac.test", localMode: true },
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  skynetDesktop: { openFile: async (...args: unknown[]) => (opened.push(args), true) },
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
  // The shell starts; every other request, such as a read of its output, stays open.
  fetch: (url: string, init?: RequestInit) =>
    init?.method === "POST" && /\/terminal\/[^/]+$/.test(new URL(String(url)).pathname)
      ? Promise.resolve(Response.json({ id: "s1", status: "running", exit_code: null }))
      : new Promise(() => {}),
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
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");

after(() => dom.window.close());

/** Open the Terminal tab of a chat, and give the links in its output. */
async function linksOf(folder: string | null): Promise<ILink[]> {
  provider = null;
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
          folder={folder}
          saved={{ tabs: [], active: null }}
        />
      </TooltipProvider>,
    ),
  );
  await act(async () => openPaneTab({ kind: "terminal", ref: null, preview: false }));
  for (let i = 0; i < 100 && !provider; i++)
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
  assert.ok(provider, "the terminal starts");
  let links: ILink[] = [];
  (provider as ILinkProvider).provideLinks(1, (found) => (links = found ?? []));
  // One Cmd+click for a Mac, or Ctrl+click elsewhere, on each link while the tab is open.
  for (const link of links) {
    link.activate(new dom.window.MouseEvent("click", { ctrlKey: true }), link.text);
    link.activate(new dom.window.MouseEvent("click", { metaKey: true }), link.text);
    link.activate(new dom.window.MouseEvent("click"), link.text);
  }
  await act(async () => root.unmount());
  host.remove();
  return links;
}

void test("a file in the output opens from the chat's folder", async () => {
  const links = await linksOf("/work/app");
  assert.deepEqual(links.map((link) => link.text), ["src/a.ts"]);
  assert.deepEqual(opened, [["/work/app", "src/a.ts", false]]);
});

void test("without a folder, a file in the output is no link", async () => {
  assert.deepEqual(await linksOf(null), []);
});
