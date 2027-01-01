/*
 * Mounts the Git button of the chat header in jsdom. header-git-actions.render.test.ts runs this file through jiti
 * inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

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
const { HeaderGitActions, MoveProjectMenu } = await import("./HeaderFolderActions");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { engineMsg } = await import("@/features/local-engine/files");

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
let endRun = (_event: object) => {};
let calls: Array<[string, ...unknown[]]> = [];
let unmount = () => {};
afterEach(() => unmount());

/** Shows the card. A list is the values of a stream or session, or one result; an error refuses the call. */
async function mount(answers: Record<string, Answer>) {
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
        { code: "refused", message: values.message },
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
          // A watch stays open; an action ends when the test says so.
          endRun = (value) => {
            controller.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`));
            controller.close();
          };
        },
      }),
    );
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <HeaderGitActions chatId="c1" onOpenPull={() => true} />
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
  branch: "topic",
  isDefaultBranch: false,
  files: [{ path: "a.txt", added: 1, removed: 0 }],
  remote: { hasUpstream: true, ahead: 0, behind: 0, aheadOfDefault: 0, pullRequest: null },
};
const only = (status: object) => () => [[{ path: "", name: "shop", submodule: false, status }]];
const text = (step: "commit_push_pr" | "commit_push" | "commit" | "pull") => engineMsg(`local_engine.git.${step}`);
const of = (name: string) => calls.filter(([each]) => each === name);
const card = () => document.querySelector<HTMLElement>("[data-slot=popover-content]");

void test("the header button runs the step at once, one at a time, and a failure opens the card", async () => {
  const host = await mount({
    "git/watchRepositories": only(STATUS),
    "git/run": () => [{ type: "phase", phase: "commit" }],
  });
  const main = () => host.querySelector<HTMLButtonElement>("button")!;
  assert.equal(main().textContent, text("commit_push_pr"));
  await click(main());
  assert.deepEqual(of("git/run"), [
    ["git/run", { chatId: "c1", action: "commit_push_pr", expectedBranch: "topic" }],
  ]);
  assert.equal(document.querySelectorAll("[role=dialog]").length, 1, "only the card shows, no question");
  assert.equal(main().disabled, true);
  // The other button closes the card, and the work goes on behind it.
  await click(host.querySelector(`[aria-label="${engineMsg("local_engine.git.more")}"]`));
  assert.equal(card()?.dataset.state, "closed");
  assert.equal(main().disabled, true);
  React.act(() => endRun({ type: "failed", phase: "push", message: "The remote said no." }));
  await settle();
  assert.equal(card()?.dataset.state, "open");
  assert.equal(card()?.querySelector("[role=alert]")?.textContent, "The remote said no.");
  assert.equal(main().disabled, false);
  assert.equal(of("git/run").length, 1);
});

void test("the default branch asks before a push, and the arrow only opens the card", async () => {
  const host = await mount({ "git/watchRepositories": only({ ...STATUS, branch: "main", isDefaultBranch: true }) });
  await click(host.querySelector(`[aria-label="${engineMsg("local_engine.git.more")}"]`));
  assert.ok(card());
  assert.equal(document.querySelectorAll("[role=dialog]").length, 1);
  unmount();
  const again = await mount({ "git/watchRepositories": only({ ...STATUS, branch: "main", isDefaultBranch: true }) });
  await click(again.querySelector("button"));
  assert.equal(of("git/run").length, 0);
  assert.equal(document.querySelectorAll("[role=dialog]").length, 2, "the card and its question");
});

void test("a branch that is behind pulls, and a folder without a branch has no step", async () => {
  const host = await mount({
    "git/watchRepositories": only({ ...STATUS, files: [], remote: { ...STATUS.remote, behind: 2 } }),
  });
  await click(host.querySelector("button"));
  assert.deepEqual(of("git/pull"), [["git/pull", "c1"]]);
  unmount();
  const bare = await mount({ "git/watchRepositories": only({ ...STATUS, branch: null }) });
  assert.equal(bare.querySelectorAll("button").length, 1);
});

void test("a link that only reads cannot run Git or move the chat", async () => {
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  try {
    const host = await mount({ "git/watchRepositories": only(STATUS) });
    assert.equal(host.querySelector("button")!.disabled, true);
    unmount();
    const menu = document.body.appendChild(document.createElement("div"));
    const root = createRoot(menu);
    unmount = () => {
      React.act(() => root.unmount());
      menu.remove();
    };
    const project = { provider: "local" as const, repository: null, path: "/w" };
    React.act(() =>
      root.render(
        <TooltipProvider>
          <MoveProjectMenu chatId="c1" current={project} chats={[]} busy={false} onMoved={() => {}} />
        </TooltipProvider>,
      ),
    );
    await settle();
    assert.equal(menu.querySelector("button")!.disabled, true);
  } finally {
    page.__APP_ENV__ = before;
  }
});
