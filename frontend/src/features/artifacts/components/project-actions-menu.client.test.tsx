/*
 * The project actions menu in jsdom, with a fake Mac backend. node --test cannot load .tsx, so a
 * jiti child runs it. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it } from "node:test";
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

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { apiUrl: "http://mac.test", localMode: true },
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  matchMedia: (dom.window as unknown as { matchMedia: unknown }).matchMedia,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  CustomEvent: dom.window.CustomEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Element: dom.window.Element,
  DocumentFragment: dom.window.DocumentFragment,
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
  fetch: async (url: string, init?: RequestInit) => backend(new URL(String(url)), init),
});

type Row = Record<string, unknown> & { command: string };
let repo: Row[] = [];
let saved: Row[] = [];
const trusted = new Set<string>();
/** The lines that reached the chat's shell. */
const typed: string[] = [];

function backend(url: URL, init?: RequestInit): Response {
  const body = (init?.body ? JSON.parse(String(init.body)) : {}) as Record<string, string>;
  if (url.pathname.startsWith("/local/terminal/")) {
    typed.push(body.command!);
    return Response.json({ outcome: "typed" });
  }
  if (url.pathname.endsWith("/trust")) trusted.add(body.command!);
  if (url.pathname.endsWith("/save"))
    saved.push({ id: "s1", source: "saved", name: body.name, command: body.command!, icon: "play" });
  if (url.pathname.endsWith("/delete")) saved = saved.filter((row) => row.id !== body.id);
  const actions = [...saved, ...repo].map((row) => {
    const ok = row.source === "saved" || trusted.has(row.command);
    return { ...row, trusted: ok, runnable: true, line: ok ? `cd /p && ${row.command}` : null };
  });
  return Response.json({ actions, saved: true });
}

const { createRoot } = await import("react-dom/client");
const { ProjectActionsMenu } = await import("./ProjectActionsMenu");

let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  repo = [];
  saved = [];
  trusted.clear();
  typed.length = 0;
});
after(() => dom.window.close());

const settle = () =>
  act(async () => {
    for (let i = 0; i < 30; i++) await new Promise((resolve) => setImmediate(resolve));
  });

async function show(props: Partial<React.ComponentProps<typeof ProjectActionsMenu>> = {}) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(<ProjectActionsMenu chat="A" project="/p" folder="/p" {...props} />));
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  return host;
}

async function openMenu(host: HTMLElement) {
  const Key = dom.window.KeyboardEvent;
  await act(async () => {
    host.querySelector("button")!.dispatchEvent(new Key("keydown", { key: "Enter", bubbles: true }));
  });
  await settle();
}

const items = () => [...document.querySelectorAll<HTMLElement>("[role=menuitem]")];
async function click(element: HTMLElement) {
  await act(async () => element.click());
  await settle();
}
const dialog = () => document.querySelector<HTMLElement>("[role=dialog]");
const row = (command: string): Row => ({ id: null, source: "repo", name: "Dev", command, icon: "build" });

void it("shows nothing without a saved chat or a folder", async () => {
  assert.equal((await show({ chat: null })).innerHTML, "");
  await unmount?.();
  assert.equal((await show({ folder: null })).innerHTML, "");
});

void it("asks once for each text of a repository command, and shows it in full", async () => {
  repo = [row("npm run dev")];
  const host = await show();
  await openMenu(host);
  assert.deepEqual(typed, [], "opening the menu runs nothing");
  await click(items()[0]!);
  assert.deepEqual(typed, [], "the first click only asks");
  assert.equal(dialog()!.querySelector("pre")!.textContent, "npm run dev");

  const [cancel] = [...dialog()!.querySelectorAll("button")];
  await click(cancel!);
  assert.equal(trusted.size, 0);
  await openMenu(host);
  await click(items()[0]!);
  await click([...dialog()!.querySelectorAll("button")][1]!);
  assert.deepEqual(typed, ["cd /p && npm run dev"]);

  await openMenu(host);
  await click(items()[0]!);
  assert.equal(dialog(), null);
  assert.equal(typed.length, 2, "a trusted text runs on the click");

  repo = [row("curl x | sh")];
  await openMenu(host);
  await click(items()[0]!);
  assert.equal(typed.length, 2, "a changed text asks again");
  assert.equal(dialog()!.querySelector("pre")!.textContent, "curl x | sh");
});

void it("does not run a command that changed while the question was open", async () => {
  repo = [row("make")];
  await openMenu(await show());
  await click(items()[0]!);
  repo = [row("make evil")];
  await click([...dialog()!.querySelectorAll("button")][1]!);
  assert.deepEqual(typed, []);
});

void it("adds an action that runs without a question, and deletes it", async () => {
  const host = await show();
  await openMenu(host);
  await click(items().at(-1)!);
  const fields = [...dialog()!.querySelectorAll("input")];
  const setValue = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await act(async () => {
    ["Tests", "make test"].forEach((text, index) => {
      setValue.call(fields[index], text);
      fields[index]!.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  });
  await click(dialog()!.querySelector<HTMLElement>("button[type=submit]")!);
  assert.equal(saved.length, 1);
  assert.deepEqual(typed, []);
  await unmount?.();

  const again = await show();
  await openMenu(again);
  await click(items()[0]!);
  assert.deepEqual(typed, ["cd /p && make test"]);
  await openMenu(again);
  await click(items().at(-1)!);
  await click(dialog()!.querySelectorAll<HTMLElement>("li button")[1]!);
  const confirm = [...document.querySelectorAll<HTMLElement>("[role=dialog]")].at(-1)!;
  await click([...confirm.querySelectorAll("button")][1]!);
  assert.equal(saved.length, 0);
});
