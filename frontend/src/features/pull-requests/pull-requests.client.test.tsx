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
  PullArtifact,
  PullReview,
  PullStack,
  ReviewGuideSettings,
  ReviewGuideState,
} from "@/features/local-engine/types";
import { READ_ONLY_ENV } from "@/shared/lib/__fixtures__/paired-fetch";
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
  // The copy button animates its icon.
  SVGElement: dom.window.SVGElement,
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

const { setKeyRules } = await import("@/shared/lib/key-rules");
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
const { pullDetail } = await import("./lib/map");
const { useReviewDrafts } = await import("./lib/drafts");
const { startPullChat } = await import("./lib/start-chat");
const { LOCAL_OWNER, saveLinkedDraft, storedDraft } = await import("@/features/agent-panel");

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
  labels: [{ name: "bug", color: "#d73a4a" }],
  stack: null,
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
  patchMissing: false,
  omitted: [],
  omittedReadable: false,
  viewed: {},
  reactions: null,
  reviewers: [],
  can: {
    edit: false,
    labels: false,
    reviewers: false,
    searchReviewers: false,
    artifacts: false,
    stack: false,
    mergeStack: false,
    rebaseStack: false,
    autoMergeStack: false,
  },
  queue: null,
  queueRemoval: null,
};
const SETTINGS: ReviewGuideSettings = { enabled: false, model: null, instructions: "" };
const TEXT_MODEL = { account: "codex", model: "gpt" };
const base = (more: Record<string, Answer> = {}): Record<string, Answer> => ({
  "pullReviews/list": () => ({ pulls: [ROW], failures: [] }),
  "pullReviews/locate": () => ADDRESS,
  "pullReviews/get": () => REVIEW,
  "pullReviews/chats": () => [],
  "pullReviews/filterOptions": () => ({ labels: [], authors: [], more: false }),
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

void test("without its lines a pull request still shows, and a later answer without them keeps the ones on screen", async () => {
  let missing = true;
  const answer = () => (missing ? { ...REVIEW, patch: "", patchMissing: true } : REVIEW);
  await mount(<OpenPull url={URL_7} />, base({ "pullReviews/get": answer, "pullReviews/comment": () => null }));
  shows("The body");
  await press(tab(msg("pull_requests.code")));
  shows(msg("pull_requests.diff_failed"));
  hides(msg("pull_requests.no_files"));
  missing = false;
  await click(named(msg("pull_requests.retry")));
  shows("a.ts");
  missing = true;
  await press(tab(msg("pull_requests.activity")));
  await write(msg("pull_requests.comment_hint"), "Looks good");
  await click(named(msg("pull_requests.comment")));
  await press(tab(msg("pull_requests.code")));
  shows("a.ts");
  hides(msg("pull_requests.diff_failed"));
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

const note = (id: string, text: string) => ({ id, path: "a.ts", line: 2, text });
let waiting: ReturnType<typeof useReviewDrafts>;
/** Reads and writes the comments that wait, as the other open view of the pull request does. */
function OtherView() {
  waiting = useReviewDrafts(URL_7);
  return null;
}
const held = () => {
  let release = (_value: unknown) => {};
  const answer = new Promise<unknown>((done) => (release = done));
  return { answer, release };
};

void test("a comment written while the review goes out stays", async () => {
  const { answer, release } = held();
  await mount(
    <>
      <OpenPull url={URL_7} />
      <OtherView />
    </>,
    base({ "pullReviews/submitReview": () => answer }),
  );
  React.act(() => waiting[1]([note("n1", "Sent")]));
  await click(
    [...document.querySelectorAll("button")].find((el) =>
      el.textContent?.startsWith(msg("pull_requests.review")),
    ),
  );
  await click(named(msg("pull_requests.review_submit")));
  React.act(() => waiting[1]([...waiting[0], note("n2", "Later")]));
  release(null);
  await settle();
  assert.deepEqual(waiting[0].map(({ id }) => id), ["n2"]);
  React.act(() => waiting[1]([]));
});

void test("a chat does not take the place of a draft written while its worktree is made", async () => {
  const { answer, release } = held();
  await mount(<p />, base({ "pullRequests/prepare": () => answer }));
  const started = startPullChat({ url: URL_7, folder: "/work/shop" }, "The prompt");
  await settle();
  assert.equal(of("pullRequests/prepare").length, 1);
  saveLinkedDraft(LOCAL_OWNER, "My words", localStorage);
  const saved = JSON.stringify({ ...localStorage });
  release({ branch: "cart", worktreePath: null });
  await settle();
  assert.equal(await started, false);
  assert.equal(JSON.stringify({ ...localStorage }), saved);
  shows(msg("pull_requests.draft_waits" as never));
  localStorage.clear();
});

void test("a chat takes the place of only the draft that the user agreed to lose", async () => {
  await mount(<p />, base({ "pullRequests/prepare": () => ({ branch: "cart", worktreePath: null }) }));
  saveLinkedDraft(LOCAL_OWNER, "My words", localStorage);
  const agreed = storedDraft(LOCAL_OWNER, localStorage);
  saveLinkedDraft(LOCAL_OWNER, "My newer words", localStorage);
  const pull = { url: URL_7, folder: "/work/shop" };
  assert.equal(await startPullChat(pull, "The prompt", agreed), false);
  assert.equal(of("pullRequests/prepare").length, 0);
  assert.equal(
    await startPullChat(pull, "The prompt", storedDraft(LOCAL_OWNER, localStorage)),
    true,
  );
  assert.match(JSON.stringify({ ...localStorage }), /The prompt/);
  localStorage.clear();
});

const word = (name: string) => msg(`pull_requests.${name}` as never);
const can = (more: Partial<PullReview["can"]>) => ({ ...REVIEW.can, ...more });

void test("reactions, and the change of an own comment", async () => {
  let refuse = true;
  const comment = {
    kind: "comment" as const,
    id: "n1",
    author: "tester",
    body: "Old words",
    createdAt: "2026-01-02T00:00:00Z",
    reactions: [],
    editAs: "issue-comment" as const,
  };
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/get": () => ({
        ...REVIEW,
        reactions: [{ content: "heart", count: 2, people: ["sam"], mine: false }],
        events: [comment, { ...comment, id: "n2", author: "sam", body: "Theirs", editAs: null }],
      }),
      "pullReviews/editComment": () => (refuse ? new Refusal() : null),
    }),
  );
  await click(document.querySelector("button[aria-pressed=false][aria-label$=', 2']"));
  assert.deepEqual(of("pullReviews/react"), [[ADDRESS, { content: "heart", on: true }]]);
  await press(tab(msg("pull_requests.activity")));
  const pencils = document.querySelectorAll(`[aria-label="${word("edit_comment")}"]`);
  assert.equal(pencils.length, 1);
  await click(pencils[0]);
  const field = [...document.querySelectorAll("textarea")].find((el) => el.value === "Old words");
  assert.ok(field);
  await click(named(msg("issues.save")));
  assert.deepEqual(of("pullReviews/editComment"), [
    [ADDRESS, { id: "n1", as: "issue-comment" }, "Old words"],
  ]);
  assert.ok(field.isConnected, "the text stays after a refusal");
  refuse = false;
  await click(named(msg("issues.save")));
  assert.ok(!field.isConnected);
});

void test("the title, the labels and the reviewers change", async () => {
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/get": () => ({
        ...REVIEW,
        reviewers: ["sam"],
        can: can({ edit: true, labels: true, reviewers: true, searchReviewers: true }),
      }),
      "pullReviews/labels": () => ({
        labels: [
          { name: "bug", color: "#d73a4a", applied: true },
          { name: "docs", color: null, applied: false },
        ],
        more: true,
      }),
      "pullReviews/reviewers": () => ({
        reviewers: [{ id: "u2", kind: "user", name: "kim", requested: false }],
        more: false,
      }),
    }),
  );
  await click(named(msg("issues.edit")));
  await click(named(msg("issues.save")));
  assert.deepEqual(of("pullReviews/edit"), [], "nothing changed");
  assert.equal(named(msg("issues.save")), undefined, "the form closes");
  await click(named(msg("issues.edit")));
  await write(msg("issues.name"), "Add the big cart");
  await click(named(msg("issues.save")));
  assert.deepEqual(of("pullReviews/edit"), [[ADDRESS, { title: "Add the big cart" }]]);
  const box = (name: string) =>
    [...document.querySelectorAll("[role=checkbox]")].find((el) => el.textContent === name);
  await click(named(msg("issues.change_labels")));
  assert.equal(box("bug")?.getAttribute("aria-checked"), "true");
  shows(word("pick_more"));
  await click(box("docs"));
  assert.deepEqual(of("pullReviews/setLabel"), [[ADDRESS, "docs", true]]);
  await click(named(word("change_reviewers")));
  await click(box("kim"));
  assert.deepEqual(of("pullReviews/requestReviewer"), [[ADDRESS, { id: "u2", kind: "user" }, true]]);
  await write(word("search_people"), "ki");
  await settle(300);
  assert.deepEqual(of("pullReviews/reviewers").at(-1), [ADDRESS, "ki"]);
});

void test("a stack merges as one, and the project keeps the chosen method", async () => {
  const layer = { isDraft: false, state: "open" as const };
  const stack: PullStack = {
    number: 3,
    url: "https://github.com/acme/shop/stacks/3",
    base: "main",
    layers: [
      { ...layer, number: 6, title: "The base part", headBranch: "part", head: "c0" },
      { ...layer, number: 7, title: "Add the cart", headBranch: "cart", head: "c1" },
    ],
  };
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/get": () => ({
        ...REVIEW,
        mergeMethods: ["squash", "rebase"],
        can: can({ stack: true, mergeStack: true, rebaseStack: true }),
      }),
      "pullReviews/stack": () => stack,
      "sourceControl/mergeMethod": () => ({ general: "rebase", own: null }),
    }),
  );
  shows("The base part");
  await click(named(msg("pull_requests.merge_merge")));
  assert.ok(dialog()?.textContent?.includes("The base part"));
  await click(named(msg("pull_requests.merge_rebase"), dialog()!));
  await click(named(word("merge_keep")));
  // The choice of the method has the same words as the button that merges.
  await click(
    [...dialog()!.querySelectorAll("button:not([role=radio])")]
      .filter((el) => el.textContent?.trim() === msg("pull_requests.merge_rebase"))
      .at(-1),
  );
  assert.deepEqual(of("pullReviews/runStack"), [
    [ADDRESS, { action: "merge", method: "rebase", stack: { number: 3, layers: stack.layers } }],
  ]);
  assert.equal(of("pullReviews/merge").length, 0);
  // The same method as the general one is no choice of the project.
  assert.deepEqual(of("sourceControl/setMergeMethod"), [[{ project: "p1", method: null }]]);
});

void test("a stack merges only when each part up to this one can merge", () => {
  const layer = { title: "Part", isDraft: false, headBranch: "part", state: "open" as const };
  const lower = { ...layer, number: 6, head: "c0" };
  const own = { ...layer, number: 7, head: "c1" };
  const review: PullReview = { ...REVIEW, can: can({ stack: true, mergeStack: true }) };
  const merges = (layers: PullStack["layers"], more: Partial<PullReview> = {}) =>
    pullDetail({ ...review, ...more }, [], 0, false, { number: 3, url: "", base: "main", layers }).canMerge;
  assert.equal(merges([lower, own]), true);
  assert.equal(merges([{ ...lower, state: "merged", head: null }, own]), true);
  assert.equal(merges([own, { ...lower, isDraft: true }]), true, "a part above does not count");
  assert.equal(merges([{ ...lower, isDraft: true }, own]), false);
  assert.equal(merges([{ ...lower, state: "closed" }, own]), false);
  assert.equal(merges([{ ...lower, head: null }, own]), false);
  assert.equal(merges([lower, { ...own, state: "merged" }]), false);
  assert.equal(merges([lower]), false);
  assert.equal(merges([lower, own], { queue: { state: "queued", position: 2 } }), false);
});

void test("the merge queue shows, and the pull request leaves it", async () => {
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/get": () => ({
        ...REVIEW,
        actions: ["disable-auto-merge"],
        queue: { state: "queued", position: 2 },
      }),
    }),
  );
  shows(`${word("queue_queued")} (#2)`);
  await press(named(msg("pull_requests.more")));
  await click(named(word("action_leave-queue")));
  assert.deepEqual(of("pullReviews/run"), [[ADDRESS, { action: "disable-auto-merge", head: "c1" }]]);
});

void test("an artifact shows its source first, and runs only in a closed frame", async () => {
  let failed = true;
  const item: PullArtifact = { number: 4, name: "Report", author: "ci", markdown: null, htmlAt: "t1" };
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/get": () => ({ ...REVIEW, can: can({ artifacts: true }) }),
      "pullReviews/artifacts": (_pull: never, { html }: { html?: unknown }) =>
        failed
          ? new Refusal()
          : {
              items: [item],
              more: false,
              html: html ? { source: "<b>raw</b>", preview: "<b>safe</b>" } : null,
            },
    }),
  );
  await press(tab(word("artifacts")));
  shows(word("artifacts_failed"));
  failed = false;
  await click(named(msg("pull_requests.retry")));
  await click([...document.querySelectorAll("button")].find((el) => el.textContent?.includes("Report")));
  assert.deepEqual(of("pullReviews/artifacts").at(-1), [
    ADDRESS,
    { page: 1, head: "c1", html: { number: 4, at: "t1" } },
  ]);
  shows("<b>raw</b>");
  assert.equal(document.querySelector("iframe"), null);
  await click(named(word("artifact_preview")));
  const frame = document.querySelector("iframe");
  assert.equal(frame?.getAttribute("sandbox"), "allow-scripts");
  assert.equal(frame?.getAttribute("srcdoc"), "<b>safe</b>");
});

void test("a saved view brings back the filters, also after a new start", async () => {
  localStorage.clear();
  const other = { ...ROW, number: 8, url: URL_7.replace("7", "8"), title: "Plain", labels: [] };
  const answers = base({ "pullReviews/list": () => ({ pulls: [ROW, other], failures: [] }) });
  await mount(<PullRequestsPage />, answers);
  shows("Plain");
  await press(named(msg("pull_requests.filter")));
  await click(named("bug"));
  hides("Plain");
  await press(named(msg("pull_requests.filter")));
  await press(named(word("views")));
  await click(named(word("view_new")));
  await write(word("view_name"), "Bugs");
  await click(named(msg("issues.save")));
  unmount();
  await mount(<PullRequestsPage />, answers);
  shows("Plain");
  await press(named(word("views")));
  await click(named("Bugs"));
  hides("Plain");
  shows("Add the cart");
  localStorage.clear();
});

void test("without the setting there is no guide", async () => {
  await mount(<OpenPull url={URL_7} />, base());
  assert.equal(tab(msg("pull_requests.guide")), undefined);
  assert.equal(of("reviewGuides/get").length, 0);
});

void test("a guide whose model cannot load says so, and Try again loads it", async () => {
  let refused = true;
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "reviewGuides/settings": () => ({ ...SETTINGS, enabled: true }),
      "reviewGuides/get": () => ({ guide: null, run: null, head: "c1" }),
      "textGeneration/get": () => (refused ? new Refusal() : { model: TEXT_MODEL, choices: [] }),
    }),
  );
  await press(tab(msg("pull_requests.guide")));
  shows(msg("review_guides.load_failed"));
  refused = false;
  await click(named(msg("review_guides.retry")));
  shows(msg("review_guides.none"));
});

void test("an older answer about a guide does not replace a newer one", async () => {
  const none: ReviewGuideState = { guide: null, run: null, head: "c1" };
  const running: ReviewGuideState = {
    ...none,
    run: { status: "running", head: "c1", startedAt: "2026-01-02T00:00:00Z" },
  };
  const answers: Array<(state: ReviewGuideState) => void> = [];
  let first = true;
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "reviewGuides/settings": () => ({ ...SETTINGS, enabled: true }),
      "reviewGuides/get": () => (first ? none : new Promise((done) => answers.push(done))),
    }),
  );
  await press(tab(msg("pull_requests.guide")));
  first = false;
  await click(named(msg("review_guides.write")));
  await click(named(msg("review_guides.write")));
  assert.equal(answers.length, 2);
  const writing = formatMsg("review_guides.writing", { writer: "Codex" });
  answers[1]!(running);
  await settle();
  shows(writing);
  answers[0]!(none);
  await settle();
  shows(writing);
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

void test("a comment written while its chat opens stays", async () => {
  const { answer, release } = held();
  const stop = {
    title: "The cart keeps its total",
    summary: "The summary",
    attention: null,
    excerpts: [{ path: "a.ts", side: "new" as const, start: 2, end: 2, caption: null }],
    files: [],
    notes: [],
    questions: [],
  };
  const guide = { head: "c1", writtenAt: "2026-01-02T00:02:00Z", model: TEXT_MODEL, stops: [stop] };
  await mount(
    <>
      <OpenPull url={URL_7} />
      <OtherView />
    </>,
    base({
      "reviewGuides/settings": () => ({ ...SETTINGS, enabled: true }),
      "reviewGuides/get": () => ({ guide, run: null, head: "c1" }),
      "pullRequests/prepare": () => answer,
    }),
  );
  await press(tab(msg("pull_requests.guide")));
  React.act(() => waiting[1]([note("n1", "Asked")]));
  await click(named(msg("review_guides.ask_lines")));
  React.act(() => waiting[1]([...waiting[0], note("n2", "Later")]));
  release({ branch: "cart", worktreePath: null });
  await settle();
  assert.deepEqual(waiting[0].map(({ id }) => id), ["n2"]);
  React.act(() => waiting[1]([]));
  localStorage.clear();
});

void test("the settings are off at first, and a refused change goes back", async () => {
  let refuse = false;
  let saved = SETTINGS;
  const guides = () =>
    base({
      "reviewGuides/settings": () => saved,
      "reviewGuides/changeSettings": ((change: Partial<ReviewGuideSettings>) =>
        refuse ? new Refusal() : (saved = { ...saved, ...change })) as Answer,
      "models/listClis": () => [],
      "providers/list": () => [],
    });
  await mount(<ReviewGuidesSetting />, guides());
  const toggle = () => named(msg("review_guides.setting"));
  assert.equal(toggle()?.getAttribute("aria-checked"), "false");
  hides(msg("review_guides.model"));
  await click(toggle());
  assert.deepEqual(of("reviewGuides/changeSettings"), [[{ enabled: true }]]);
  shows(msg("review_guides.model"));
  // Only an own model can go back to the common one.
  assert.equal(named(msg("review_guides.reset")), undefined);
  saved = { ...saved, model: { account: "codex", model: "m" } as never };
  unmount();
  await mount(<ReviewGuidesSetting />, guides());
  await click(named(msg("review_guides.reset")));
  assert.deepEqual(of("reviewGuides/changeSettings"), [[{ model: null }]]);
  assert.equal(named(msg("review_guides.reset")), undefined);
  refuse = true;
  await click(toggle());
  assert.equal(toggle()?.getAttribute("aria-checked"), "true");
  shows(msg("settings.upkeep.save_failed"));
  unmount();
  await mount(<ReviewGuidesSetting />, base({ "reviewGuides/settings": () => new Refusal("off") }));
  assert.equal(toggle(), undefined);
});

void test("the filter offers the authors and labels of the host, and finds an author by name", async () => {
  localStorage.clear();
  const other = { ...ROW, number: 8, url: URL_7.replace("7", "8"), title: "Plain", author: "zoe", labels: [] };
  await mount(
    <PullRequestsPage />,
    base({
      "pullReviews/list": () => ({ pulls: [ROW, other], failures: [] }),
      "pullReviews/filterOptions": ({ kind, query }: { kind: string; query?: string }) =>
        kind === "labels"
          ? { labels: [{ name: "host-only", color: null }], authors: [], more: false }
          : { labels: [], authors: query ? ["quinn"] : ["ada"], more: true },
    }),
  );
  await press(named(msg("pull_requests.filter")));
  assert.ok(named("host-only"));
  assert.ok(named("ada"));
  await click(named("zoe"));
  hides("Add the cart");
  shows("Plain");
  await write(word("search_people"), "qui");
  await settle(320);
  assert.ok(named("quinn"));
  assert.equal(named("ada"), undefined);
  assert.deepEqual(of("pullReviews/filterOptions").at(-1), [{ kind: "authors", query: "qui" }]);
  await click(named("quinn"));
  await write(word("search_people"), "zoe");
  await click(named("zoe"));
  hides("Plain");
  shows(word("no_match"));
});

void test("the authors that did not load say so, and the listed ones stay", async () => {
  await mount(<PullRequestsPage />, base({ "pullReviews/filterOptions": () => new Refusal() }));
  await press(named(msg("pull_requests.filter")));
  shows(word("authors_failed"));
  assert.ok(named(ROW.author));
  hides("raw");
});

void test("a view from before the authors still opens", async () => {
  const choice = { scope: "all", state: "open", sort: "updated", query: "", labels: ["bug"] };
  localStorage.setItem("skynet.pull-requests.views", JSON.stringify([{ id: "v", name: "Old", choice }]));
  await mount(<PullRequestsPage />, base());
  await press(named(word("views")));
  await click(named("Old"));
  shows("Add the cart");
  localStorage.clear();
});

void test("the details show the lines by type and the linked chats, and a failed part can load again", async () => {
  const none = { additions: 0, deletions: 0 };
  let failed = true;
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/breakdown": () => ({
        code: { additions: 41, deletions: 3 }, tests: { additions: 17, deletions: 0 }, mocks: none, generated: none, docs: none,
      }),
      "pullReviews/chats": () =>
        failed ? new Refusal() : [{ id: "c 1", title: "Fix the cart", archived: true }],
    }),
  );
  shows(word("lines_code"));
  shows("41");
  shows(word("lines_tests"));
  hides(word("lines_generated"));
  shows(word("part_failed"));
  hides("raw");
  failed = false;
  await click(named(word("retry")));
  const link = [...document.querySelectorAll("a")].find((el) => el.textContent?.includes("Fix the cart"));
  assert.equal(link?.getAttribute("href"), "/chat?chat=c%201");
  shows(word("chat_archived"));
  unmount();
  await mount(<OpenPull url={URL_7} />, base());
  hides(word("line_types"));
  hides(word("chats"));
});

void test("the number of the pull request copies", async () => {
  const copied: string[] = [];
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: async (value: string) => void copied.push(value) },
  });
  await mount(<OpenPull url={URL_7} />, base());
  await click(named(word("copy_number")));
  assert.deepEqual(copied, ["#7"]);
  assert.ok(named(word("number_copied")));
  setKeyRules([{ command: "pullRequest.copyNumber", key: "alt+k" }]);
  const init = { key: "k", code: "KeyK", altKey: true, bubbles: true, cancelable: true };
  await React.act(async () => void document.body.dispatchEvent(new dom.window.KeyboardEvent("keydown", init)));
  setKeyRules(null);
  assert.deepEqual(copied, ["#7", "#7"]);
});

const openCode = async () => {
  await press(tab(msg("pull_requests.code")));
  if (!document.querySelector("section button[aria-expanded=true]"))
    await click(document.querySelector("section button[aria-expanded=false]"));
};

void test("the unchanged lines of a file open, and a file that changed since says so", async () => {
  const more = Array.from({ length: 30 }, (_, n) => `row ${n}`).join("\n");
  let after = `one\nTWO\n${more}\n`;
  let refuse = true;
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/fileContents": () =>
        refuse ? new Refusal() : { before: `one\ntwo\n${more}\n`, after },
    }),
  );
  await openCode();
  await click(named(word("unchanged_lines")));
  shows(word("unchanged_failed"));
  shows("TWO");
  refuse = false;
  await click(named(word("unchanged_lines")));
  assert.deepEqual(of("pullReviews/fileContents")[1], [ADDRESS, { change: "edited", oldPath: "a.ts", path: "a.ts" }]);
  shows("row 2");
  hides("row 20");
  const fold = [...document.querySelectorAll("section button")].find((el) => /27/.test(el.textContent ?? ""));
  await click(fold);
  shows("row 20");
  await click(named(word("unchanged_lines")));
  hides("row 2");
  after = "other\n";
  await click(named(word("unchanged_lines")));
  shows(word("file_changed"));
  shows("TWO");
});

void test("a large file loads its lines, and they take a line comment", async () => {
  let refuse = true;
  const omitted = [
    { path: "big.ts", additions: 1, deletions: 0 },
    { path: ".env", additions: 1, deletions: 0 },
  ];
  await mount(
    <OpenPull url={URL_7} />,
    base({
      "pullReviews/get": () => ({ ...REVIEW, patch: "", omitted, omittedReadable: true }),
      "pullReviews/omittedPatch": (_pull: never, path: string) =>
        refuse
          ? new Refusal()
          : { patch: `diff --git a/${path} b/${path}\nnew file mode 100644\n--- /dev/null\n+++ b/${path}\n@@ -0,0 +1 @@\n+BIG\n`, patchCut: false },
    }),
  );
  await openCode();
  assert.equal([...document.querySelectorAll("button")].filter((el) => el.textContent === word("load_lines")).length, 1);
  await click(named(word("load_lines")));
  shows(word("lines_failed"));
  refuse = false;
  await click(named(word("retry")));
  shows("BIG");
  assert.deepEqual(of("pullReviews/omittedPatch").at(-1), [ADDRESS, "big.ts"]);
  assert.ok(document.querySelector(`[aria-label="${formatMsg("submit.agentic_ide.review.comment_on_line", { line: 1 })}"]`));
});

/** Keeps what the app scrolls to; jsdom has no layout. */
function scrolled() {
  const seen: Element[] = [];
  dom.window.Element.prototype.scrollIntoView = function (this: Element) {
    seen.push(this);
  };
  return seen;
}
const REMARK = {
  author: "tester",
  createdAt: "2026-01-02T00:00:00Z",
  reactions: null,
  editAs: null,
};
const LATE = 400;

void test("a link to a line opens its file and marks the line", async () => {
  const seen = scrolled();
  const { createHash } = await import("node:crypto");
  const digest = createHash("sha256").update("b.ts").digest("hex");
  const patch = REVIEW.patch + REVIEW.patch.replaceAll("a.ts", "b.ts").replaceAll("two", "four");
  await mount(
    <OpenPull url={URL_7} link={`${URL_7}/files#diff-${digest}R2`} />,
    base({ "pullReviews/get": () => ({ ...REVIEW, patch }) }),
  );
  await settle(LATE);
  assert.equal(tab(msg("pull_requests.code"))?.getAttribute("aria-selected"), "true");
  const marked = [...document.querySelectorAll("[data-picked]")];
  assert.ok(marked.length > 0);
  assert.ok(marked.every((el) => el.closest("section")?.textContent?.includes("b.ts")));
  assert.ok(marked.every((el) => el.textContent?.includes("TWO") || el.textContent?.includes("2")));
  assert.ok(seen.includes(marked[0]!));
});

void test("a link to a comment opens its closed thread and marks it", async () => {
  const seen = scrolled();
  const thread = {
    kind: "thread",
    id: "t1",
    path: "a.ts",
    line: 2,
    resolved: true,
    outdated: false,
    canResolve: false,
    canReply: false,
    createdAt: REMARK.createdAt,
    comments: [
      { ...REMARK, id: "r1", body: "First words", url: `${URL_7}#discussion_r1` },
      { ...REMARK, id: "r2", body: "Second words", url: `${URL_7}#discussion_r2` },
    ],
  };
  await mount(
    <OpenPull url={URL_7} link={`${URL_7}#discussion_r2`} />,
    base({ "pullReviews/get": () => ({ ...REVIEW, events: [thread] }) }),
  );
  await settle(LATE);
  const linked = document.querySelector("[data-linked]");
  assert.match(linked?.textContent ?? "", /Second words/);
  assert.doesNotMatch(linked?.textContent ?? "", /First words/);
  assert.ok(seen.includes(linked!));
  // The same link again goes back from another tab.
  const { showLinkAgain } = await import("./lib/shown-link");
  await openCode();
  assert.equal(document.querySelector("[data-linked]"), null);
  seen.length = 0;
  React.act(() => showLinkAgain(`${URL_7}#discussion_r2`));
  await settle(LATE);
  assert.match(document.querySelector("[data-linked]")?.textContent ?? "", /Second words/);
  assert.equal(seen.length > 0, true);
});

void test("a link to a new comment reads again once; one that is not there is told", async () => {
  scrolled();
  const late = {
    ...REMARK,
    kind: "comment",
    id: "n5",
    body: "New words",
    url: `${URL_7}#issuecomment-5`,
  };
  let reads = 0;
  const answers = base({
    "pullReviews/get": () => ({ ...REVIEW, events: reads++ ? [late] : [] }),
  });
  await mount(<OpenPull url={URL_7} link={`${URL_7}#issuecomment-5`} />, answers);
  await settle(LATE);
  assert.match(document.querySelector("[data-linked]")?.textContent ?? "", /New words/);
  hides(word("linked_missing"));
  unmount();
  reads = 0;
  await mount(<OpenPull url={URL_7} link={`${URL_7}#issuecomment-6`} />, answers);
  await settle(LATE);
  assert.equal(reads, 2);
  shows(word("linked_missing"));
});

void test("a link to a commit shows only its files, and all files come back", async () => {
  scrolled();
  const sha = "d".repeat(40);
  const commit = {
    kind: "commit",
    id: sha,
    author: "tester",
    title: "Change the cart",
    createdAt: REMARK.createdAt,
  };
  let refuse = true;
  await mount(
    <OpenPull url={URL_7} link={`${URL_7}/commits/${sha}`} />,
    base({
      "pullReviews/get": () => ({ ...REVIEW, events: [commit] }),
      "pullReviews/commitPatch": () =>
        refuse
          ? new Refusal()
          : { patch: REVIEW.patch.replaceAll("a.ts", "old.ts"), patchCut: false, omitted: [] },
    }),
  );
  await settle(LATE);
  shows("Change the cart");
  shows(word("commit_failed"));
  refuse = false;
  await click(named(word("retry")));
  assert.deepEqual(of("pullReviews/commitPatch").at(-1), [ADDRESS, sha]);
  shows("old.ts");
  hides("a.ts");
  const line = formatMsg("submit.agentic_ide.review.comment_on_line", { line: 1 });
  assert.ok(!document.querySelector(`[aria-label="${line}"]`));
  await click(named(word("all_commits")));
  shows("a.ts");
  hides("old.ts");
});

void test("the page opens a link to the checks and to a heading of the description", async () => {
  const seen = scrolled();
  const checks = [{ name: "unit", status: "passing", url: null, description: null }];
  const answers = base({
    "pullReviews/get": () => ({
      ...REVIEW,
      checks,
      body: "# Plan\n\nwords\n\n## Next step!\n\n## Next step!",
    }),
  });
  const query = (link: string) => `pull=${encodeURIComponent(link)}`;
  await mount(<PullRequestsPage />, answers, query(`${URL_7}/checks`));
  await settle(LATE);
  shows("unit");
  assert.ok(seen.length > 0);
  unmount();
  seen.length = 0;
  await mount(<PullRequestsPage />, answers, query(`${URL_7}#next-step-1`));
  await settle(LATE);
  const headings = [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")].filter(
    (el) => el.textContent === "Next step!",
  );
  assert.equal(headings.length, 2);
  assert.deepEqual(seen, [headings[1]]);
});

/** Holds the timers of the checks, so a test can run one turn. */
async function withTurns(run: (turn: () => Promise<void>, waits: () => number[]) => Promise<void>) {
  const real = { set: globalThis.setInterval, clear: globalThis.clearInterval };
  const held = new Map<number, { every: number; ask: () => void }>();
  let next = -1;
  globalThis.setInterval = ((ask: () => void, every: number) => {
    if (every !== 45_000 && every !== 60_000) return real.set(ask, every);
    held.set(next, { every, ask });
    return next--;
  }) as never;
  globalThis.clearInterval = ((id: number) => (held.delete(id) ? undefined : real.clear(id))) as never;
  try {
    await run(
      async () => {
        React.act(() => [...held.values()].forEach(({ ask }) => ask()));
        await settle();
      },
      () => [...held.values()].map(({ every }) => every),
    );
  } finally {
    unmount();
    Object.assign(globalThis, { setInterval: real.set, clearInterval: real.clear });
  }
}
const CHECK = { name: "tests", status: "pending", url: null, description: null };
const RUNNING = { ...REVIEW, checks: [CHECK] } as unknown as PullReview;
const reads = () => of("pullReviews/get").length;

void test("the checks of an open pull request change without a new read of it", async () => {
  await withTurns(async (turn, waits) => {
    let answer: object | null = {
      state: "open",
      result: "failing",
      checks: [{ ...CHECK, name: "late-check", status: "failure" }],
    };
    await mount(
      <OpenPull url={URL_7} />,
      base({ "pullReviews/get": () => RUNNING, "pullReviews/checks": () => answer }),
    );
    assert.deepEqual(waits(), [45_000]);
    const before = reads();
    await turn();
    assert.deepEqual(of("pullReviews/checks"), [[ADDRESS]]);
    shows(msg("pull_requests.checks_failing"));
    await click(named(msg("pull_requests.show_checks")));
    shows("late-check");
    assert.equal(reads(), before);
    assert.deepEqual(waits(), [60_000], "nothing runs any more");
    answer = null;
    await turn();
    assert.deepEqual(waits(), [], "a host without this question is not asked again");
  });
});

void test("a closed pane does not ask for the checks, and asks once when it opens", async () => {
  await withTurns(async (_turn, waits) => {
    let show: (shown: boolean) => void = () => {};
    function Pane() {
      const [shown, setShown] = React.useState(true);
      show = setShown;
      return <OpenPull url={URL_7} shown={shown} />;
    }
    const answer = { state: "open", result: "pending", checks: [{ ...CHECK, name: "late-check" }] };
    await mount(<Pane />, base({ "pullReviews/get": () => RUNNING, "pullReviews/checks": () => answer }));
    assert.deepEqual(waits(), [45_000]);
    assert.equal(of("pullReviews/checks").length, 0);
    React.act(() => show(false));
    await settle();
    assert.deepEqual(waits(), []);
    React.act(() => show(true));
    await settle();
    assert.equal(of("pullReviews/checks").length, 1);
    assert.deepEqual(waits(), [45_000]);
    await click(named(msg("pull_requests.show_checks")));
    shows("late-check");
  });
});

void test("a pull request that closed elsewhere is read again, and a late answer changes nothing", async () => {
  await withTurns(async (turn, waits) => {
    let state = "open";
    let done: (value: unknown) => void = () => {};
    await mount(
      <OpenPull url={URL_7} />,
      base({
        "pullReviews/get": () => ({ ...RUNNING, pull: { ...PULL, state } }),
        "pullReviews/checks": () => new Promise((answer) => (done = answer)),
      }),
    );
    await click(named(msg("pull_requests.show_checks")));
    await turn();
    const late = done;
    await press(named(msg("pull_requests.more")));
    await click(named(msg("pull_requests.action_close")));
    await click(named(msg("pull_requests.action_close"), dialog()!));
    late({ state: "open", result: "failing", checks: [{ ...CHECK, name: "late-check" }] });
    await settle();
    hides("late-check");
    shows("tests");
    const before = reads();
    await turn();
    state = "merged";
    done({ state, result: "passing", checks: [] });
    await settle();
    assert.equal(reads(), before + 1);
    assert.deepEqual(waits(), [], "a merged pull request has no turns");
  });
});

void test("a repository without the GitHub App of the user says so", async () => {
  const words = formatMsg("pull_requests.app_not_installed" as never, { owner: "acme" });
  await mount(<OpenPull url={URL_7} />, base({ "sourceControl/appAccess": () => "not-covered" }));
  shows(words);
  assert.deepEqual(of("sourceControl/appAccess")[0], [
    { kind: "github", host: "github.com", repository: "acme/shop" },
  ]);
  for (const access of ["covered", "signed-out"]) {
    unmount();
    await mount(<OpenPull url={URL_7} />, base({ "sourceControl/appAccess": () => access }));
    shows("The body");
    hides(words);
  }
});

/** The controls are on in the app, and off or absent with a pairing link that only reads. */
async function offWhenOnlyReading(show: () => Promise<void>, names: string[]) {
  const on = (name: string) => named(name)?.matches(":enabled") ?? false;
  await show();
  assert.deepEqual(names.filter((name) => !on(name)), [], "on in the app");
  unmount();
  const page = dom.window as unknown as { __APP_ENV__: object };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  try {
    await show();
    assert.deepEqual(names.filter(on), [], "on with a link that only reads");
  } finally {
    unmount();
    page.__APP_ENV__ = before;
  }
}

void test("a link that only reads shows a pull request, and cannot merge or comment", async () => {
  await offWhenOnlyReading(async () => {
    await mount(<OpenPull url={URL_7} />, base());
    shows("The body");
  }, [msg("pull_requests.merge_merge")]);
  const hint = msg("pull_requests.comment_hint");
  const fields: number[] = [];
  await offWhenOnlyReading(async () => {
    await mount(<OpenPull url={URL_7} />, base());
    await press(tab(msg("pull_requests.activity")));
    fields.push(document.querySelectorAll(`[aria-label="${hint}"], [placeholder="${hint}"]`).length);
  }, []);
  assert.deepEqual(fields, [1, 0]);
});
