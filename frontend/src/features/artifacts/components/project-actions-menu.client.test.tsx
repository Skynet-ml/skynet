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
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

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
  open: (url: string) => void visited.push(url),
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
  Event: dom.window.Event,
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
/** The project has its own list, which replaces the list for all projects. */
let own = false;
/** What the menu asked the backend to delete. */
const deleted: unknown[] = [];
const trusted = new Set<string>();
const trustOf = (command: string, opens: unknown) => JSON.stringify([command, opens ?? null]);
/** The lines that reached the chat's shell. */
const typed: string[] = [];
/** The addresses that the menu opened. */
const visited: string[] = [];
let engine = "ready";
let statusFails = false;
let badAddress = false;
/** As the backend makes them: longer than the engine takes in a command. */
const ID = "0123456789abcdef0123456789abcdef";
type Settle = { id: string; name: string; command: string } | null;
let whenDone: { project: Settle; everywhere: Settle } = { project: null, everywhere: null };
let engineFails = false;
/** What the dialog asked the chat engine to save. */
const settled: unknown[] = [];
type Setup = (NonNullable<Settle> & { waits: boolean }) | null;
let onSetup: { project: Setup; everywhere: Setup } = { project: null, everywhere: null };
const setups: unknown[] = [];
type Rule = { command: string; key: string; when: string };
/** The shortcuts in the chat engine. */
let rules: Rule[] = [];
let keysFail = false;

function backend(url: URL, init?: RequestInit): Response {
  const body = (init?.body ? JSON.parse(String(init.body)) : {}) as Record<string, string>;
  if (url.pathname.endsWith("/projects/settleActions"))
    return engineFails
      ? Response.json({ error: { code: "engine_error" } }, { status: 502 })
      : Response.json({ result: whenDone });
  if (url.pathname.endsWith("/projects/setupActions")) return Response.json({ result: onSetup });
  if (url.pathname.endsWith("/projects/setSetupAction")) {
    const [input] = (body as unknown as { args: [{ folder?: string; action: Setup }] }).args;
    setups.push(input);
    onSetup = { ...onSetup, [input.folder === undefined ? "everywhere" : "project"]: input.action };
    return Response.json({ result: null });
  }
  if (url.pathname.endsWith("/projects/setSettleAction")) {
    const [input] = (body as unknown as { args: [{ folder?: string; action: Settle }] }).args;
    settled.push(input);
    if (engineFails) return Response.json({ error: { code: "engine_error" } }, { status: 502 });
    whenDone = { ...whenDone, [input.folder === undefined ? "everywhere" : "project"]: input.action };
    return Response.json({ result: null });
  }
  if (url.pathname.includes("/keybindings/")) {
    if (keysFail) return Response.json({ error: { code: "engine_error" } }, { status: 502 });
    const [rule, old] = (body as unknown as { args: Rule[] }).args;
    const same = (a: Rule, b?: Rule) => a.command === b?.command && a.key === b.key;
    if (url.pathname.endsWith("/remove")) rules = rules.filter((each) => !same(each, rule));
    if (url.pathname.endsWith("/set")) rules = [...rules.filter((each) => !same(each, old)), rule!];
    return Response.json({ result: { bindings: rules.map((each) => ({ ...each, custom: true })), broken: false } });
  }
  if (url.pathname === "/local/engine/status" && statusFails) return new Response(null, { status: 502 });
  if (url.pathname === "/local/engine/status") return Response.json({ state: engine });
  if (badAddress && url.pathname.endsWith("/save")) return Response.json({ detail: "invalid_preview" }, { status: 422 });
  if (url.pathname.startsWith("/local/terminal/")) {
    typed.push(body.command!);
    return Response.json({ outcome: "typed" });
  }
  if (url.pathname.endsWith("/trust")) trusted.add(trustOf(body.command!, body.opens));
  if (url.pathname.endsWith("/save")) {
    const id = body.id ?? (saved.length ? `${ID}${saved.length}` : ID);
    saved = [...saved.filter((row) => row.id !== id), { ...body, id, source: "saved", command: body.command!, icon: "play" }];
  }
  if (url.pathname.endsWith("/delete")) {
    deleted.push(body.everywhere);
    saved = saved.filter((row) => row.id !== body.id);
  }
  if (url.pathname.endsWith("/reset")) {
    own = false;
    saved = [{ ...general }];
  }
  const actions = [...saved, ...repo].map((row) => {
    const ok = row.source === "saved" || trusted.has(trustOf(row.command, row.open_preview ? row.preview : null));
    return { ...row, trusted: ok, runnable: true, line: ok ? `cd /p && ${row.command}` : null };
  });
  return Response.json({ actions, own, saved: true });
}

const { createRoot } = await import("react-dom/client");
const { ProjectActionsMenu } = await import("./ProjectActionsMenu");
const { msg } = await import("@/shared/lib/messages");
const { publishBindings, readBindings } = await import("../../keybindings/lib/bindings");

let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  repo = [];
  saved = [];
  own = false;
  deleted.length = 0;
  trusted.clear();
  typed.length = visited.length = 0;
  engine = "ready";
  badAddress = engineFails = statusFails = false;
  whenDone = { project: null, everywhere: null };
  settled.length = 0;
  onSetup = { project: null, everywhere: null };
  setups.length = 0;
  rules = [];
  keysFail = false;
  publishBindings(null);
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
const setValue = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
async function fill(texts: string[]) {
  const fields = [...dialog()!.querySelectorAll("input")];
  await act(async () => {
    texts.forEach((text, index) => {
      setValue.call(fields[index], text);
      fields[index]!.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  });
}
const submit = () => click(dialog()!.querySelector<HTMLElement>("button[type=submit]")!);
async function click(element: HTMLElement) {
  await act(async () => element.click());
  await settle();
}
const dialog = () => document.querySelector<HTMLElement>("[role=dialog]");
const general: Row = { id: "g1", source: "saved", name: "Test", command: "make test", icon: "test", everywhere: true };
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

void it("shows the address that a repository command opens, and asks again when it changes", async () => {
  const opening = (preview: string) => ({ ...row("npm run dev"), preview, open_preview: true });
  repo = [opening("http://localhost:3000")];
  const host = await show();
  await openMenu(host);
  await click(items()[0]!);
  assert.match(dialog()!.textContent!, /http:\/\/localhost:3000/);
  await click([...dialog()!.querySelectorAll("button")][1]!);
  assert.deepEqual(visited, ["http://localhost:3000"]);

  repo = [opening("https://other.invalid")];
  await openMenu(host);
  await click(items()[0]!);
  assert.match(dialog()!.textContent!, /https:\/\/other\.invalid/);
  repo = [opening("https://third.invalid")];
  await click([...dialog()!.querySelectorAll("button")][1]!);
  assert.equal(typed.length, 1, "the address changed while the question was open");
  assert.equal(visited.length, 1);
});

void it("does not show an address that the command does not open", async () => {
  repo = [{ ...row("npm run dev"), preview: "http://localhost:3000", open_preview: false }];
  await openMenu(await show());
  await click(items()[0]!);
  assert.doesNotMatch(dialog()!.textContent!, /localhost/);
});

void it("adds an action that runs without a question, and deletes it", async () => {
  const host = await show();
  await openMenu(host);
  await click(items().at(-1)!);
  await fill(["Tests", "make test"]);
  await submit();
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

void it("opens the saved address after the command, and says when an address is wrong", async () => {
  const host = await show();
  await openMenu(host);
  await click(items().at(-1)!);
  await fill(["Dev", "npm run dev", "javascript:x"]);
  badAddress = true;
  await submit();
  assert.ok(dialog()!.querySelector("[role=alert]"));
  badAddress = false;
  await fill(["Dev", "npm run dev", "http://localhost:3000"]);
  assert.equal(dialog()!.querySelector("[role=alert]"), null);
  await click(dialog()!.querySelectorAll<HTMLElement>("[role=switch]")[0]!);
  await submit();
  assert.deepEqual([saved[0]!.preview, saved[0]!.open_preview, saved[0]!.stop_on_settle], ["http://localhost:3000", true, false]);
  await unmount?.();
  assert.deepEqual(visited, []);

  await openMenu(await show());
  await click(items()[0]!);
  assert.deepEqual([typed, visited], [["cd /p && npm run dev"], ["http://localhost:3000"]]);
});

void it("saves an action for all projects, and marks it in the list", async () => {
  const host = await show();
  await openMenu(host);
  await click(items().at(-1)!);
  await fill(["Tests", "make test"]);
  await click([...dialog()!.querySelectorAll<HTMLElement>("[role=switch]")].at(-1)!);
  await submit();
  assert.equal(saved[0]!.everywhere, true);
  const mark = msg("project_actions.everywhere" as never);
  assert.ok([...dialog()!.querySelectorAll("li span")].some((each) => each.textContent === mark));
});

const buttonNamed = (text: string) =>
  [...document.querySelectorAll<HTMLElement>("[role=dialog] button")].filter((each) => each.textContent === text).at(-1);

void it("goes back to the list for all projects after a question", async () => {
  saved = [{ ...general, id: "o1", command: "npm test", everywhere: false }];
  own = true;
  const host = await show();
  await openMenu(host);
  await click(items().at(-1)!);
  assert.match(dialog()!.textContent!, /This project has its own list/);
  await click(buttonNamed("Use the list for all projects")!);
  assert.equal(saved[0]!.command, "npm test", "the first click only asks");
  await click(buttonNamed("Replace the list")!);
  assert.match(dialog()!.querySelector("li")!.textContent!, /make test/);
  assert.equal(buttonNamed("Use the list for all projects"), undefined);
  assert.doesNotMatch(dialog()!.textContent!, /This project has its own list/);
});

void it("deletes an action for all projects only when the user asks for that", async () => {
  for (const everywhere of [false, true]) {
    saved = [{ ...general }];
    await openMenu(await show());
    await click(items().at(-1)!);
    await click(dialog()!.querySelectorAll<HTMLElement>("li button")[1]!);
    const confirm = [...document.querySelectorAll<HTMLElement>("[role=dialog]")].at(-1)!;
    const choice = confirm.querySelector<HTMLElement>("[role=switch]")!;
    assert.equal(choice.getAttribute("aria-checked"), "false");
    if (everywhere) await click(choice);
    await click(buttonNamed("Delete")!);
    assert.equal(deleted.at(-1), everywhere);
    await unmount?.();
  }
});

void it("offers the stop only while the chat engine is there", async () => {
  engine = "off";
  await openMenu(await show());
  await click(items().at(-1)!);
  const switches = [...dialog()!.querySelectorAll("[role=switch]")];
  assert.deepEqual(
    switches.map((each) => each.id.split("-").at(-1)),
    ["open", "everywhere"],
  );
});

void it("offers the stop after a failed read of the engine state, also while the engine starts", async () => {
  const stop = () => [...dialog()!.querySelectorAll("[role=switch]")].some((each) => each.id.endsWith("-stop"));
  const nextPoll = () => act(async () => new Promise((resolve) => setTimeout(resolve, 2_200)));
  // The page knows an engine that is off before the read fails.
  engine = "off";
  await openMenu(await show());
  await click(items().at(-1)!);
  await unmount?.();
  statusFails = true;
  await openMenu(await show());
  await click(items().at(-1)!);
  assert.equal(stop(), false);
  statusFails = false;
  engine = "starting";
  await nextPoll();
  assert.equal(stop(), true);
  engine = "ready";
  await nextPoll();
  assert.equal(stop(), true);
});

const labelled = (label: string) => {
  const found = [...dialog()!.querySelectorAll("label")].find((each) => each.textContent === label);
  return document.getElementById(found?.htmlFor ?? "") as HTMLInputElement;
};
async function saveCommand(label: string, command: string) {
  const field = labelled(label);
  await act(async () => {
    setValue.call(field, command);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await click(field.closest("form")!.querySelector<HTMLElement>("button[type=submit]")!);
}

void it("saves the command for the end of a chat, for this project and for all projects", async () => {
  whenDone = { project: null, everywhere: { id: "tidy", name: "Tidy", command: "make tidy" } };
  await openMenu(await show());
  await click(items().at(-1)!);
  assert.equal(labelled("All projects").value, "make tidy");
  await saveCommand("This project", " make clean ");
  assert.equal(labelled("This project").value, "make clean");
  assert.match(dialog()!.textContent!, /uses its own command instead/);
  await saveCommand("All projects", "make all");
  await saveCommand("This project", "");
  assert.deepEqual(settled, [
    { folder: "/p", action: { id: "when-done", name: "When the chat is done", command: "make clean" } },
    { action: { id: "tidy", name: "Tidy", command: "make all" } },
    { folder: "/p", action: null },
  ]);
  assert.equal(saved.length, 0);
});

void it("saves the command for a new worktree, and whether the agent waits for it", async () => {
  onSetup = { project: null, everywhere: { id: "deps", name: "Deps", command: "npm ci", waits: true } };
  await openMenu(await show());
  await click(items().at(-1)!);
  const section = [...dialog()!.querySelectorAll("section")].find(
    (each) => document.getElementById(each.getAttribute("aria-labelledby") ?? "")?.textContent === msg("project_actions.setup"),
  )!;
  const [own, all] = [...section.querySelectorAll("form")];
  const waits = (form: Element) => form.querySelector<HTMLElement>("[role=switch]");
  assert.equal(waits(own!), null, "no command, no wait");
  assert.equal(waits(all!)!.getAttribute("aria-checked"), "true");
  await click(waits(all!)!);
  await click(all!.querySelector<HTMLElement>("button[type=submit]")!);
  await act(async () => {
    const field = own!.querySelector("input")!;
    setValue.call(field, "make deps");
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await click(own!.querySelector<HTMLElement>("button[type=submit]")!);
  assert.deepEqual(setups, [
    { action: { id: "deps", name: "Deps", command: "npm ci", waits: false } },
    { folder: "/p", action: { id: "setup", name: msg("project_actions.setup"), command: "make deps", waits: false } },
  ]);
  assert.equal(settled.length, 0);
});

void it("keeps the typed command when the engine does not save it", async () => {
  await openMenu(await show());
  await click(items().at(-1)!);
  engineFails = true;
  await saveCommand("This project", "make clean");
  assert.equal(settled.length, 1);
  assert.equal(labelled("This project").value, "make clean");
});

void it("offers to read the commands for the end of a chat again", async () => {
  engineFails = true;
  await openMenu(await show());
  await click(items().at(-1)!);
  const alert = dialog()!.querySelector<HTMLElement>("[role=alert]")!;
  assert.ok(alert);
  engineFails = false;
  await click(alert.querySelector("button")!);
  assert.equal(labelled("This project").value, "");
});

const f7 = { command: `script.${ID.slice(0, 24)}.run`, key: "f7", when: "" };
async function press(target: EventTarget, init: KeyboardEventInit) {
  const event = new dom.window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
  await act(async () => void target.dispatchEvent(event));
  await settle();
  return event.defaultPrevented;
}
const button = (label: string) =>
  document.querySelector<HTMLElement>(`[role=dialog] button[aria-label="${label}"]`)!;

void it("gives an action a shortcut, which runs it in this chat", async () => {
  rules = [{ command: "sidebar.toggle", key: "f6", when: "" }];
  await readBindings();
  const host = await show();
  await openMenu(host);
  await click(items().at(-1)!);
  await fill(["Tests", "make test"]);
  const field = labelled("Shortcut");
  await act(async () => field.focus());
  await press(field, { key: "a", code: "KeyA" });
  assert.equal(field.value, "", "a letter alone is no shortcut");
  await press(field, { key: "F6", code: "F6" });
  assert.equal(field.value, "");
  assert.match(dialog()!.textContent!, /sidebar.* already uses these keys/i);
  await press(field, { key: "F7", code: "F7" });
  assert.equal(field.value, "F7");
  await submit();
  assert.deepEqual(rules.at(-1), f7);
  assert.equal(await press(document.body, { key: "F7", code: "F7" }), false, "the open dialog keeps the keys");
  assert.deepEqual(typed, []);
  await unmount?.();

  const again = await show();
  assert.equal(await press(document.body, { key: "F7", code: "F7" }), true);
  assert.deepEqual(typed, ["cd /p && make test"]);
  assert.equal(await press(document.body, { key: "F7", code: "F7", repeat: true }), true);
  assert.equal(typed.length, 1, "a held key runs it once");
  await openMenu(again);
  assert.match(items()[0]!.textContent!, /F7/);
});

void it("lets a key pass when this project does not have its action", async () => {
  rules = [f7];
  await readBindings();
  await show();
  await settle();
  assert.equal(await press(document.body, { key: "F7", code: "F7" }), false);
  saved = [{ id: ID, source: "saved", name: "Tests", command: "make test", icon: "play" }];
  await press(document.body, { key: "F7", code: "F7" });
  assert.equal(await press(document.body, { key: "F7", code: "F7" }), true, "another window added the action");
  assert.deepEqual(typed, ["cd /p && make test"]);
});

void it("does not run the action in a chat that the user left", async () => {
  saved = [{ id: ID, source: "saved", name: "Tests", command: "make test", icon: "play" }];
  rules = [f7];
  await readBindings();
  await show();
  await act(async () => {
    document.body.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "F7", bubbles: true }));
    await unmount?.();
  });
  unmount = null;
  await settle();
  assert.deepEqual(typed, []);
});

void it("removes the shortcut with Backspace, and with its action", async () => {
  for (const way of ["key", "action"]) {
    saved = [{ id: ID, source: "saved", name: "Tests", command: "make test", icon: "play" }];
    rules = [f7];
    await readBindings();
    await openMenu(await show());
    await click(items().at(-1)!);
    if (way === "key") {
      await click(button("Edit Tests"));
      const field = labelled("Shortcut");
      assert.equal(field.value, "F7");
      await press(field, { key: "Backspace", code: "Backspace" });
      assert.equal(field.value, "");
      await submit();
      assert.equal(saved.length, 1);
    } else {
      await click(button("Delete Tests"));
      const confirm = [...document.querySelectorAll<HTMLElement>("[role=dialog]")].at(-1)!;
      await click([...confirm.querySelectorAll("button")][1]!);
      assert.equal(saved.length, 0);
    }
    assert.deepEqual(rules, [], way);
    await unmount?.();
    unmount = null;
  }
});

void it("saves a new action once when only its shortcut fails", async () => {
  await readBindings();
  await openMenu(await show());
  await click(items().at(-1)!);
  await fill(["Tests", "make test"]);
  await press(labelled("Shortcut"), { key: "F7", code: "F7" });
  keysFail = true;
  await submit();
  assert.equal(labelled("Shortcut").value, "F7", "the form keeps the keys");
  keysFail = false;
  await submit();
  assert.equal(saved.length, 1);
  assert.deepEqual(rules, [f7]);
});

void it("offers no shortcut without the engine", async () => {
  await openMenu(await show());
  await click(items().at(-1)!);
  assert.equal(dialog()!.textContent!.includes("Shortcut"), false);
});

void it("a link that only reads shows the actions and runs none", async () => {
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  saved = [general];
  try {
    await openMenu(await show());
    assert.ok(items().length >= 2);
    assert.equal(items().every((el) => el.getAttribute("aria-disabled") === "true"), true);
  } finally {
    page.__APP_ENV__ = before;
  }
});
