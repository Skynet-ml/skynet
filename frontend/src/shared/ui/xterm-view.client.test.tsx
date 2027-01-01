/*
 * Mounts XtermView in jsdom with a fake xterm.js, to check the terminal's settings.
 * xterm-view.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
const copied: string[] = [];

/** The parts of xterm.js that the view uses. */
class FakeTerminal {
  static last: FakeTerminal;
  cols = 80;
  rows = 24;
  selection = "";
  onSelect = () => {};
  parser = { registerOscHandler: () => ({ dispose() {} }) };
  constructor(public options: Record<string, unknown>) {
    FakeTerminal.last = this;
  }
  loadAddon() {}
  open() {}
  onData() {}
  onSelectionChange(listener: () => void) {
    this.onSelect = listener;
  }
  registerLinkProvider() {}
  getSelection() {
    return this.selection;
  }
  select(text: string) {
    this.selection = text;
    this.onSelect();
  }
  focus() {}
  write() {}
  dispose() {}
}

Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  localStorage: dom.window.localStorage,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", {
  configurable: true,
  value: { userAgent: "", platform: "", clipboard: { writeText: async (text: string) => void copied.push(text) } },
});
// jsdom has no canvas; the view then keeps the CSS colors.
dom.window.HTMLCanvasElement.prototype.getContext = (() => null) as never;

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
const { XtermView } = await import("./xterm-view");
const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");

after(() => dom.window.close());

const io = {
  read: () => new Promise<never>(() => {}),
  send: async () => {},
  resize: async () => {},
};

async function mount() {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<XtermView io={io} running label="Terminal" />));
  await React.act(() => new Promise<void>((r) => setTimeout(r, 200)));
  return {
    term: FakeTerminal.last,
    unmount: () => React.act(async () => root.unmount()),
  };
}

const look = ({ options }: FakeTerminal) => [
  options.cursorStyle,
  options.cursorBlink,
  options.scrollback,
];

void test("the cursor and the scrollback follow Settings, also in an open terminal", async () => {
  const { term, unmount } = await mount();
  assert.deepEqual(look(term), ["bar", true, 5000]);
  await React.act(async () =>
    setDevicePrefs({ cursorStyle: "underline", cursorBlink: false, scrollback: 20000 }),
  );
  assert.deepEqual(look(term), ["underline", false, 20000]);
  await unmount();
  const next = await mount();
  assert.notEqual(next.term, term);
  assert.deepEqual(look(next.term), ["underline", false, 20000]);
  await next.unmount();
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
});

void test("selected text is copied only when Settings says so", async () => {
  const { term, unmount } = await mount();
  term.select("one");
  assert.deepEqual(copied, []);
  setDevicePrefs({ copyOnSelect: true });
  term.select("two");
  term.select("");
  assert.deepEqual(copied, ["two"]);
  await unmount();
  setDevicePrefs(DEFAULT_DEVICE_PREFS);
});
