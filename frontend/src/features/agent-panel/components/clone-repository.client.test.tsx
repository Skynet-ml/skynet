/*
 * Clones a repository from the composer's workspace menu in jsdom, with a fake engine.
 * clone-repository.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The repository picker's skeleton imports a stylesheet, which Node cannot load.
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
  // The chip's tooltip measures its trigger when focus returns to it; jsdom has no ResizeObserver.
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
// The menus scroll their items and capture the pointer; jsdom can do neither.
Object.assign(dom.window.Element.prototype, {
  scrollIntoView() {},
  hasPointerCapture: () => false,
  releasePointerCapture() {},
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { localMode: true };

const { createRoot } = await import("react-dom/client");

after(() => dom.window.close());

/** Each call to the engine, as "group/method" and its arguments. */
let calls: Array<[string, ...unknown[]]> = [];
/** The answers of the fake engine. A missing one is an engine error. */
let engine: Record<string, (...args: never[]) => unknown> = {};
/** An engine error with its own code. */
class Refused extends Error {}
const streams = new Map<string, (value: unknown) => void>();
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const { pathname } = new URL(String(input instanceof Request ? input.url : input), "http://localhost");
  if (pathname.endsWith("/local/engine/status")) return Response.json({ state: "ready" });
  const [, group, method] = /\/v1\/([^/]+)\/([^/]+)$/.exec(pathname) ?? [];
  if (!group) return Response.json({}, { status: 404 });
  const { args } = JSON.parse(String(init?.body)) as { args: never[] };
  const name = `${group}/${method}`;
  if (method!.startsWith("watch")) {
    return new Response(
      new ReadableStream<Uint8Array>({
        start(stream) {
          const encoder = new TextEncoder();
          streams.set(name, (value) =>
            stream.enqueue(encoder.encode(`${JSON.stringify({ type: "value", value })}\n`)),
          );
          init?.signal?.addEventListener("abort", () => {
            streams.delete(name);
            stream.error(new DOMException("Aborted", "AbortError"));
          });
        },
      }),
    );
  }
  calls.push([name, ...args]);
  try {
    if (!engine[name]) throw new Error("no answer");
    return Response.json({ result: engine[name](...args) ?? null });
  } catch (error) {
    const code = error instanceof Refused ? error.message : "failed";
    return Response.json({ code, message: "raw engine text" }, { status: 502 });
  }
}) as typeof fetch;

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 20)));
const button = (text: string) =>
  [...document.body.querySelectorAll<HTMLButtonElement>("button")].find(
    (one) => (one.getAttribute("aria-label") ?? one.textContent) === text,
  );
const press = async (text: string) => {
  const found = button(text);
  assert.ok(found, `no button "${text}" in: ${document.body.textContent}`);
  await React.act(async () => found.click());
  await settle();
};
const field = (label: string) => {
  const name = [...document.body.querySelectorAll("label")].find((one) => one.textContent === label);
  assert.ok(name, `no field "${label}"`);
  return document.getElementById(name.htmlFor) as HTMLInputElement;
};
const type = async (input: HTMLInputElement, text: string) => {
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, text);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle();
};
const emit = async (name: string, value: unknown) => {
  await React.act(async () => streams.get(name)!(value));
  await settle();
};
const shown = () => document.body.textContent ?? "";

async function render(node: React.ReactNode) {
  calls = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  await settle();
  return async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
}

const { WorkspaceChip } = await import("./WorkspaceChip");

const CLONE = {
  id: "c1",
  folder: "/code/app",
  name: "me/app",
  phase: "running",
  stage: "receiving",
  percent: 41.6,
  stalled: false,
  error: null,
};

async function open(sent: unknown[] = []) {
  (dom.window as unknown as { skynetDesktop: unknown }).skynetDesktop = { pickFolder: async () => null };
  const close = await render(
    <WorkspaceChip value={null} onChange={(next) => sent.push(next)} allowFolder chats={[]} />,
  );
  await press(button("Project for this chat") ? "Project for this chat" : chipName());
  await press("Clone repository…");
  return close;
}
const chipName = () =>
  document.body.querySelector('button[aria-label^="Project for this chat"]')!.getAttribute("aria-label")!;

const answers = () => ({
  "projects/cloneSettings": () => ({ folder: "/code", byOwner: false }),
  "projects/changeCloneSettings": ({ byOwner }: { byOwner: boolean }) => ({ folder: "/code", byOwner }),
  "sourceControl/discover": () => ({
    tools: [],
    hosts: [
      { kind: "github", label: "GitHub", available: true, version: "2", signedIn: true, accounts: [] },
      { kind: "gitlab", label: "GitLab", available: false, version: null, signedIn: null, accounts: [] },
    ],
  }),
  "projects/cloneFolder": ({ folder, name }: { folder: string; name?: string }) => `${folder}/${name ?? "app"}`,
  "projects/clone": () => ({ id: "c1", folder: "/code/app" }),
  "projects/cancelClone": () => true,
  "projects/retryClone": () => true,
  "projects/removeClone": () => null,
});
const last = (name: string) => calls.filter(([one]) => one === name).at(-1)?.slice(1);

void test("an address is cloned into the chosen folder, and the chat can work there", async () => {
  engine = answers();
  const sent: unknown[] = [];
  const close = await open(sent);
  try {
    await type(field("Repository"), "https://example.com/me/app.git");
    await press("Continue");
    assert.match(shown(), /The new folder: \/code\/app/);
    await type(field("Put it in"), "/work");
    await type(field("Folder name"), "mine");
    assert.match(shown(), /\/work\/mine/);
    await press("Clone");
    assert.deepEqual(last("projects/clone"), [
      { folder: "/work", url: "https://example.com/me/app.git", name: "mine" },
    ]);
    await emit("projects/watchClones", [CLONE]);
    assert.match(shown(), /me\/appDownloading… 42%/);
    // The clone goes on after the dialog closes, and the chip shows it.
    await press("Close");
    assert.ok(button("Downloading… 42%"));
    await emit("projects/watchClones", [{ ...CLONE, phase: "done" }]);
    await press("Cloned");
    await press("Work here");
    assert.deepEqual(sent, [{ provider: "local", repository: null, path: "/code/app" }]);
    assert.equal(streams.size, 0, "the list is still open");
  } finally {
    await close();
  }
});

void test("a name on a code host is looked up first", async () => {
  engine = {
    ...answers(),
    "projects/lookupRepository": () => ({ name: "me/app", url: "https://github.test/me/app", sshUrl: "" }),
  };
  const close = await open();
  try {
    await React.act(async () => {
      document.body
        .querySelector('[aria-label="Where the repository is"]')!
        .dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    await settle();
    const options = [...document.body.querySelectorAll<HTMLElement>('[role="option"]')];
    assert.deepEqual(options.map((one) => one.textContent), ["Address", "GitHub"]);
    await React.act(async () => {
      options[1]!.focus();
      options[1]!.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    });
    await settle();
    await type(field("Repository"), "me/app");
    await press("Continue");
    assert.deepEqual(last("projects/lookupRepository"), [{ service: "github", repository: "me/app" }]);
    await press("Clone");
    assert.deepEqual(last("projects/clone"), [
      { folder: "/code", url: "https://github.test/me/app", service: "github", repository: "me/app" },
    ]);
  } finally {
    await close();
  }
});

void test("a clone can stop, start again and go away", async () => {
  engine = answers();
  const close = await open();
  try {
    await emit("projects/watchClones", [CLONE]);
    await press("Cancel");
    assert.deepEqual(last("projects/cancelClone"), ["c1"]);
    await emit("projects/watchClones", [{ ...CLONE, phase: "failed", error: "fatal: raw git text" }]);
    assert.match(shown(), /The clone failed/);
    assert.doesNotMatch(shown(), /raw git text/);
    await press("Try again");
    assert.deepEqual(last("projects/retryClone"), ["c1"]);
    await press("Remove");
    assert.deepEqual(last("projects/removeClone"), ["c1"]);
  } finally {
    await close();
  }
});

void test("the layout by host and owner is saved, and gives a new path", async () => {
  let byOwner = false;
  engine = {
    ...answers(),
    "projects/changeCloneSettings": (change: { byOwner: boolean }) => {
      byOwner = change.byOwner;
      return { folder: "/code", byOwner };
    },
    "projects/cloneFolder": () => (byOwner ? "/code/example.com/me/app" : "/code/app"),
  };
  const close = await open();
  try {
    await type(field("Repository"), "https://example.com/me/app.git");
    await press("Continue");
    await React.act(async () => field("Sort new clones by host and owner").click());
    await settle();
    assert.deepEqual(last("projects/changeCloneSettings"), [{ byOwner: true }]);
    assert.match(shown(), /\/code\/example\.com\/me\/app/);
  } finally {
    await close();
  }
});

void test("a clone that does not start says so without the engine's own text", async () => {
  engine = { ...answers(), "projects/clone": undefined as never };
  const close = await open();
  try {
    await type(field("Repository"), "https://example.com/me/app.git");
    await press("Continue");
    await press("Clone");
    assert.match(shown(), /The clone did not start/);
    assert.doesNotMatch(shown(), /raw engine text/);
    assert.equal(field("Repository").value, "https://example.com/me/app.git");
  } finally {
    await close();
  }
});

/** The backend's rule: a folder that the user did not pick in the system dialog is refused. */
const onlyPicked = (picked: Set<string>) => ({
  ...answers(),
  "projects/cloneFolder": ({ folder }: { folder: string }) => {
    if (!picked.has(folder)) throw new Refused("local.folder_not_picked");
    return `${folder}/app`;
  },
});

void test("the folder button opens the dialog that gives the chats access to the folder", async () => {
  const picked = new Set(["/code"]);
  engine = onlyPicked(picked);
  const close = await open();
  Object.assign((dom.window as unknown as { skynetDesktop: object }).skynetDesktop, {
    pickFolder: async () => (picked.add("/new"), "/new"),
    pickPath: async () => "/new",
  });
  try {
    await type(field("Repository"), "https://example.com/me/app.git");
    await press("Continue");
    await press("Choose folder…");
    assert.equal(field("Put it in").value, "/new");
    assert.match(shown(), /The new folder: \/new\/app/);
    await press("Clone");
    assert.deepEqual(last("projects/clone"), [{ folder: "/new", url: "https://example.com/me/app.git" }]);
  } finally {
    await close();
  }
});

void test("a typed folder that was not picked says to pick it", async () => {
  engine = onlyPicked(new Set(["/code"]));
  const close = await open();
  try {
    await type(field("Repository"), "https://example.com/me/app.git");
    await press("Continue");
    await type(field("Put it in"), "/secret");
    assert.match(shown(), /Pick this folder first/);
    assert.equal(button("Clone")!.disabled, true);
    await type(field("Put it in"), "/code");
    assert.doesNotMatch(shown(), /Pick this folder first/);
    assert.equal(button("Clone")!.disabled, false);
  } finally {
    await close();
  }
});
