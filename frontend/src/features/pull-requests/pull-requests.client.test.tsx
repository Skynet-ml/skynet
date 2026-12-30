/*
 * Mounts the pull requests page, one pull request with its guide, and the guide settings on a fake engine in
 * jsdom. pull-requests.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type {
  HostedPull,
  PullReview,
  ReviewGuideSettings,
  ReviewGuideState,
} from "@/features/local-engine/types";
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
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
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
Object.assign(dom.window, {
  __APP_ENV__: { localMode: true },
  __APP_MESSAGES__: buildActiveCatalog("en"),
});

const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { AppRouterContext } =
  await import("next/dist/shared/lib/app-router-context.shared-runtime");
const { ToastContainer } = await import("react-toastify");
const { SearchParamsContext } =
  await import("next/dist/shared/lib/hooks-client-context.shared-runtime");
const { SettingsModalProvider } = await import("@/features/settings");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { ReviewGuidesSetting } = await import("@/features/review-guides");
const { OpenPull, PullRequestsPage } = await import("./index");

after(() => dom.window.close());

const settle = (ms = 40) => React.act(() => new Promise<void>((done) => setTimeout(done, ms)));
const named = (name: string, root: ParentNode = document) =>
  [
    ...root.querySelectorAll<HTMLElement>(
      "button, a, [role^=menuitem], [role=tab], [role=radio], [role=switch]",
    ),
  ].find((el) => (el.getAttribute("aria-label") ?? el.textContent ?? "").trim() === name);
async function click(el: Element | null | undefined) {
  assert.ok(el, "the control shows");
  React.act(() => (el as HTMLElement).click());
  await settle();
}
/** A menu opens on the press, and a tab changes on it. */
async function press(el: Element | null | undefined) {
  assert.ok(el, "the control shows");
  React.act(() => {
    for (const name of ["pointerdown", "mousedown"])
      el.dispatchEvent(new dom.window.MouseEvent(name, { bubbles: true, button: 0 }));
  });
  await settle();
}
const tab = (name: string) =>
  [...document.querySelectorAll("[role=tab]")].find((el) => el.textContent?.startsWith(name));
async function write(name: string, value: string) {
  const el = document.querySelector(`[aria-label="${name}"], [placeholder="${name}"]`);
  assert.ok(el, `the field "${name}" shows`);
  const kind = el.tagName === "TEXTAREA" ? "HTMLTextAreaElement" : "HTMLInputElement";
  React.act(() => {
    Object.getOwnPropertyDescriptor(dom.window[kind].prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  await settle();
  return el;
}
const has = (text: string) => document.body.textContent?.includes(text) ?? false;
const shows = (text: string) => assert.ok(has(text), `shows: ${text}`);
const hides = (text: string) => assert.ok(!has(text), `hides: ${text}`);
const dialog = () => document.querySelector("[role=alertdialog], [role=dialog]");

type Answer = (...args: never[]) => unknown;
class Refusal {
  readonly reason?: string;
  constructor(reason?: string) {
    this.reason = reason;
  }
}
let calls: Array<[string, ...unknown[]]> = [];
const of = (name: string) => calls.filter(([each]) => each === name).map(([, ...args]) => args);
let unmount = () => {};
afterEach(() => unmount());

/** Shows a part of the feature on a fake engine. Give the answers by `group/method`. */
async function mount(node: React.ReactNode, answers: Record<string, Answer>, query = "") {
  calls = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/local/engine/status"))
      return Response.json({ state: "ready", message: null });
    const name = String(input).split("/local/engine/v1/")[1];
    if (!name) return Response.json({});
    const { args } = JSON.parse(String(init?.body)) as { args: never[] };
    calls.push([name, ...args]);
    if (name === "pullReviews/watch") return new Response(new ReadableStream());
    const value = name in answers ? await answers[name]!(...args) : null;
    if (value instanceof Refusal)
      return Response.json(
        { code: value.reason ? "disconnected" : "refused", message: "raw", reason: value.reason },
        { status: 409 },
      );
    return Response.json({ result: value ?? null });
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() =>
    root.render(
      <SessionProvider session={null}>
        <AppRouterContext.Provider value={{ push() {}, replace() {} } as never}>
          <SearchParamsContext.Provider value={new URLSearchParams(query)}>
            <SettingsModalProvider>{node}</SettingsModalProvider>
            <ToastContainer />
          </SearchParamsContext.Provider>
        </AppRouterContext.Provider>
      </SessionProvider>,
    ),
  );
  unmount = () => {
    React.act(() => root.unmount());
    host.remove();
    unmount = () => {};
  };
  await settle();
}

const ADDRESS = { project: "p1", host: "github.com", repository: "acme/shop", number: 7 };
const URL_7 = "https://github.com/acme/shop/pull/7";
const ROW: HostedPull = {
  ...ADDRESS,
  folder: "/work/shop",
  title: "Add the cart",
  url: URL_7,
  author: "sam",
  state: "open",
  isDraft: false,
  headBranch: "cart",
  baseBranch: "main",
  additions: 1,
  deletions: 1,
  updatedAt: "2026-01-02T00:00:00Z",
  mine: true,
  reviewRequested: true,
  review: "none",
  checks: "passing",
  mergeability: "mergeable",
};
const { reviewRequested: _asked, ...PULL } = ROW;
const REVIEW: PullReview = {
  pull: PULL,
  body: "The body",
  head: "c1",
  checks: [],
  events: [],
  behindBy: 0,
  autoMerge: false,
  mergeMethods: ["squash"],
  actions: ["close"],
  verdicts: ["comment", "approve"],
  canMerge: true,
  patch: "diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1,2 +1,2 @@\n one\n-two\n+TWO\n",
  patchCut: false,
  omitted: [],
  viewed: {},
};
const SETTINGS: ReviewGuideSettings = { enabled: false, model: null, instructions: "" };
const TEXT_MODEL = { account: "codex", model: "gpt" };
const base = (more: Record<string, Answer> = {}): Record<string, Answer> => ({
  "pullReviews/list": () => ({ pulls: [ROW], failures: [] }),
  "pullReviews/locate": () => ADDRESS,
  "pullReviews/get": () => REVIEW,
  "reviewGuides/settings": () => SETTINGS,
  "textGeneration/get": () => ({ model: TEXT_MODEL, choices: [] }),
  ...more,
});

void test("the page lists the pull requests and opens one", async () => {
  await mount(<PullRequestsPage />, base());
  shows("Add the cart");
  await click([...document.querySelectorAll("button")].find((el) => el.textContent?.includes("Add the cart")));
  shows("The body");
  assert.deepEqual(of("pullReviews/get")[0], [ADDRESS, false]);
  assert.equal(of("pullReviews/locate").length, 0);
});

void test("a link opens one pull request; the off and failed states say so", async () => {
  await mount(<PullRequestsPage />, base(), `pull=${encodeURIComponent(URL_7)}`);
  shows("The body");
  unmount();
  await mount(<PullRequestsPage />, base({ "pullReviews/list": () => new Refusal("off") }));
  shows(msg("pull_requests.off" as never));
  unmount();
  let failed = true;
  await mount(
    <PullRequestsPage />,
    base({
      "pullReviews/list": () => (failed ? new Refusal() : { pulls: [ROW], failures: [{ where: "x", reason: "raw" }] }),
    }),
  );
  shows(msg("pull_requests.failed"));
  hides("raw");
  failed = false;
  await click(named(msg("pull_requests.retry")));
  shows("Add the cart");
  shows(msg("pull_requests.some_failed" as never));
  hides("raw");
});

void test("beside a chat the engine finds the project; a close waits for the answer of the user", async () => {
  await mount(<OpenPull url={URL_7} chatId="chat-1" />, base());
  assert.deepEqual(of("pullReviews/locate")[0], [URL_7, "chat-1"]);
  const openClose = async () => {
    await press(named(msg("pull_requests.more")));
    await click(named(msg("pull_requests.action_close")));
    assert.ok(dialog());
  };
  await openClose();
  await click(named(msg("pull_requests.cancel"), dialog()!));
  assert.equal(of("pullReviews/run").length, 0);
  await openClose();
  await click(named(msg("pull_requests.action_close"), dialog()!));
  assert.deepEqual(of("pullReviews/run"), [[ADDRESS, { action: "close", head: "c1" }]]);
  assert.deepEqual(of("pullReviews/get").at(-1), [ADDRESS, true]);
});

void test("a merge asks first and gives the commit on screen; a refusal is told", async () => {
  await mount(<OpenPull url={URL_7} />, base({ "pullReviews/merge": () => new Refusal() }));
  await click(named(msg("pull_requests.merge_merge")));
  assert.equal(of("pullReviews/merge").length, 0);
  await click(named(msg("pull_requests.merge_squash"), dialog()!));
  assert.deepEqual(of("pullReviews/merge"), [[ADDRESS, { method: "squash", head: "c1" }]]);
  shows(msg("pull_requests.action_failed" as never));
  hides("raw");
});

void test("a comment that the host refuses stays in the field", async () => {
  let refuse = true;
  await mount(
    <OpenPull url={URL_7} />,
    base({ "pullReviews/comment": () => (refuse ? new Refusal() : null) }),
  );
  await press(tab(msg("pull_requests.activity")));
  const hint = msg("pull_requests.comment_hint");
  const field = (await write(hint, "Looks good")) as HTMLTextAreaElement;
  await click(named(msg("pull_requests.comment")));
  assert.deepEqual(of("pullReviews/comment"), [[ADDRESS, "Looks good"]]);
  assert.equal(field.value, "Looks good");
  refuse = false;
  await click(named(msg("pull_requests.comment")));
  assert.equal(field.value, "");
});

void test("a review sends its line comment, and stays when the host refuses it", async () => {
  let refuse = true;
  await mount(
    <OpenPull url={URL_7} />,
    base({ "pullReviews/submitReview": () => (refuse ? new Refusal() : null) }),
  );
  await press(tab(msg("pull_requests.code")));
  if (!has("TWO")) await click(document.querySelector("section button[aria-expanded=false]"));
  const plus = document.querySelector(
    `[aria-label="${formatMsg("submit.agentic_ide.review.comment_on_line", { line: 2 })}"]`,
  );
  await press(plus);
  await click(plus);
  await write(msg("submit.agentic_ide.review.comment_placeholder"), "Why?");
  await click(named(msg("submit.agentic_ide.review.add_comment")));
  await click(
    [...document.querySelectorAll("button")].find((el) =>
      el.textContent?.startsWith(msg("pull_requests.review")),
    ),
  );
  await click(named(msg("pull_requests.review_submit")));
  const sent = {
    verdict: "comment",
    body: "",
    head: "c1",
    comments: [{ path: "a.ts", body: "Why?", kind: "added", newLine: 2 }],
  };
  assert.deepEqual(of("pullReviews/submitReview"), [[ADDRESS, sent]]);
  shows("Why?");
  refuse = false;
  await click(named(msg("pull_requests.review_submit")));
  assert.equal(of("pullReviews/submitReview").length, 2);
  hides("Why?");
});

void test("without the setting there is no guide", async () => {
  await mount(<OpenPull url={URL_7} />, base());
  assert.equal(tab(msg("pull_requests.guide")), undefined);
  assert.equal(of("reviewGuides/get").length, 0);
});

void test("the user writes a guide, reads it, and a question that cannot open a chat stays", async () => {
  let state: ReviewGuideState = { guide: null, run: null, head: "c1" };
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "reviewGuides/settings": () => ({ ...SETTINGS, enabled: true }),
      "reviewGuides/get": () => state,
      "reviewGuides/write": () => {
        state = { ...state, run: { status: "running", head: "c1", startedAt: "2026-01-02T00:00:00Z" } };
        return null;
      },
      "pullRequests/prepare": () => new Refusal(),
    }),
  );
  await press(tab(msg("pull_requests.guide")));
  shows(msg("review_guides.none"));
  shows("Codex");
  await click(named(msg("review_guides.write")));
  assert.deepEqual(of("reviewGuides/write"), [[ADDRESS]]);
  shows(formatMsg("review_guides.writing", { writer: "Codex" }));
  const stop = {
    title: "The cart keeps its total",
    summary: "The summary",
    attention: null,
    excerpts: [{ path: "a.ts", side: "new" as const, start: 2, end: 2, caption: null }],
    files: [],
    notes: [],
    questions: ["Why upper case?"],
  };
  state = {
    guide: { head: "c1", writtenAt: "2026-01-02T00:01:00Z", model: TEXT_MODEL, stops: [stop] },
    run: null,
    head: "c1",
  };
  // The next read of the running guide comes after 4 seconds.
  await settle(4_300);
  shows("The cart keeps its total");
  await click(named("Why upper case?"));
  assert.deepEqual(of("pullRequests/prepare"), [
    [{ folder: "/work/shop", reference: URL_7, workspace: "new-worktree" }],
  ]);
  shows(msg("pull_requests.chat_failed" as never));
  shows("The cart keeps its total");
});

void test("the settings are off at first, and a refused change goes back", async () => {
  let refuse = false;
  let saved = SETTINGS;
  await mount(
    <ReviewGuidesSetting />,
    base({
      "reviewGuides/settings": () => saved,
      "reviewGuides/changeSettings": ((change: Partial<ReviewGuideSettings>) =>
        refuse ? new Refusal() : (saved = { ...saved, ...change })) as Answer,
      "models/listClis": () => [],
      "providers/list": () => [],
    }),
  );
  const toggle = () => named(msg("review_guides.setting"));
  assert.equal(toggle()?.getAttribute("aria-checked"), "false");
  hides(msg("review_guides.model"));
  await click(toggle());
  assert.deepEqual(of("reviewGuides/changeSettings"), [[{ enabled: true }]]);
  shows(msg("review_guides.model"));
  refuse = true;
  await click(toggle());
  assert.equal(toggle()?.getAttribute("aria-checked"), "true");
  shows(msg("settings.upkeep.save_failed"));
  unmount();
  await mount(<ReviewGuidesSetting />, base({ "reviewGuides/settings": () => new Refusal("off") }));
  assert.equal(toggle(), undefined);
});
