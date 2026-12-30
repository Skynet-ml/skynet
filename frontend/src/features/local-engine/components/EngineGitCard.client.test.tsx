/*
 * Mounts the Git card of an engine chat in jsdom. EngineGitCard.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// The skeleton imports a stylesheet, which Node cannot load.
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
  // next-auth's channel keeps the process alive after the last test.
  BroadcastChannel: undefined,
  // The tooltip measures its trigger; jsdom has no ResizeObserver.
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

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { EngineGitCard } = await import("./EngineGitCard");
const { engineMsg } = await import("../lib/text");
const { msg } = await import("@/shared/lib/messages");

after(() => dom.window.close());

const settle = (ms = 30) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const click = async (el: Element | null | undefined) => {
  assert.ok(el);
  React.act(() => (el as HTMLElement).click());
  await settle();
};
const button = (text: string) =>
  [...document.querySelectorAll<HTMLElement>("button")].find((el) => el.textContent === text);

type Answer = (args: unknown[]) => unknown[] | Error;
let calls: Array<[string, ...unknown[]]> = [];
let unmount = () => {};
afterEach(() => unmount());

/** Shows the card. A list is the values of a stream or session, or one result; an error refuses the call. */
async function mount(answers: Record<string, Answer>, reason?: string) {
  calls = [];
  const streams = ["git/watchRepositories", "pullRequests/watchLinks", "worktrees/watchSetup", "git/run"];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({});
    const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
    calls.push([name, ...args]);
    const values = answers[name]?.(args) ?? [];
    if (values instanceof Error)
      return Response.json(
        { code: reason ? "disconnected" : "refused", message: values.message, reason },
        { status: 409 },
      );
    if (!streams.includes(name)) return Response.json({ result: values[0] ?? null });
    const lines = values.map((value) => ({ type: "value", value }));
    const text = [{ type: "session", id: "s" }, ...lines].map((line) => `${JSON.stringify(line)}\n`);
    return new Response(
      new ReadableStream({
        start(controller) {
          const rows = name === "git/run" ? text : text.slice(1);
          controller.enqueue(new TextEncoder().encode(rows.join("")));
          // A watch stays open; an action ends.
          if (name === "git/run") controller.close();
        },
      }),
    );
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <EngineGitCard chatId="c1" />
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
  };
  await settle();
  return host;
}

const STATUS = {
  isRepository: true,
  hasRemote: true,
  branch: "main",
  isDefaultBranch: true,
  files: [
    { path: "a.txt", added: 1, removed: 0 },
    { path: "b.txt", added: 2, removed: 1 },
  ],
  remote: { hasUpstream: true, ahead: 0, behind: 0, aheadOfDefault: 0, pullRequest: null },
};
const only = (status: object) => ({ path: "", submodule: false, status });
const text = (step: "commit_push_pr" | "commit" | "push") => engineMsg(`local_engine.git.${step}`);
const of = (name: string) => calls.filter(([each]) => each === name);

void test("a commit asks first, and sends the chosen files and the branch that it named", async () => {
  const host = await mount({
    "git/watchRepositories": () => [[only(STATUS)]],
    "git/run": () => [
      { type: "phase", phase: "commit" },
      { type: "done", branch: "topic", commit: "abc", pushed: true, pullRequest: { url: "https://example.test/pull/7", number: 7, created: true } },
    ],
  });
  await click(button(text("commit_push_pr")));
  assert.equal(of("git/run").length, 0);
  const dialog = document.querySelector("[role=dialog]")!;
  await click(dialog.querySelector('[aria-label="b.txt"]'));
  await click([...dialog.querySelectorAll("button")].find((el) => el.textContent === text("commit_push_pr")));
  assert.deepEqual(of("git/run"), [
    ["git/run", { chatId: "c1", action: "commit_push_pr", expectedBranch: "main", newBranch: true, files: ["a.txt"] }],
  ]);
  assert.equal(document.querySelector("[role=dialog]"), null);
  assert.equal(host.querySelector("a")?.getAttribute("href"), "https://example.test/pull/7");
});

void test("a failed push shows the reason, and the default branch asks first", async () => {
  const host = await mount({
    "git/watchRepositories": () => [[only({ ...STATUS, files: [], remote: { ...STATUS.remote, ahead: 1 } })]],
    "git/run": () => [{ type: "failed", phase: "push", message: "The remote said no." }],
  });
  await click(button(text("push")));
  assert.equal(of("git/run").length, 0);
  const dialog = document.querySelector("[role=dialog]")!;
  await click([...dialog.querySelectorAll("button")].find((el) => el.textContent === text("push")));
  assert.deepEqual(of("git/run"), [["git/run", { chatId: "c1", action: "push", expectedBranch: "main" }]]);
  assert.equal(host.querySelector("[role=alert]")?.textContent, "The remote said no.");
});

void test("linked pull requests can be followed and unlinked, and a refusal shows", async () => {
  const link = { repository: "o/r", number: 7, url: "https://example.test/pull/7", title: "T", state: "open", isDraft: false, branch: "b", watching: false };
  const host = await mount({
    "git/watchRepositories": () => [[only({ ...STATUS, files: [] })]],
    "pullRequests/watchLinks": () => [[link]],
    "pullRequests/unlink": () => new Error("Not now."),
  });
  await click(host.querySelector("[role=switch]"));
  assert.deepEqual(of("pullRequests/setWatching"), [["pullRequests/setWatching", "c1", link.url, true]]);
  await click(host.querySelector("li button:not([role=switch])"));
  assert.deepEqual(of("pullRequests/unlink"), [["pullRequests/unlink", "c1", link.url]]);
  assert.equal(host.querySelector("[role=alert]")?.textContent, "Not now.");
});

void test("shows a worktree that is not ready, and nothing without an engine", async () => {
  const host = await mount({ "worktrees/watchSetup": () => [{ phase: "failed", error: "No space." }] });
  assert.match(host.querySelector("[role=alert]")?.textContent ?? "", /No space\./);
  unmount();
  const off = await mount({ "git/watchRepositories": () => new Error("off") }, "off");
  assert.equal(off.textContent, "");
});

void test("a failed load says so, and the retry reads the repositories again", async () => {
  let broken = true;
  const host = await mount({
    "git/watchRepositories": () => (broken ? new Error("gone") : [[only(STATUS)]]),
  });
  assert.match(host.textContent ?? "", new RegExp(msg("nested_commit.failed_load")));
  broken = false;
  await click(host.querySelector(`[aria-label="${msg("nested_commit.retry")}"]`));
  assert.ok(button(text("commit_push_pr")));
});

void test("a commit goes to the chosen repository, and a submodule sends the user to the main one", async () => {
  const kit = {
    path: "libs/kit",
    submodule: true,
    status: { ...STATUS, isDefaultBranch: false, branch: null, files: [{ path: "k.ts", added: 1, removed: 0 }] },
  };
  const host = await mount({
    "git/watchRepositories": () => [[only(STATUS), kit]],
    "git/run": () => [{ type: "done", branch: null, commit: "abc", pushed: false, pullRequest: null }],
  });
  // Two repositories have changes, so no action is offered before the choice.
  assert.equal(button(text("commit_push_pr")), undefined);
  const picker = host.querySelector(`[aria-label="${msg("nested_commit.choose")}"]`)!;
  React.act(() => void picker.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
  await settle();
  const rows = [...document.querySelectorAll("[role=menuitem]")];
  assert.equal(rows.length, 2);
  assert.match(rows[1]!.textContent ?? "", new RegExp(`libs/kit.*${msg("nested_commit.submodule")}`));
  await click(rows[1]);
  await click(button(text("commit")));
  const dialog = document.querySelector("[role=dialog]")!;
  assert.match(dialog.textContent ?? "", /libs\/kit/);
  assert.ok(dialog.textContent?.includes(msg("nested_commit.no_branch_help")));
  await click([...dialog.querySelectorAll("button")].find((el) => el.textContent === text("commit")));
  assert.deepEqual(of("git/run"), [["git/run", { chatId: "c1", repository: "libs/kit", action: "commit" }]]);
  await click(button(msg("nested_commit.go_main")));
  assert.ok(button(text("commit_push_pr")));
  assert.equal(button(msg("nested_commit.go_main")), undefined);
});
