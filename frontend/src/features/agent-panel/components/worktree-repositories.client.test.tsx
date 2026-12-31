import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { ChatWorkspace } from "../lib/chat-workspace";

const added = JSON.parse(
  readFileSync("../.engine-i18n/wave5-P3.json", "utf8"),
) as Record<string, { en: string }>;
const texts = Object.fromEntries(Object.entries(added).map(([key, { en }]) => [key, en]));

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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = {
  ...buildActiveCatalog("en"),
  ...texts,
};

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { localMode: true };

const { createRoot } = await import("react-dom/client");

after(() => dom.window.close());

/** Each call to the engine, as "group/method" and its arguments. */
let calls: Array<[string, ...unknown[]]> = [];
/** The answers of the fake engine. A missing one is an engine error. */
let engine: Record<string, (...args: never[]) => unknown> = {};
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
  } catch {
    return Response.json({ code: "failed", message: "raw engine text" }, { status: 502 });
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

const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { WorktreeControls } = await import("./WorktreeControls");
const { rawWorkspace, sameWorktree } = await import("../lib/chat-workspace");

const repository = (name: string, over = {}) => ({
  name,
  path: `/code/${name}`,
  state: "git",
  found: true,
  hasCommits: true,
  ...over,
});
const SETUP = {
  options: {
    git: true,
    current_branch: "main",
    default_base: "main",
    branches: [{ name: "main", worktree_path: null }],
    has_origin: false,
  },
  settings: { start_from_origin: false },
  project: {},
};
let value: ChatWorkspace;

function Choice({ start }: { start: ChatWorkspace }) {
  const [workspace, setWorkspace] = React.useState(start);
  value = workspace;
  return (
    <TooltipProvider>
      <WorktreeControls
        setup={SETUP as never}
        previous={null}
        started={false}
        onRefresh={() => {}}
        value={workspace}
        onChange={setWorkspace}
      />
    </TooltipProvider>
  );
}
const PROJECT: ChatWorkspace = { provider: "local", repository: null, path: "/code/app" };
const NEW: ChatWorkspace = { ...PROJECT, envMode: "worktree", worktreeBase: "main" };
const chip = () =>
  document.querySelector<HTMLButtonElement>('button[aria-label^="Repositories in the new worktree"]');
const openChip = async () => {
  await React.act(async () => chip()!.click());
  await settle();
};
const box = (name: string) =>
  [...document.querySelectorAll<HTMLButtonElement>('[role="checkbox"]')].find((one) =>
    one.textContent!.startsWith(name),
  );
const toggle = async (name: string) => {
  await React.act(async () => box(name)!.click());
  await settle();
};
const start = (...names: string[]) => {
  localStorage.clear();
  engine = { "projects/repositories": () => names.map((name) => repository(name)) };
};

void test("a new worktree takes all repositories until the user chooses, and the next chat keeps the choice", async () => {
  start("api", "docs");
  const close = await render(<Choice start={NEW} />);
  assert.match(chip()!.textContent!, /All repositories/);
  assert.equal(value.worktreeRepositories, undefined);
  await openChip();
  await toggle("docs");
  assert.deepEqual(value.worktreeRepositories, ["/code/api"]);
  assert.match(chip()!.textContent!, /One more repository/);
  assert.deepEqual(rawWorkspace(value)?.worktree_repositories, ["/code/api"]);
  assert.equal(sameWorktree(value, NEW), false);
  await close();

  const again = await render(<Choice start={{ ...PROJECT, envMode: "local" }} />);
  assert.equal(chip(), null);
  for (const name of ["Current checkout", "New worktree"]) {
    const found = [...document.querySelectorAll("button")].find((one) => one.textContent!.startsWith(name));
    await React.act(async () => found!.click());
    await settle();
  }
  assert.deepEqual(value.worktreeRepositories, ["/code/api"]);
  await again();
});

void test("no repository is a choice too, and it reaches the server", async () => {
  start("api", "docs");
  const close = await render(<Choice start={NEW} />);
  await openChip();
  await press("Select none");
  assert.deepEqual(rawWorkspace(value)?.worktree_repositories, []);
  assert.match(chip()!.textContent!, /No other repositories/);
  await press("Select all");
  assert.deepEqual(value.worktreeRepositories, ["/code/api", "/code/docs"]);
  await close();
});

void test("more than eight repositories start with none, and a search finds one", async () => {
  start("a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8", "docs");
  const close = await render(<Choice start={NEW} />);
  assert.match(chip()!.textContent!, /Choose repositories/);
  await openChip();
  await type(document.querySelector<HTMLInputElement>('input[type="search"], input')!, "doc");
  assert.equal(box("a1"), undefined);
  await toggle("docs");
  assert.deepEqual(value.worktreeRepositories, ["/code/docs"]);
  await close();
});

void test("a repository that left the project leaves the choice, and one without a commit is not offered", async () => {
  start();
  engine["projects/repositories"] = () => [repository("api"), repository("empty", { hasCommits: false })];
  const close = await render(<Choice start={{ ...NEW, worktreeRepositories: ["/code/api", "/code/gone"] }} />);
  assert.deepEqual(value.worktreeRepositories, ["/code/api"]);
  await openChip();
  assert.equal(box("empty"), undefined);
  await close();
});

void test("a project without other repositories shows no choice", async () => {
  start();
  const close = await render(<Choice start={NEW} />);
  assert.equal(chip(), null);
  await close();
});
