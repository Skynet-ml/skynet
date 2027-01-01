/*
 * Mounts the worktree choice, the delete question and the return of a failed message in jsdom.
 * worktree-chats.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { PAIRED_ENV } from "@/shared/lib/__fixtures__/paired-fetch";

import type { ChatWorkspace } from "../lib/chat-workspace";
import type { WorktreeSetup } from "../lib/worktrees";
import type { WorktreeChoice } from "./WorktreeControls";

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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");


const { setKeyRules } = await import("@/shared/lib/key-rules");
const { createRoot } = await import("react-dom/client");
const { WorktreeControls } = await import("./WorktreeControls");
const { useWorktreeQuestion } = await import("../hooks/use-worktree-question");
const { useWorktreeError } = await import("../hooks/use-worktree-error");
const { settledWorkspace, useWorktreeSetup } = await import("../hooks/use-worktree-setup");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { WorktreeSettings } = await import("@/features/settings/components/WorktreeSettings");

const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { StorageCategoryDrawer } = await import("@/features/storage/components/StorageCategoryDrawer");

after(() => dom.window.close());
dom.window.Element.prototype.scrollIntoView = () => undefined;

(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { localMode: true };

type Answer = { status?: number; body: unknown };
let answers: (method: string, url: string, body: unknown) => Answer = () => ({ status: 404, body: {} });
const calls: Array<{ method: string; url: string; body: unknown }> = [];
/** The project's own rules. Null: the engine does not answer. */
let project: { rules: { startFromRemote?: boolean; envMode?: string }; own: string[] } | null = null;
/** The other answers of the engine. A method without one never answers. */
let engine: Record<string, (...args: never[]) => unknown> = {};
const engineCalls: Array<{ call: string; args: unknown[] }> = [];
/** The open watches of the page. A call sends a value to the page. */
const watches: Array<{ method: string; args: unknown[]; send: (value: unknown) => void }> = [];
/** True while the engine refuses the watch of a branch, because it is off. */
let branchOff = false;
/** The engine's answer about pull requests. */
let pulls: ((method: string, args: unknown[]) => Answer) | null = null;
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = String(input instanceof Request ? input.url : input);
  if (url.endsWith("/local/engine/status")) return Response.json(project || pulls ? { state: "ready", on: true } : { state: "off" });
  if (project && url.endsWith("/projectRules/get")) return Response.json({ result: project });
  const call = /\/local\/engine\/(?:v1\/)?(.+)$/.exec(url)?.[1];
  if (project && branchOff && call === "git/watchBranch")
    return Response.json({ code: "disconnected", reason: "off" }, { status: 503 });
  if (project && call === "git/watchBranch") {
    const { args } = JSON.parse(String(init!.body)) as { args: unknown[] };
    return new Response(
      new ReadableStream({
        start(controller) {
          const send = (value: unknown) =>
            controller.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`));
          watches.push({ method: call, args, send });
        },
      }),
    );
  }
  if (project && call && engine[call]) {
    const { args } = JSON.parse(String(init!.body)) as { args: never[] };
    engineCalls.push({ call, args });
    const answer = await engine[call](...args);
    return answer instanceof Response ? answer : Response.json({ result: answer });
  }
  if (pulls && url.includes("/pullRequests/")) {
    const { args } = JSON.parse(String(init?.body)) as { args: unknown[] };
    const { status = 200, body } = pulls(url.split("/").at(-1)!, args);
    return Response.json(body, { status });
  }
  // The sidebar follows the local engine's chat list; this test has no engine.
  if (url.includes("/local/engine/")) return new Promise(() => {});
  const method = init?.method ?? "GET";
  const sent: unknown = init?.body ? JSON.parse(String(init.body)) : undefined;
  calls.push({ method, url, body: sent });
  const { status = 200, body } = answers(method, url, sent);
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}) as typeof fetch;

const PROJECT: ChatWorkspace = { provider: "local", repository: null, path: "/p/app" };
const SETUP: WorktreeSetup = {
  options: {
    git: true,
    current_branch: "main",
    default_base: "main",
    branches: [
      { name: "main", remote: false, current: true, default: true, worktree_path: null },
      { name: "dev", remote: false, current: false, default: false, worktree_path: null },
    ],
  },
  settings: { default_env_mode: "local", start_from_origin: false, worktrees_directory: "" },
  project: { default_env_mode: null, setup_command: null },
};

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 20)));
const button = (text: string) =>
  [...document.body.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent?.includes(text));
const press = async (text: string) => {
  const found = button(text);
  assert.ok(found, `no button "${text}"`);
  await React.act(async () => found.click());
  await settle();
};

async function render(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  await settle();
  return {
    container,
    rerender: (next: React.ReactNode) => React.act(async () => root.render(next)),
    unmount: async () => {
      await React.act(async () => root.unmount());
      container.remove();
    },
  };
}

function Choice({ sent, ...rest }: { sent: ChatWorkspace[] } & Partial<WorktreeChoice> & { start?: ChatWorkspace }) {
  const { start, ...choice } = rest;
  const [value, setValue] = React.useState<ChatWorkspace>(start ?? { ...PROJECT, envMode: "local" });
  return (
    <WorktreeControls
      setup={SETUP}
      previous={null}
      started={false}
      onRefresh={() => {}}
      {...choice}
      value={value}
      onChange={(next) => {
        sent.push(next);
        setValue(next);
      }}
    />
  );
}

void test("the user picks a new worktree and its base branch", async () => {
  const sent: ChatWorkspace[] = [];
  const view = await render(<Choice sent={sent} />);
  try {
    await press("Current checkout");
    await press("New worktree");
    assert.equal(sent.at(-1)?.envMode, "worktree");
    assert.equal(sent.at(-1)?.worktreeBase, "main");
    await press("main");
    await press("dev");
    assert.equal(sent.at(-1)?.worktreeBase, "dev");
  } finally {
    await view.unmount();
  }
});

const PULL = {
  number: 42, title: "Fix the cart", url: "https://github.com/acme/app/pull/42",
  baseBranch: "main", headBranch: "fix/cart", state: "open",
};
const type = async (input: HTMLInputElement, text: string) => {
  const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  await React.act(async () => {
    set.call(input, text);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
};
const pause = () => React.act(async () => new Promise((done) => setTimeout(done, 520)));

void test("the user checks out a pull request from its number, in the folder or a worktree", async () => {
  const asked: unknown[] = [];
  let worktreePath: string | null = "/w/pull-42";
  let offline = true;
  pulls = (method, args) => {
    asked.push([method, ...args]);
    if (method === "resolve" && args[1] === "7") return { status: 502, body: { detail: "No such pull request" } };
    if (method === "resolve" && args[1] === "8" && offline) return { status: 502, body: { detail: "No network" } };
    return { body: { result: method === "resolve" ? PULL : { branch: "fix/cart", worktreePath, onHead: true } } };
  };
  const sent: ChatWorkspace[] = [];
  const view = await render(<Choice sent={sent} />);
  const field = () => document.querySelector<HTMLInputElement>('[role="dialog"] form input')!;
  try {
    await press("Current checkout");
    await press(msg("agent.worktree.pull.menu"));
    await type(field(), "not a pull request");
    assert.ok(document.body.textContent?.includes(msg("agent.worktree.pull.invalid")));
    await type(field(), "7");
    await pause();
    assert.ok(document.querySelector('[role="alert"]'));
    assert.equal(button(msg("agent.worktree.pull.worktree"))?.disabled, true);
    // A break of the network needs no new text.
    await type(field(), "8");
    await pause();
    assert.ok(document.querySelector('[role="alert"]')?.textContent?.includes("No network"));
    offline = false;
    const again = document.querySelector<HTMLButtonElement>(`[role="alert"] button[aria-label="${msg("agent.changes.retry")}"]`);
    assert.ok(again, "a button that asks again");
    await React.act(async () => again.click());
    await pause();
    assert.equal(document.querySelector('[role="alert"]'), null);
    assert.ok(document.body.textContent?.includes("Fix the cart"));
    await type(field(), "#42");
    await pause();
    assert.ok(document.body.textContent?.includes("Fix the cart"));
    await press(msg("agent.worktree.pull.worktree"));
    assert.deepEqual(asked.at(-1), ["prepare", { folder: "/p/app", reference: PULL.url, workspace: "new-worktree" }]);
    assert.deepEqual(sent.at(-1), {
      ...PROJECT, envMode: "worktree", worktreePath: "/w/pull-42", worktreeBranch: "fix/cart", pullRequest: PULL.url,
    });
    assert.equal(field(), null);

    worktreePath = null;
    await press("Current worktree");
    await press(msg("agent.worktree.pull.menu"));
    await type(field(), PULL.url);
    await pause();
    await press(msg("agent.worktree.pull.here"));
    assert.deepEqual(sent.at(-1), { ...PROJECT, envMode: "local", pullRequest: PULL.url });
    // Another place for the chat is not on the pull request any more.
    await press("Current checkout");
    await press("New worktree");
    assert.equal(sent.at(-1)?.pullRequest, undefined);

    // The branch list offers the same for a pasted link.
    await press("main");
    await type(document.querySelector<HTMLInputElement>("input")!, PULL.url);
    await press(msg("agent.worktree.pull.menu"));
    assert.equal(field().value, PULL.url);
  } finally {
    pulls = null;
    await view.unmount();
  }
});

void test("the user picks the previous worktree", async () => {
  const sent: ChatWorkspace[] = [];
  const view = await render(<Choice sent={sent} previous={{ path: "/w/fix", branch: "fix" }} />);
  try {
    await press("Current checkout");
    await press("fix");
    assert.equal(sent.at(-1)?.worktreePath, "/w/fix");
    // The chosen worktree is now the current place, and a new worktree leaves it.
    assert.equal(view.container.textContent, "Current worktree");
    await press("Current worktree");
    assert.equal(button("Current checkout"), undefined);
    await press("New worktree");
    assert.equal(sent.at(-1)?.worktreePath, undefined);
  } finally {
    await view.unmount();
  }
});

void test("keys open the choice of the place and take the previous worktree, but not in a hidden composer", async () => {
  const sent: ChatWorkspace[] = [];
  const view = await render(<Choice sent={sent} previous={{ path: "/w/fix", branch: "fix" }} />);
  setKeyRules([
    { command: "composer.workspace", key: "alt+w" },
    { command: "composer.previousWorktree", key: "alt+l" },
  ]);
  const key = async (name: string) => {
    const init = { key: name, code: `Key${name.toUpperCase()}`, altKey: true, bubbles: true, cancelable: true };
    const event = new KeyboardEvent("keydown", init);
    await React.act(async () => void document.body.dispatchEvent(event));
    await settle();
    return event.defaultPrevented;
  };
  try {
    view.container.setAttribute("aria-hidden", "true");
    assert.equal(await key("l"), false);
    view.container.removeAttribute("aria-hidden");
    assert.equal(await key("l"), true);
    assert.equal(sent.at(-1)?.worktreePath, "/w/fix");
    assert.equal(await key("w"), true);
    assert.ok(button("New worktree"));
  } finally {
    setKeyRules(null);
    await view.unmount();
  }
});

void test("a message that goes out before the choices load gets the saved default", async () => {
  const saved = { ...SETUP.settings, default_env_mode: "worktree" };
  const server = (failing: Record<string, number>) => (_method: string, url: string): Answer => {
    const route = ["options", "settings", "project"].find((name) => url.includes(`/worktrees/${name}`))!;
    if (failing[route]) return { status: failing[route], body: { detail: "x" } };
    return { body: { options: SETUP.options, settings: saved, project: SETUP.project }[route] };
  };
  answers = server({});
  const full = await settledWorkspace(PROJECT);
  assert.equal(full?.envMode, "worktree");
  assert.equal(full?.worktreeBase, "main");
  answers = server({ options: 422 });
  assert.equal((await settledWorkspace(PROJECT))?.envMode, "worktree");
  answers = server({ settings: 422 });
  await assert.rejects(settledWorkspace(PROJECT));
  // A server without the routes, and a choice of the user, both go out as they are.
  answers = server({ options: 404, settings: 404, project: 404 });
  assert.equal(await settledWorkspace(PROJECT), PROJECT);
  calls.length = 0;
  const chosen: ChatWorkspace = { ...PROJECT, envMode: "local" };
  assert.equal(await settledWorkspace(chosen), chosen);
  assert.equal(calls.length, 0);
});

void test("a project's own start point goes before the general one", async () => {
  answers = (_method, url) => {
    const route = ["options", "settings", "project"].find((name) => url.includes(`/worktrees/${name}`))!;
    return { body: { options: SETUP.options, settings: SETUP.settings, project: SETUP.project }[route] };
  };
  let seen: WorktreeSetup | null = null;
  function Probe() {
    seen = useWorktreeSetup("/p/app").setup;
    return null;
  }
  engine = { "worktrees/newChatMode": () => "local" };
  project = { rules: { startFromRemote: true }, own: ["startFromRemote"] };
  const view = await render(<Probe />);
  await settle();
  try {
    assert.equal(seen!.settings.start_from_origin, true);
    project = { rules: { startFromRemote: true }, own: [] };
    await React.act(async () => void window.dispatchEvent(new Event("skynet:project-rules-changed")));
    await settle();
    assert.equal(seen!.settings.start_from_origin, false);
  } finally {
    project = null;
    engine = {};
    await view.unmount();
  }
});

const savedChoices = (_method: string, url: string): Answer => {
  const route = ["options", "settings", "project"].find((name) => url.includes(`/worktrees/${name}`));
  if (!route) return { body: [] };
  return {
    body: {
      options: SETUP.options,
      settings: SETUP.settings,
      project: { default_env_mode: "local", setup_command: null },
    }[route],
  };
};

void test("the engine says where a new chat starts, and Skynet's own setting counts without it", async () => {
  answers = savedChoices;
  let seen: WorktreeSetup | null = null;
  function Probe() {
    seen = useWorktreeSetup("/p/app").setup;
    return null;
  }
  engine = { "worktrees/newChatMode": () => "worktree" };
  project = { rules: {}, own: [] };
  const view = await render(<Probe />);
  await settle();
  try {
    assert.equal(seen!.settings.default_env_mode, "worktree");
    assert.equal(seen!.project.default_env_mode, null);
    assert.equal((await settledWorkspace(PROJECT))?.envMode, "worktree");
    // A chat must not start in the wrong folder, so an engine that fails stops it.
    engine = { "worktrees/newChatMode": () => Response.json({ code: "failed" }, { status: 502 }) };
    await assert.rejects(settledWorkspace(PROJECT));
    // The choices on the screen stay, and no other mode takes their place.
    await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
    await settle();
    assert.equal(seen!?.settings.default_env_mode, "worktree");
    project = null;
    assert.equal((await settledWorkspace(PROJECT))?.envMode, "local");
  } finally {
    project = null;
    engine = {};
    await view.unmount();
  }
});

void test("a branch that changes outside is read again, and the focus asks for it", async () => {
  answers = savedChoices;
  watches.length = 0;
  engine = { "worktrees/newChatMode": () => "local", "git/refreshBranch": () => null };
  project = { rules: {}, own: [] };
  function Probe() {
    useWorktreeSetup("/p/app");
    return null;
  }
  const view = await render(<Probe />);
  const reads = () => calls.filter(({ url }) => url.includes("/worktrees/options")).length;
  try {
    await settle();
    assert.deepEqual(watches.map(({ method, args }) => [method, args]), [["git/watchBranch", ["/p/app"]]]);
    const before = reads();
    watches[0]!.send({ name: "main" });
    await settle();
    assert.equal(reads(), before);
    watches[0]!.send({ name: "dev" });
    await settle();
    assert.equal(reads(), before + 1);
    engineCalls.length = 0;
    window.dispatchEvent(new Event("focus"));
    document.dispatchEvent(new Event("visibilitychange"));
    await React.act(async () => new Promise((done) => setTimeout(done, 300)));
    assert.deepEqual(
      engineCalls.filter(({ call }) => call === "git/refreshBranch"),
      [{ call: "git/refreshBranch", args: ["/p/app"] }],
    );
  } finally {
    project = null;
    engine = {};
    await view.unmount();
  }
});

void test("the branch is followed again when an engine that was off starts", async () => {
  answers = savedChoices;
  watches.length = 0;
  engine = { "worktrees/newChatMode": () => "local" };
  project = { rules: {}, own: [] };
  branchOff = true;
  function Probe() {
    useWorktreeSetup("/p/app");
    return null;
  }
  const view = await render(<Probe />);
  const reads = () => calls.filter(({ url }) => url.includes("/worktrees/options")).length;
  const starts = () => React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  try {
    await settle();
    assert.equal(watches.length, 0);
    branchOff = false;
    await starts();
    await settle();
    assert.equal(watches.length, 1);
    await starts();
    await settle();
    assert.equal(watches.length, 1, "a watch that runs stays the only one");
    const before = reads();
    watches[0]!.send({ name: "main" });
    watches[0]!.send({ name: "dev" });
    await settle();
    assert.equal(reads(), before + 1);
  } finally {
    project = null;
    branchOff = false;
    engine = {};
    await view.unmount();
  }
});

/** Pick an option of the select with this title; `at` counts the selects with one title. */
async function pick(title: Parameters<typeof msg>[0], option: string, at = 0) {
  const select = [...document.querySelectorAll<HTMLElement>(`[role="combobox"][aria-label="${msg(title)}"]`)][at];
  assert.ok(select, `a select "${msg(title)}"`);
  await React.act(async () => select.click());
  await settle();
  const found = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find((node) =>
    node.textContent?.includes(option),
  );
  assert.ok(found, `an option "${option}"`);
  await React.act(async () => found.click());
  await settle();
}

void test("the settings keep the place of new chats in the engine, for all projects and for one", async () => {
  const chat = { id: "c1", title: "a", workspace: { repo_provider: "local", repository: null, repo_path: "/p/app" } };
  answers = (method, url) =>
    url.includes("/worktrees/") ? savedChoices(method, url) : { body: [chat] };
  const general = { directory: "", startFromRemote: false, submodules: null, envMode: null as string | null };
  let refuse = false;
  const own = { rules: { envMode: "local" }, own: [] as string[] };
  engine = {
    "worktrees/settings": () => general,
    "worktrees/changeSettings": (patch) => Object.assign(general, patch),
    "projectRules/change": (_folder: string, change: { set?: { envMode: string }; reset?: string[] }) => {
      if (refuse) return Response.json({ code: "failed" }, { status: 502 });
      own.rules.envMode = change.set?.envMode ?? "local";
      own.own = change.set ? ["envMode"] : [];
      return own;
    },
  };
  project = own;
  const view = await render(<WorktreeSettings />);
  await settle();
  try {
    calls.length = 0;
    engineCalls.length = 0;
    await pick("settings.worktrees.default", msg("agent.worktree.new"));
    await pick("settings.worktrees.default", msg("settings.worktrees.submodules.project"));
    await pick("settings.worktrees.default", msg("agent.worktree.new"), 1);
    await pick("settings.worktrees.default", msg("settings.worktrees.project.general"), 1);
    refuse = true;
    await pick("settings.worktrees.default", msg("agent.worktree.new"), 1);
    const selects = document.querySelectorAll(`[aria-label="${msg("settings.worktrees.default")}"]`);
    assert.ok(selects[1]!.textContent?.includes(msg("settings.worktrees.project.general")));
    assert.deepEqual(
      engineCalls.filter(({ call }) => call.includes("change")).map(({ args }) => args),
      [
        [{ envMode: "worktree" }],
        [{ envMode: null }],
        ["/p/app", { set: { envMode: "worktree" } }],
        ["/p/app", { reset: ["envMode"] }],
        ["/p/app", { set: { envMode: "worktree" } }],
      ],
    );
    assert.deepEqual(calls.filter(({ method }) => method === "PUT"), []);
  } finally {
    project = null;
    engine = {};
    await view.unmount();
  }
});

void test("a server or a folder without worktrees shows no choice, and a started chat only a label", async () => {
  const cases: Array<[Partial<WorktreeChoice> & { start?: ChatWorkspace }, string]> = [
    [{ setup: null }, ""],
    [{ setup: { ...SETUP, options: { ...SETUP.options, git: false } } }, ""],
    [{ started: true }, ""],
    [{ started: true, start: { ...PROJECT, envMode: "worktree", worktreePath: "/w/fix" } }, "fix"],
  ];
  for (const [props, text] of cases) {
    const view = await render(<Choice sent={[]} {...props} />);
    assert.equal(view.container.textContent, text);
    assert.equal(view.container.querySelector("button[aria-label]"), null);
    await view.unmount();
  }
});

void test("missing routes give no setup and no settings section", async () => {
  answers = () => ({ status: 404, body: { detail: "Not Found" } });
  let setup: WorktreeSetup | null | undefined;
  function Probe() {
    ({ setup } = useWorktreeSetup("/p/app"));
    return <WorktreeSettings />;
  }
  const view = await render(<Probe />);
  assert.equal(setup, null);
  assert.equal(view.container.textContent, "");
  await view.unmount();
});

void test("settings that cannot be read say so, and Try again reads them", async () => {
  answers = () => ({ status: 500, body: { detail: "raw error" } });
  const view = await render(<WorktreeSettings />);
  try {
    await settle();
    assert.ok(view.container.textContent?.includes(msg("settings.engine.load_failed")), view.container.innerHTML);
    assert.doesNotMatch(view.container.textContent, /raw error/);
    answers = (_method, url) =>
      url.includes("/worktrees/settings") ? { body: SETUP.settings } : { body: [] };
    await React.act(async () =>
      [...view.container.querySelectorAll("button")]
        .find((button) => button.textContent === msg("settings.retry"))!
        .click(),
    );
    await settle();
    assert.ok(view.container.querySelector('[role="switch"]'));
    // A refused save keeps the text that the user wrote.
    answers = (method) => (method === "PUT" ? { status: 500, body: {} } : { body: [] });
    const folder = view.container.querySelector<HTMLInputElement>(
      `input[aria-label="${msg("settings.worktrees.folder")}"]`,
    )!;
    await React.act(async () => {
      folder.focus();
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(folder, "/w/new");
      folder.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await React.act(async () => folder.blur());
    await settle();
    assert.equal(folder.value, "/w/new");
  } finally {
    await view.unmount();
  }
});

void test("the settings save the whole object", async () => {
  answers = (method, url) =>
    url.includes("/worktrees/settings") ? { body: SETUP.settings } : { body: [] };
  const view = await render(<WorktreeSettings />);
  try {
    calls.length = 0;
    await React.act(async () => view.container.querySelector<HTMLButtonElement>('[role="switch"]')!.click());
    await settle();
    const put = calls.find((c) => c.method === "PUT");
    assert.deepEqual(put?.body, { ...SETUP.settings, start_from_origin: true });
  } finally {
    await view.unmount();
  }
});

/** Delete one chat through the question; returns what the server and the chat delete saw. */
async function removal(worktree: Answer, clicks: string[], firstDelete?: Answer) {
  const order: string[] = [];
  let first = firstDelete;
  answers = (method, _url, body) => {
    if (method === "GET") return worktree;
    order.push(`worktree ${(body as { force: boolean }).force}`);
    const answer = first ?? { body: {} };
    first = undefined;
    return answer;
  };
  let removeChat!: ReturnType<typeof useWorktreeQuestion>["removeChat"];
  function Probe() {
    const hook = useWorktreeQuestion();
    removeChat = hook.removeChat;
    return hook.question;
  }
  const view = await render(<Probe />);
  let gone: boolean | undefined;
  await React.act(async () => {
    void removeChat("c1", async () => {
      order.push("chat");
      return true;
    }).then((value) => (gone = value));
  });
  await settle();
  const texts: string[] = [];
  for (const click of clicks) {
    texts.push(document.body.textContent ?? "");
    await press(click);
  }
  assert.equal(gone, true);
  await view.unmount();
  return { order, texts };
}

const TREE = { worktree_path: "/w/fix", branch: "fix", only_chat: true, dirty: false };

void test("a yes deletes the chat and then the clean worktree without force", async () => {
  const { order, texts } = await removal({ body: TREE }, ["Delete worktree"]);
  assert.deepEqual(order, ["chat", "worktree false"]);
  assert.ok(texts[0]?.includes("/w/fix"));
});

void test("a link without the source control permission is not asked about a worktree that it cannot delete", async () => {
  const page = dom.window as unknown as { __APP_ENV__: object };
  const before = page.__APP_ENV__;
  const scopes = PAIRED_ENV.pairedScopes.replace("source-control:write", "");
  page.__APP_ENV__ = { ...before, ...PAIRED_ENV, pairedScopes: scopes };
  try {
    assert.deepEqual((await removal({ body: TREE }, [])).order, ["chat"]);
  } finally {
    page.__APP_ENV__ = before;
  }
});

void test("a link without the source control permission gets no pull request checkout", async () => {
  const page = dom.window as unknown as { __APP_ENV__: object };
  const before = page.__APP_ENV__;
  pulls = () => ({ body: { result: PULL } });
  const offered = async (scopes: string) => {
    page.__APP_ENV__ = { ...before, ...PAIRED_ENV, pairedScopes: scopes };
    const view = await render(<Choice sent={[]} />);
    try {
      await press("Current checkout");
      return Boolean(button(msg("agent.worktree.pull.menu")));
    } finally {
      page.__APP_ENV__ = before;
      await view.unmount();
    }
  };
  assert.equal(await offered(PAIRED_ENV.pairedScopes), true);
  assert.equal(await offered(PAIRED_ENV.pairedScopes.replace("source-control:write", "")), false);
});

void test("Keep worktree still deletes the chat", async () => {
  assert.deepEqual((await removal({ body: TREE }, ["Keep worktree"])).order, ["chat"]);
});

void test("a dirty worktree is named before the forced delete", async () => {
  const clean = await removal({ body: TREE }, ["Delete worktree"]);
  const dirty = await removal({ body: { ...TREE, dirty: true } }, ["Delete worktree"]);
  assert.deepEqual(dirty.order, ["chat", "worktree true"]);
  assert.ok(dirty.texts[0]!.length > clean.texts[0]!.length, "no warning about the changes");
});

void test("a worktree that got changes meanwhile asks once more", async () => {
  const conflict = { status: 409, body: { code: "agent.worktree.dirty", detail: "x" } };
  const { order } = await removal({ body: TREE }, ["Delete worktree", "Delete worktree"], conflict);
  assert.deepEqual(order, ["chat", "worktree false", "worktree true"]);
  const kept = await removal({ body: TREE }, ["Delete worktree", "Keep worktree"], conflict);
  assert.deepEqual(kept.order, ["chat", "worktree false"]);
});

void test("no question for a shared worktree, a normal chat or a server without the route", async () => {
  for (const answer of [{ body: { ...TREE, only_chat: false } }, { body: null }, { status: 404, body: {} }])
    assert.deepEqual((await removal(answer, [])).order, ["chat"]);
});

void test("the storage page asks the same question for one chat and for each of many", async () => {
  const item = (id: string) => ({ id, type: "chat", name: id, bytes: 10 });
  const order: string[] = [];
  answers = (method, url) => {
    if (method === "GET" && url.includes("/worktrees/conversations/c2")) return { body: { ...TREE, only_chat: false } };
    if (method === "GET" && url.includes("/worktrees/conversations/")) return { body: TREE };
    if (method === "GET") return { body: { items: [item("c1"), item("c2"), item("c3")] } };
    order.push(`${method} ${new URL(url, "https://example.test").pathname}`);
    return { body: {} };
  };
  const view = await render(
    <LocaleProvider initialLocale="en">
      <StorageCategoryDrawer category="agent_chats" onClose={() => {}} onChanged={() => {}} />
    </LocaleProvider>,
  );
  const last = async (text: string) => {
    const found = [...document.body.querySelectorAll<HTMLButtonElement>("button")].filter((b) => b.textContent === text).at(-1);
    assert.ok(found, `no button "${text}"`);
    await React.act(async () => found.click());
    await settle();
  };
  try {
    const trash = [...document.body.querySelectorAll<HTMLButtonElement>("button[aria-label]")].filter((b) =>
      b.getAttribute("aria-label")!.startsWith(msg("storage.item.delete")),
    );
    assert.ok(trash.length, "no row delete");
    await React.act(async () => trash[0]!.click());
    await settle();
    await last(msg("storage.delete.confirm"));
    assert.equal(order.length, 0);
    await last("Delete worktree");
    assert.deepEqual(order.map((line) => line.includes("worktrees")), [false, true]);

    order.length = 0;
    for (const box of document.body.querySelectorAll<HTMLElement>('[role="checkbox"]'))
      await React.act(async () => box.click());
    await settle();
    await last(formatMsg("storage.bulk.delete", { n: 2 }));
    await last(msg("storage.delete.confirm"));
    await last("Keep worktree");
    assert.deepEqual(order.map((line) => line.split("/").at(-1)), ["c2", "c3"]);
  } finally {
    await view.unmount();
  }
});

type ErrorArgs = Parameters<typeof useWorktreeError>[0];
const user = (id: number, content: string) => ({ id, role: "user", content }) as ErrorArgs["agent"]["messages"][number];

/** Render the error hook for one chat; `text` holds the composer of each draft. */
async function failedChat(messages: ErrorArgs["agent"]["messages"]) {
  const text: Record<string, string> = {};
  const log: string[] = [];
  let shown: string | null = null;
  const args = (agent: Partial<ErrorArgs["agent"]>, draftId: string): ErrorArgs => ({
    agent: {
      conversationId: "c1",
      sessionKey: "s1",
      messages,
      error: null,
      errorCode: null,
      cutMessages: (_chat, index) => log.push(`cut ${index}`),
      ...agent,
    } as ErrorArgs["agent"],
    busy: false,
    drafts: {
      draftId,
      hasDraft: false,
      patchDraftOf: (id: string, change: (draft: never) => { text: string }) => {
        text[id] = change({ text: text[id] ?? "", modelTags: [], modelParts: [] } as never).text;
      },
    } as unknown as ErrorArgs["drafts"],
    adoptMedia: () => {},
    onNewChat: () => log.push("new"),
  });
  function Probe(props: ErrorArgs) {
    shown = useWorktreeError(props);
    return null;
  }
  const failure = { error: "The worktree is gone.", errorCode: "agent.worktree.missing" };
  const view = await render(<Probe {...args(failure, "d1")} />);
  return { view, text, log, args, Probe, shown: () => shown };
}

void test("a failed first turn moves to a new chat with the message", async () => {
  const chat = await failedChat([user(1, "hello")]);
  assert.deepEqual(chat.log, ["new"]);
  assert.deepEqual(chat.text, {});
  await chat.view.rerender(<chat.Probe {...chat.args({ conversationId: null, sessionKey: "s2", messages: [] }, "d2")} />);
  assert.equal(chat.text.d2, "hello");
  assert.equal(chat.shown(), null);
  await chat.view.unmount();
});

void test("a chat with earlier turns stays, gets its message back and shows the error", async () => {
  const messages = [user(1, "one"), user(2, "two")];
  const chat = await failedChat(messages);
  assert.deepEqual(chat.log, ["cut 1"]);
  assert.equal(chat.text.d1, "two");
  await chat.view.rerender(<chat.Probe {...chat.args({ messages: messages.slice(0, 1) }, "d1")} />);
  assert.equal(chat.shown(), "The worktree is gone.");
  await chat.view.rerender(<chat.Probe {...chat.args({}, "d1")} busy />);
  await chat.view.rerender(<chat.Probe {...chat.args({}, "d1")} />);
  assert.equal(chat.shown(), null);
  await chat.view.unmount();
});
