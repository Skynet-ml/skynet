/*
 * Mounts the setup's project import in jsdom, over a fake engine route.
 * project-import.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The list's skeleton imports a stylesheet, which Node cannot load.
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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  DocumentFragment: dom.window.DocumentFragment,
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
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  customElements: dom.window.customElements,
  IS_REACT_ACT_ENVIRONMENT: true,
  // The tooltips measure their trigger; jsdom has no ResizeObserver.
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The provider icons read a media query on import; jsdom has none.
const matchMedia = () => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
  addListener() {},
  removeListener() {},
});
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, { matchMedia });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "http://api.test",
  appVersion: "0",
  localMode: true,
};

const { createRoot } = await import("react-dom/client");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { ProjectImportStop } = await import("./ProjectImportStop");

after(() => dom.window.close());

// One time for all projects: the list puts the newest first.
const YESTERDAY = new Date(Date.now() - 86_400_000).toISOString();

const project = (folder: string, more: object = {}) => ({
  id: `folder:${folder}`,
  driver: "claudeAgent",
  title: folder,
  folder,
  updatedAt: YESTERDAY,
  chats: 4,
  git: true,
  known: false,
  ...more,
});

const settle = () =>
  React.act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
  });

/**
 * Mount the stop with a fake engine.
 *
 * Args:
 *   scan: Gives the answer of each scan; it can throw.
 *   chats: The new chats of each folder; a missing folder fails.
 */
async function mount(scan: () => unknown[], chats: Record<string, number> = {}, environmentId?: string) {
  resetLayoutHintsForTests();
  localStorage.clear();
  const imports: string[] = [];
  globalThis.fetch = async (input, init) => {
    const { pathname } = new URL(String(input));
    if (pathname.endsWith("/local/engine/status")) return Response.json({ state: "ready", message: null });
    if (environmentId !== undefined) {
      const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
      assert.equal(args[0], environmentId);
      const method = pathname.split("/v1/linkedImport/")[1];
      if (method === "scan") {
        try {
          return Response.json({ result: scan() });
        } catch {
          return Response.json({ code: "refused", message: "raw scan error", reason: "offline" }, { status: 409 });
        }
      }
      assert.equal(method, "import");
      const [id] = args[1] as [string];
      imports.push(id);
      const count = chats[id.replace("folder:", "")];
      if (count === undefined)
        return Response.json({ code: "refused", message: "raw import error", reason: "offline" }, { status: 409 });
      return Response.json({ result: Array.from({ length: count }, (_, n) => ({ sessionId: id, chatId: `${id}-${n}`, error: null })) });
    }
    if (pathname.endsWith("/v1/import/scan")) {
      try {
        return Response.json({ result: scan() });
      } catch {
        return Response.json({ code: "internal", message: "raw scan error" }, { status: 500 });
      }
    }
    assert.ok(pathname.endsWith("/v1/import/import"), pathname);
    const [[id]] = JSON.parse(String(init?.body)).args as [[string]];
    imports.push(id);
    const count = chats[id.replace("folder:", "")] ?? 0;
    return Response.json({
      result: count
        ? Array.from({ length: count }, (_, n) => ({ sessionId: id, chatId: `${id}-${n}`, error: null }))
        : [{ sessionId: id, chatId: null, error: "raw import error" }],
    });
  };
  const container = document.body.appendChild(document.createElement("div"));
  const root = createRoot(container);
  await React.act(async () => root.render(<ProjectImportStop environmentId={environmentId} />));
  await settle();
  const boxes = () => [...container.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
  return {
    imports,
    boxes,
    ticks: () => boxes().map((box) => box.checked),
    button: () => container.querySelector<HTMLButtonElement>("button")!,
    text: () => container.textContent ?? "",
    alert: () => container.querySelector('[role="alert"]')?.textContent ?? "",
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

void test("recent projects start ticked, and only the ticked ones are imported", async () => {
  let changed = 0;
  const count = () => (changed += 1);
  window.addEventListener("skynet:conversations-changed", count);
  let left = [project("/work/app"), project("/work/lib"), project("/work/small", { chats: 1 })];
  const view = await mount(() => left, { "/work/app": 2 });
  assert.deepEqual(view.ticks(), [true, true, false]);
  assert.match(view.text(), /app/);

  await React.act(async () => view.boxes()[1]!.click());
  assert.deepEqual(view.ticks(), [true, false, false]);
  assert.deepEqual(view.imports, []);
  left = left.slice(1);
  await React.act(async () => view.button().click());
  await settle();

  assert.deepEqual(view.imports, ["folder:/work/app"]);
  assert.equal(changed, 1);
  assert.deepEqual(view.ticks(), [false, false]);
  assert.equal(view.button().disabled, true);
  assert.equal(view.alert(), "");
  window.removeEventListener("skynet:conversations-changed", count);
  await view.unmount();
});

void test("a project that does not come in is named, stays ticked, and shows no raw error", async () => {
  let left = [project("/work/app"), project("/work/lib")];
  const view = await mount(() => left, { "/work/app": 1 });
  left = left.slice(1);
  await React.act(async () => view.button().click());
  await settle();

  assert.deepEqual(view.imports, ["folder:/work/app", "folder:/work/lib"]);
  assert.match(view.alert(), /lib|projects\.missed/);
  assert.doesNotMatch(view.text(), /raw/);
  assert.deepEqual(view.ticks(), [true]);
  assert.equal(view.button().disabled, false);
  await view.unmount();
});

void test("a linked computer imports its own folders, and stops when the link is down", async () => {
  let changed = 0;
  const count = () => (changed += 1);
  window.addEventListener("skynet:conversations-changed", count);
  let down = false;
  let left = [project("/srv/app"), project("/srv/lib"), project("/srv/web")];
  const view = await mount(
    () => {
      if (down) throw new Error();
      return left;
    },
    { "/srv/app": 2 },
    "env-a",
  );
  left = left.slice(1);
  down = true;
  await React.act(async () => view.button().click());
  await settle();
  assert.deepEqual(view.imports, ["folder:/srv/app", "folder:/srv/lib"], "the third folder does not wait for the link");
  assert.equal(changed, 0, "the chats of this computer did not change");
  assert.match(view.text(), /The other computer did not answer/);
  assert.doesNotMatch(view.text(), /raw/);
  window.removeEventListener("skynet:conversations-changed", count);
  await view.unmount();
});

void test("a linked computer that is away says so, and a retry reads it", async () => {
  let works = false;
  const view = await mount(
    () => {
      if (!works) throw new Error();
      return [project("/srv/app")];
    },
    {},
    "env-a",
  );
  const before = view.text();
  assert.doesNotMatch(before, /Could not look for projects|raw/);
  works = true;
  await React.act(async () => view.button().click());
  await settle();
  assert.match(view.text(), /app/);
  await view.unmount();
});

void test("a failed scan can run again, and an empty one offers nothing to import", async () => {
  let works = false;
  const view = await mount(() => {
    if (!works) throw new Error();
    return [];
  });
  assert.match(view.text(), /Could not look for projects|projects\.load_failed/);
  assert.doesNotMatch(view.text(), /raw/);
  works = true;
  await React.act(async () => view.button().click());
  await settle();

  assert.match(view.text(), /No projects to import|projects\.empty/);
  assert.equal(view.boxes().length, 0);
  assert.equal(view.button(), null);
  await view.unmount();
});
