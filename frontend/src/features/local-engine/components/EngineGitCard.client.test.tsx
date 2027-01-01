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
const { EngineGitCard } = await import("./EngineGitCard");
const { EngineLinkedPulls } = await import("./EngineLinkedPulls");
const { engineMsg } = await import("../lib/text");
const { msg } = await import("@/shared/lib/messages");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");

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
async function mount(
  answers: Record<string, Answer>,
  reason?: string,
  onOpenPull?: (url: string) => boolean,
) {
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
        <EngineGitCard chatId="c1" onOpenPull={onOpenPull} />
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
const only = (status: object) => ({ path: "", name: "shop", submodule: false, status });
const text = (step: "commit_push_pr" | "commit_push" | "commit" | "push" | "pull" | "create_pr" | "publish") => engineMsg(`local_engine.git.${step}`);
const of = (name: string) => calls.filter(([each]) => each === name);

void test("a commit asks first, and sends the chosen files and the branch that it named", async () => {
  const host = await mount({
    "git/watchRepositories": () => [[only(STATUS)]],
    "git/run": () => [
      { type: "phase", phase: "commit" },
      { type: "done", branch: "topic", commit: "abc", pushed: true, pullRequest: { url: "https://example.test/pull/7", number: 7, created: true } },
    ],
  });
  await click(button(text("commit_push")));
  assert.equal(of("git/run").length, 0);
  const dialog = document.querySelector("[role=dialog]")!;
  await click(dialog.querySelector('[aria-label="b.txt"]'));
  await click([...dialog.querySelectorAll("button")].find((el) => el.textContent === text("commit_push")));
  assert.deepEqual(of("git/run"), [
    ["git/run", { chatId: "c1", action: "commit_push", expectedBranch: "main", newBranch: true, files: ["a.txt"] }],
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

void test("a linked pull request opens beside the chat, unless Settings or a key says no", async () => {
  const link = { repository: "o/r", number: 7, url: "https://github.com/o/r/pull/7", title: "T", state: "open", isDraft: false, branch: "b", watching: false };
  const opened: string[] = [];
  const host = await mount(
    {
      "git/watchRepositories": () => [[only({ ...STATUS, files: [] })]],
      "pullRequests/watchLinks": () => [[link]],
    },
    undefined,
    (url) => opened.push(url) > 0,
  );
  /** Click the link. True when the app took the click, so the browser does not follow it. */
  const taken = (keys: MouseEventInit = {}) => {
    const event = new dom.window.MouseEvent("click", { bubbles: true, cancelable: true, ...keys });
    React.act(() => void host.querySelector(`a[href="${link.url}"]`)!.dispatchEvent(event));
    return event.defaultPrevented;
  };
  assert.equal(taken(), true);
  assert.equal(taken({ altKey: true }), false);
  setDevicePrefs({ pullLinksInApp: false });
  try {
    assert.equal(taken(), false);
  } finally {
    setDevicePrefs({ pullLinksInApp: true });
  }
  assert.deepEqual(opened, [link.url]);
});

const LINK = {
  repository: "o/r", number: 7, url: "https://github.com/o/r/pull/7", title: "Seven", state: "open", isDraft: false,
  branch: "b", watching: false, checks: "failing", review: "changes-requested", author: "mona", additions: 4, deletions: 2,
  current: true, blockedRank: 0, readyRank: 1, stack: "a", depth: 0, stackSize: 2,
};

void test("the Git card shows the checks of a linked pull request that is open", async () => {
  const host = await mount({
    "git/watchRepositories": () => [[only({ ...STATUS, files: [] })]],
    "pullRequests/watchLinks": () => [[LINK, { ...LINK, number: 6, url: `${LINK.url}6`, state: "merged", checks: "passing" }]],
  });
  assert.ok(host.textContent?.includes(msg("pull_requests.checks_failing")));
  assert.ok(!host.textContent?.includes(msg("pull_requests.checks_passing")));
  assert.ok(!host.textContent?.includes("mona"));
});

void test("the full list says more about each pull request, and keeps the order that the user chose", async () => {
  const three = { ...LINK, number: 3, url: "https://github.com/o/r/pull/3", title: "Three", blockedRank: 1, readyRank: 0, stack: "b", stackSize: null };
  const layer = { ...LINK, number: 9, url: "https://github.com/o/r/pull/9", title: "Nine", blockedRank: 4, readyRank: 4, depth: 1, stackSize: null };
  await mount({ "pullRequests/watchLinks": () => [[LINK, layer, three]] });
  const list = async () => {
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    React.act(() => root.render(<EngineLinkedPulls full chatId="c1" onOpen={() => true} />));
    await settle();
    return {
      text: host.textContent ?? "",
      titles: [...host.querySelectorAll("li a")].map((a) => /Seven|Nine|Three/.exec(a.textContent ?? "")?.[0]),
      sort: host.querySelector("[role=combobox]")?.textContent,
      end() {
        React.act(() => root.unmount());
        host.remove();
      },
    };
  };
  try {
    const first = await list();
    assert.deepEqual(first.titles, ["Seven", "Nine", "Three"]);
    assert.ok(first.text.includes("Stack of 2 pull requests"));
    for (const part of [msg("pull_requests.checks_failing"), msg("pull_requests.review_changes-requested"), "mona", "+4 −2"])
      assert.ok(first.text.includes(part), part);
    first.end();
    for (const [sort, titles] of [["ready", ["Three", "Seven", "Nine"]], ["blocked", ["Seven", "Nine", "Three"]], ["number", ["Three", "Seven", "Nine"]]] as const) {
      localStorage.setItem("chatPullsSort", sort);
      const again = await list();
      assert.deepEqual(again.titles, titles, sort);
      again.end();
    }
  } finally {
    localStorage.removeItem("chatPullsSort");
  }
});

void test("a chat without a linked pull request says so in the full list", async () => {
  await mount({ "pullRequests/watchLinks": () => [[]] });
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() => root.render(<EngineLinkedPulls full chatId="c1" onOpen={() => true} />));
  await settle();
  assert.ok(host.textContent?.includes(msg("pull_requests.none_linked" as never)));
  React.act(() => root.unmount());
  host.remove();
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
  assert.ok(button(text("commit_push")));
});

void test("a commit goes to the chosen repository, and a submodule sends the user to the main one", async () => {
  const kit = {
    path: "libs/kit",
    name: "kit",
    submodule: true,
    status: { ...STATUS, isDefaultBranch: false, branch: null, files: [{ path: "k.ts", added: 1, removed: 0 }] },
  };
  const host = await mount({
    "git/watchRepositories": () => [[only(STATUS), kit]],
    "git/run": () => [{ type: "done", branch: null, commit: "abc", pushed: false, pullRequest: null }],
  });
  // Two repositories have changes, so no action is offered before the choice.
  assert.equal(button(text("commit_push")), undefined);
  const picker = host.querySelector(`[aria-label="${msg("nested_commit.choose")}"]`)!;
  React.act(() => void picker.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
  await settle();
  const rows = [...document.querySelectorAll("[role=menuitem]")];
  assert.equal(rows.length, 2);
  assert.match(rows[0]!.textContent ?? "", new RegExp(`shop.*${msg("nested_commit.main")}`));
  assert.match(rows[1]!.textContent ?? "", new RegExp(`libs/kit.*${msg("nested_commit.submodule")}`));
  await click(rows[1]);
  await click(button(text("commit")));
  const dialog = document.querySelector("[role=dialog]")!;
  assert.match(dialog.textContent ?? "", /libs\/kit/);
  assert.ok(dialog.textContent?.includes(msg("nested_commit.no_branch_help")));
  await click([...dialog.querySelectorAll("button")].find((el) => el.textContent === text("commit")));
  assert.deepEqual(of("git/run"), [["git/run", { chatId: "c1", repository: "libs/kit", action: "commit" }]]);
  await click(button(msg("nested_commit.go_main")));
  assert.ok(button(text("commit_push")));
  assert.equal(button(msg("nested_commit.go_main")), undefined);
});

const openMenu = async (el: Element | null | undefined) => {
  assert.ok(el);
  React.act(() => void el.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
  await settle();
};
const clean = { ...STATUS, isDefaultBranch: false, branch: "topic", files: [] };

void test("a nested repository pulls and makes its own pull request", async () => {
  const nested = (path: string, remote: object) => ({
    path,
    name: path,
    submodule: false,
    status: { ...clean, remote: { ...STATUS.remote, ...remote } },
  });
  const host = await mount({
    "git/watchRepositories": () => [
      [only(clean), nested("kit", { behind: 2 }), nested("web", { aheadOfDefault: 1 })],
    ],
    "git/run": () => [{ type: "done", branch: "topic", commit: null, pushed: false, pullRequest: null }],
  });
  const pick = async (from: string, to: string) => {
    await openMenu(host.querySelector(`[aria-label="${msg("nested_commit.repository_is", { name: from })}"]`));
    await click([...document.querySelectorAll("[role=menuitem]")].find((el) => el.textContent?.startsWith(to)));
  };
  // Nothing to commit or push anywhere, so the main repository shows, with its own name.
  assert.match(host.textContent ?? "", new RegExp(msg("nested_commit.nothing")));
  await pick("shop", "kit");
  await click(button(text("pull")));
  assert.deepEqual(of("git/pull"), [["git/pull", "c1", "kit"]]);
  await pick("kit", "web");
  await click(button(text("create_pr")));
  assert.deepEqual(of("git/run"), [
    ["git/run", { chatId: "c1", repository: "web", action: "create_pr", expectedBranch: "topic" }],
  ]);
});

void test("a commit that had nothing to save says so", async () => {
  await mount({
    "git/watchRepositories": () => [[only({ ...STATUS, isDefaultBranch: false, branch: "topic" })]],
    "git/run": () => [{ type: "done", branch: "topic", commit: null, pushed: false, pullRequest: null }],
  });
  await click(button(text("commit_push_pr")));
  const dialog = document.querySelector("[role=dialog]")!;
  await click([...dialog.querySelectorAll("button")].find((el) => el.textContent === text("commit_push_pr")));
  assert.match(document.body.textContent ?? "", new RegExp(msg("nested_commit.nothing")));
  assert.ok(!document.body.textContent?.includes(engineMsg("local_engine.git.done")));
});

const LOCAL = { ...clean, hasRemote: false, remote: null };
const HOSTS = [
  { kind: "gitlab", label: "GitLab", offered: true, available: false, version: null, signedIn: null, accounts: [] },
  { kind: "github", label: "GitHub", offered: true, available: true, version: "2", signedIn: true, accounts: [{ host: "github.com", account: "ada", active: true }] },
];

void test("a repository without a remote gets one on the signed-in service", async () => {
  let refuse = true;
  const host = await mount({
    "git/watchRepositories": () => [[only(LOCAL)]],
    "sourceControl/discover": () => [{ tools: [], hosts: HOSTS }],
    "sourceControl/publishHost": () => ["github.com"],
    "sourceControl/publish": () =>
      refuse
        ? new Error("The name is taken.")
        : [{ url: "https://example.test/ada/shop", branch: "topic", remote: "origin", pushed: false }],
  });
  await click(button(text("publish")));
  const dialog = () => document.querySelector("[role=dialog]")!;
  assert.equal(dialog().querySelector("input")?.value, "ada/shop");
  assert.deepEqual(of("sourceControl/publishHost"), [["sourceControl/publishHost", "c1", "github"]]);
  assert.ok(
    dialog().textContent?.includes(engineMsg("local_engine.publish.host", { host: "github.com" })),
  );
  assert.equal(of("sourceControl/publish").length, 0);
  const submit = () => dialog().querySelector("button[type=submit]");
  await click(submit());
  assert.match(dialog().querySelector("[role=alert]")?.textContent ?? "", /The name is taken\./);
  refuse = false;
  await click(submit());
  // Private is the choice until the user says public.
  assert.deepEqual(of("sourceControl/publish").at(-1), [
    "sourceControl/publish",
    "c1",
    { kind: "github", name: "ada/shop", visibility: "private", host: "github.com" },
  ]);
  assert.equal(dialog().querySelector("a")?.getAttribute("href"), "https://example.test/ada/shop");
  assert.ok(dialog().textContent?.includes(engineMsg("local_engine.publish.not_pushed")));
  await click([...dialog().querySelectorAll("button")].find((el) => el.textContent === engineMsg("local_engine.publish.close")));
  assert.equal(document.querySelector("[role=dialog]"), null);
  assert.ok(host.isConnected);
});

void test("without a ready service there is nothing to publish to, and a new look finds one", async () => {
  let hosts = [HOSTS[0]!];
  await mount({
    "git/watchRepositories": () => [[only(LOCAL)]],
    "sourceControl/discover": () => [{ tools: [], hosts }],
  });
  await click(button(text("publish")));
  const dialog = document.querySelector("[role=dialog]")!;
  assert.ok(dialog.textContent?.includes(engineMsg("local_engine.publish.none_ready")));
  assert.equal(dialog.querySelector("[type=submit]"), null);
  hosts = HOSTS;
  await click(dialog.querySelector(`[aria-label="${engineMsg("local_engine.publish.retry")}"]`));
  assert.ok(dialog.querySelector("[type=submit]"));
});

void test("a service that is off in Settings is not offered, also when it is ready", async () => {
  await mount({
    "git/watchRepositories": () => [[only(LOCAL)]],
    "sourceControl/discover": () => [
      { tools: [], hosts: [HOSTS[0]!, { ...HOSTS[1]!, offered: false }] },
    ],
  });
  await click(button(text("publish")));
  const dialog = document.querySelector("[role=dialog]")!;
  assert.ok(dialog.textContent?.includes(engineMsg("local_engine.publish.none_ready")));
  assert.equal(dialog.querySelector("[type=submit]"), null);
});

void test("the address field shows which pull request it names before the link, and never an older answer", async () => {
  const seven = "https://github.com/o/r/pull/7";
  const eight = "https://github.com/o/r/pull/8";
  await mount({ "pullRequests/watchLinks": () => [[]] });
  const engine = globalThis.fetch;
  const answers = new Map<string, (answer: Response) => void>();
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    if (!String(input).endsWith("/pullReviews/summary")) return engine(input, init);
    const { args } = JSON.parse(String(init?.body)) as { args: string[] };
    calls.push(["pullReviews/summary", ...args]);
    return new Promise<Response>((done) => answers.set(args[0]!, done));
  }) as typeof fetch;
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  React.act(() => root.render(<EngineLinkedPulls adding chatId="c1" />));
  await settle();
  const type = async (value: string) => {
    const input = host.querySelector("input")!;
    React.act(() => {
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
    await settle(400);
  };
  const answer = async (url: string, number: number, title: string, state: string) => {
    answers.get(url)!(Response.json({ result: { repository: "o/r", number, title, state } }));
    await settle();
  };
  await type("https://github.com/o/r");
  assert.equal(of("pullReviews/summary").length, 0, "no pull request, no question");
  await type(`${seven}/files?w=1`);
  await type(eight);
  assert.deepEqual(of("pullReviews/summary"), [["pullReviews/summary", seven, "c1"], ["pullReviews/summary", eight, "c1"]]);
  await answer(eight, 8, "Eight", "draft");
  await answer(seven, 7, "Seven", "open");
  const shown = host.querySelector("[role=status]")!.textContent!;
  assert.match(shown, /o\/r#8 Eight/);
  assert.ok(shown.includes(engineMsg("local_engine.pulls.draft")));
  assert.doesNotMatch(host.textContent!, /Seven/);
  assert.equal(of("pullRequests/link").length, 0);
  await type("https://github.com/o/r/pull/9");
  answers.get("https://github.com/o/r/pull/9")!(Response.json({ code: "not_found", message: "raw words" }, { status: 404 }));
  await settle();
  assert.equal(host.querySelector("[role=status]")!.textContent, "");
  assert.ok(![...host.querySelectorAll("button")].at(-1)!.disabled, "the user can still link it");
  React.act(() => root.unmount());
  host.remove();
});

void test("a link that only reads shows the Git state and the links, and changes neither", async () => {
  const page = dom.window as unknown as { __APP_ENV__?: unknown };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = READ_ONLY_ENV;
  try {
    const host = await mount({
      "git/watchRepositories": () => [[only(STATUS)]],
      "pullRequests/watchLinks": () => [[LINK]],
    });
    assert.match(host.textContent ?? "", /Seven/);
    const more = host.querySelector(`[aria-label="${engineMsg("local_engine.git.more")}"]`);
    const writes = [...host.querySelectorAll<HTMLButtonElement>("button")].filter(
      (el) =>
        el.getAttribute("role") === "switch" ||
        el.textContent === text("commit_push_pr") ||
        el.textContent === text("commit_push") ||
        el.getAttribute("aria-label")?.startsWith(msg("local_engine.pulls.unlink", { number: 7 } as never).split("7")[0]!),
    );
    assert.ok(writes.length >= 3, `${writes.length} ${host.innerHTML}`);
    assert.deepEqual(writes.filter((el) => !el.disabled).map((el) => el.outerHTML), []);
    await openMenu(more);
    const items = [...document.querySelectorAll("[role=menuitem]")];
    assert.ok(items.length > 0);
    assert.equal(items.every((el) => el.getAttribute("aria-disabled") === "true"), true);
  } finally {
    page.__APP_ENV__ = before;
  }
});
