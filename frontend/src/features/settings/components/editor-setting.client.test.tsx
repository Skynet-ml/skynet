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
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  localStorage: dom.window.localStorage,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// jsdom has no canvas and reports each call: the flood of reports is more than the parent process keeps.
dom.window.HTMLCanvasElement.prototype.getContext = (() => null) as never;
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

// The other parts of the tab need the backend; without it they show nothing.
let engineAnswer: ((method: string, args: unknown[]) => Response) | null = null;
let engineReady = false;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  if (engineReady && String(input).endsWith("/local/engine/status"))
    return Response.json({ state: "ready", accounts: [] });
  const method = /\/local\/engine\/v1\/editors\/(\w+)$/.exec(String(input))?.[1];
  if (!method || !engineAnswer) return new Response("{}", { status: 500 });
  return engineAnswer(method, (JSON.parse(String(init?.body)) as { args: unknown[] }).args);
}) as typeof fetch;
Object.assign(dom.window.HTMLElement.prototype, {
  scrollIntoView() {},
  hasPointerCapture: () => false,
});
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { LocaleProvider } = await import("@/shared/providers");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { openInEditor } = await import("@/shared/ui/agent/file-actions");
const { CodeTab } = await import("./CodeTab");
const { SettingsModalProvider } = await import("../hooks/use-settings-modal");
const { AppRouterContext } = await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { visibleSettingsTabs } = await import("../lib/tabs");
after(() => dom.window.close());

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 0)));
const text = () => document.body.textContent!;
const select = () => document.querySelector<HTMLElement>('[role="combobox"][aria-label="Default editor"]');

/** Mount the Code tab on a computer with this desktop app, run `body`, and unmount it. */
async function onDesktop(desktop: object | null, body: () => Promise<void>) {
  resetLayoutHintsForTests();
  dom.window.localStorage.clear();
  if (desktop) Object.assign(window, { skynetDesktop: desktop });
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <TooltipProvider>
            <AppRouterContext.Provider value={{ push() {}, replace() {}, prefetch() {} } as never}>
              <SettingsModalProvider>
                <CodeTab />
              </SettingsModalProvider>
            </AppRouterContext.Provider>
          </TooltipProvider>
        </LocaleProvider>,
      ),
    );
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    Reflect.deleteProperty(window, "skynetDesktop");
  }
}

async function pick(label: string) {
  await React.act(async () => {
    select()!.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find(
    (node) => node.textContent === label,
  );
  assert.ok(option, `${label} in ${text()}`);
  await React.act(async () => {
    option.focus();
    option.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  });
  await settle();
}

// This test is first: after one good read, the page keeps that list when a later read fails.
void test("a failed read can be tried again, and a choice is saved in the desktop app", async () => {
  const list = {
    editors: [
      { id: "vscode", label: "VS Code" },
      { id: "zed", label: "Zed" },
    ],
    chosen: "vscode",
  };
  let broken = true;
  let refused = false;
  const saved: string[] = [];
  const errors: unknown[] = [];
  const realError = toast.error;
  toast.error = ((content: unknown) => (errors.push(content), "")) as typeof toast.error;
  try {
    await onDesktop(
      {
        listEditors: async () => {
          if (broken) throw new Error("no answer");
          return { ...list };
        },
        chooseEditor: async (id: string) => {
          if (refused) return false;
          saved.push(id);
          list.chosen = id;
          return true;
        },
      },
      async () => {
        assert.ok(text().includes("Default editor"));
        assert.equal(select(), null);
        broken = false;
        const retry = [...document.querySelectorAll("button")].find(
          (node) => node.textContent === "Try again",
        );
        assert.ok(retry, text());
        await React.act(async () => retry.click());
        await settle();
        assert.ok(select()?.textContent?.includes("VS Code"));

        await pick("Zed");
        assert.deepEqual(saved, ["zed"]);
        assert.ok(select()?.textContent?.includes("Zed"));
        assert.deepEqual(errors, []);

        refused = true;
        await pick("VS Code");
        assert.equal(errors.length, 1);
        assert.ok(select()?.textContent?.includes("Zed"), "the saved editor stays");
      },
    );
  } finally {
    toast.error = realError;
  }
});

void test("a browser and an older desktop app have no editor setting", async () => {
  await onDesktop(null, async () => assert.ok(!text().includes("Default editor")));
  await onDesktop({ listEditors: async () => ({ editors: [], chosen: null }) }, async () =>
    assert.ok(!text().includes("Default editor")),
  );
});

void test("a computer with no editor says so", () =>
  onDesktop(
    { listEditors: async () => ({ editors: [], chosen: null }), chooseEditor: async () => false },
    async () => {
      assert.equal(select(), null);
      assert.ok(text().includes("No editor found. Install an editor"));
    },
  ));

void test("the engine's editors show, and the engine opens the folder in one of them", async () => {
  const opened: unknown[] = [];
  const saved: string[] = [];
  const errors: unknown[] = [];
  const fallback: unknown[] = [];
  let refused = false;
  let stopped = false;
  let lost = false;
  let chosen = "zed";
  const realError = toast.error;
  toast.error = ((content: unknown) => (errors.push(content), "")) as typeof toast.error;
  engineAnswer = (method, args) => {
    if (method === "list")
      return Response.json({
        result: [
          { id: "webstorm", name: "WebStorm" },
          { id: "zed", name: "Zed" },
          { id: "file-manager", name: "File Manager" },
        ],
      });
    if (lost) return Response.json({ code: "disconnected" }, { status: 503 });
    if (stopped) return Response.json({ code: "disconnected", reason: "off" }, { status: 503 });
    opened.push(args[0]);
    return refused ? Response.json({ code: "local.folder_not_picked" }, { status: 403 }) : Response.json({ result: null });
  };
  try {
    await onDesktop(
      {
        listEditors: async () => ({ editors: [{ id: "vscode", label: "VS Code" }], chosen }),
        chooseEditor: async (id: string) => (saved.push(id), (chosen = id), true),
        openInEditor: async (...args: unknown[]) => {
          fallback.push(args);
          return true;
        },
      },
      async () => {
        assert.ok(select()?.textContent?.includes("Zed"), text());
        openInEditor("/p/app");
        await settle();
        openInEditor("/p/app", "src/a.py", 12, "webstorm");
        await settle();
        await settle();
        assert.deepEqual(opened, [
          { folder: "/p/app", editor: "zed" },
          { folder: "/p/app", editor: "webstorm", file: "src/a.py", line: 12 },
        ]);
        assert.deepEqual(saved, ["webstorm"]);
        assert.ok(select()?.textContent?.includes("WebStorm"), "the editor of the last open is the choice");
        assert.deepEqual(errors, []);
        refused = true;
        openInEditor("/p/other");
        await settle();
        assert.equal(errors.length, 1);
        // Only the answer is lost: the editor can be open, so the desktop app does not open a second one.
        lost = true;
        openInEditor("/p/other");
        await settle();
        assert.equal(errors.length, 2);
        assert.deepEqual(fallback, [], "the desktop app opens nothing while the engine runs");
        lost = false;
        // The engine stopped after it gave the list.
        stopped = true;
        openInEditor("/p/app", "src/a.py", 12, "webstorm");
        await settle();
        assert.deepEqual(fallback, [["/p/app", "src/a.py", 12, "webstorm"]]);
        assert.equal(errors.length, 2);
      },
    );
  } finally {
    engineAnswer = null;
    toast.error = realError;
  }
});

void test("the Mac app shows the linked computers once, in the Code tab, next to the phone access", async () => {
  engineReady = true;
  try {
    await onDesktop({}, async () => {
      for (const id of ["settings-computer-links", "settings-phone"])
        assert.equal(document.querySelectorAll(`section[aria-labelledby$="${id}"]`).length, 1, id);
    });
    assert.ok(!visibleSettingsTabs(false).includes("security"));
  } finally {
    engineReady = false;
  }
});
