/*
 * Mounts the hooks for a chat's CLI accounts in jsdom. use-cli-accounts.render.test.ts spawns it
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test as nodeTest } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { CliAccounts } from "../lib/cli-accounts";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
// jsdom matches its whole default stylesheet for each call, which is slow.
// No test here reads a style, so the menu's Radix parts get the element's own one.
dom.window.getComputedStyle = (element) => (element as HTMLElement).style;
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
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  customElements: dom.window.customElements,
  getComputedStyle: dom.window.getComputedStyle,
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
dom.window.matchMedia = matchMedia;
Object.assign(globalThis, { matchMedia });
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");
dom.window.__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };

const { createRoot: createReactRoot } = await import("react-dom/client");
const { turnAccountName, useChatCliAccount, useChatCliAccounts } = await import("./use-cli-accounts");
const { listPickedCli, localAgentModel, ModelNotSentError, noteTurnRefusal, useLocalAgentMenuModels } = await import(
  "./use-local-models"
);
const { tellAccountsChanged } = await import("../lib/cli-accounts");
const { msg } = await import("@/shared/lib/messages");
// The app enters this feature through its index. The deep modules import each other in a circle.
await import("@/features/local-usage");
const { SETUP_POLL_MS, setUpClis } = await import("@/features/local-usage/hooks/use-local-cli-usage");
const { runUpdate } = await import("@/features/local-usage/lib/update-store");
const { useLocalSkills } = await import("./use-local-skills");
const { ComposerModelMenu } = await import("@/shared/ui/agent/composer-model-menu");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { act } = React;

after(() => dom.window.close());

// A test that fails can leave its menu mounted, and then the process does not end.
const roots = new Set<ReturnType<typeof createReactRoot>>();
const createRoot = (container: Element) => {
  const root = createReactRoot(container);
  roots.add(root);
  return root;
};
afterEach(async () => {
  for (const root of roots) await act(async () => root.unmount());
  roots.clear();
  document.body.replaceChildren();
});

// A send that never ends must fail its own test, not hang the run.
const test = (name: string, run: () => Promise<void>) => nodeTest(name, { timeout: 10_000 }, run);
const MOST_LISTS = 50;
let lists = 0;
beforeEach(() => {
  lists = 0;
});

const row = (id: string, isDefault = false) => ({ id, name: id, default: isDefault, paused: false });
const two = { "claude-code": [row("first", true), row("work")], "codex-cli": [row("first", true), row("work")] };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** The answer for `/accounts?chat=<id>`, or with "" for the plain list. */
let answer: (chat: string) => Response | Promise<Response> = () => json({});
/** The query of each model list, with the provider first. */
let modelCalls: string[] = [];
let models: (account: string, only: string) => Promise<Response> = async () => json({ models: [] });
/** The first Claude Code account's sign-in, as Settings > Usage reads it. */
let claudeFolder = "signed_out";
/** The accounts that the project turns on or off. Null: the engine is off. */
let projectAccounts: Record<string, boolean> | null = null;
/** How often the menu cancelled the Antigravity list. */
let cancels = 0;
globalThis.fetch = async (input, init) => {
  const url = new URL(String(input), "http://api.test");
  if (url.pathname === "/local/engine/status" && projectAccounts) return json({ state: "ready", on: true });
  if (url.pathname.endsWith("/projectRules/get"))
    return json({ result: { rules: { accounts: projectAccounts }, own: ["accounts"] } });
  if (url.pathname === "/local/host-cli/accounts") return answer(url.searchParams.get("chat") ?? "");
  if (url.pathname === "/local/host-cli/models") {
    // A send that asks without end leaves no turn for the timeout, so its request gets no answer.
    if (++lists > MOST_LISTS) return new Promise(() => {});
    const account = url.searchParams.get("codex_account") ?? "";
    const only = url.searchParams.get("provider") ?? "";
    const claude = url.searchParams.get("claude_account");
    modelCalls.push(
      [only && `provider=${only}`, account && `codex_account=${account}`, claude && `claude_account=${claude}`]
        .filter(Boolean)
        .join("&"),
    );
    return models(account, only);
  }
  if (url.pathname === "/local/host-cli/antigravity/listing" && init?.method === "DELETE") {
    cancels += 1;
    return new Response(null, { status: 204 });
  }
  if (url.pathname === "/local/cli-usage/claude/login-folder") return json({ status: claudeFolder });
  if (url.pathname === "/local/cli-usage/claude/login") {
    claudeFolder = "signed_in";
    return json({ status: "started", url: "https://example.test/sign-in", seconds_left: 60 });
  }
  if (url.pathname.endsWith("/kiro/update")) return json({ status: "updated", version: "2" });
  if (url.pathname === "/local/skills") {
    const account = url.searchParams.get("claude_account");
    if (account === "broken") return json({}, 500);
    const cli = url.searchParams.get("provider");
    const name = cli ? `${cli}-${url.searchParams.get("account")}-skill` : `${account}-skill`;
    return json({ skills: [{ name, description: url.searchParams.get("folder") }] });
  }
  return json({ detail: "not here" }, 404);
};

const flush = () =>
  act(async () => {
    for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
  });

async function chat(id: string | null, model: string, start: Record<string, string> = {}, folder?: string) {
  type Seen = ReturnType<typeof useChatCliAccounts> & ReturnType<typeof useChatCliAccount>;
  let seen = {} as Seen;
  let picks: Record<string, string> = start;
  let turn: (n: number) => void = () => {};
  function Probe() {
    const [now, setPicks] = React.useState(start);
    const [n, setTurn] = React.useState(0);
    const onPick = React.useCallback(
      (cli: string, account: string) => setPicks((all) => ({ ...all, [cli]: account })),
      [],
    );
    const accounts = useChatCliAccounts({ chat: id, picks: now, turn: n, onPick, folder });
    const one = useChatCliAccount({ accounts, model, picks: now });
    React.useEffect(() => {
      seen = { ...accounts, ...one };
      picks = now;
      turn = setTurn;
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  await flush();
  return {
    seen: () => seen,
    picks: () => picks,
    endTurn: async () => {
      await act(async () => turn(1));
      await flush();
    },
    unmount: () => act(async () => root.unmount()),
  };
}

void test("a list that does not load is an error with a retry, not a guessed account", async () => {
  answer = () => json({ detail: "unreadable" }, 409);
  const m = await chat("c1", "claude-code/opus");
  assert.equal(m.seen().failed, true);
  assert.equal(m.seen().account, null);
  // A chat that moves now does not know its accounts.
  assert.deepEqual(m.seen().carried, {
    "claude-code": "",
    "codex-cli": "",
    antigravity: "",
    "acp:factory-droid": "",
    pi: "",
    opencode: "",
    fx: "",
  });
  answer = () => json({ accounts: two, chat: { "claude-code": "work" } } satisfies CliAccounts);
  await act(async () => m.seen().reload());
  await flush();
  assert.equal(m.seen().failed, false);
  assert.equal(m.seen().account?.current?.id, "work");
  await m.unmount();
});

void test("a chat that the server does not have asks for an account", async () => {
  answer = (id) => (id ? json({ detail: "No chat." }, 404) : json({ accounts: two, chat: {} }));
  const m = await chat("gone", "claude-code/opus");
  assert.equal(m.seen().failed, false);
  assert.equal(m.seen().account?.unreadable, true);
  await m.unmount();
});

void test("a chat that the server loses keeps the account it had", async () => {
  answer = () => json({ accounts: two, chat: { "claude-code": "work" } });
  const m = await chat("c2", "claude-code/opus");
  answer = (id) => (id ? json({ detail: "No chat." }, 404) : json({ accounts: two, chat: {} }));
  await m.endTurn();
  assert.equal(m.seen().account?.current?.id, "work");
  assert.equal(m.seen().carried["claude-code"], "work");
  await m.unmount();
});

void test("an account that is not known needs no question when the CLI has only one", async () => {
  answer = () => json({ accounts: { ...two, "claude-code": [row("first", true)] }, chat: {} });
  const m = await chat(null, "claude-code/opus", { "claude-code": "", "codex-cli": "" });
  assert.deepEqual(m.picks(), { "claude-code": "first", "codex-cli": "" });
  await m.unmount();
});

void test("an account that the project turns off cannot be picked, also in the chat that is on it", async () => {
  answer = () => json({ accounts: two, chat: { "claude-code": "first" } });
  projectAccounts = { claudeAgent: false, codex: true };
  const m = await chat("c3", "claude-code/opus", {}, "/work/app");
  const claude = m.seen().account!.rows.map(({ id, disabled }) => [id, disabled]);
  assert.deepEqual(claude, [["first", true], ["work", false]]);
  assert.equal(m.seen().data?.accounts["codex-cli"]?.some((each) => each.paused), false);
  projectAccounts = { claudeAgent: true };
  await act(async () => void window.dispatchEvent(new Event("skynet:project-rules-changed")));
  await flush();
  assert.equal(m.seen().account!.rows.some((each) => each.disabled), false);
  projectAccounts = null;
  await m.unmount();
});

const cliModel = (value: string) => ({ value, label: value, provider: value.split("/")[0]!, reasoning_efforts: [] });
const codexModel = (account: string) => cliModel(`codex-cli/${account || "default"}-model`);
/** The backend's answer: each CLI, or the one asked for. Antigravity has only its default until it is asked for. */
let antigravityListed = false;
const cliModels = (account: string, only = "") => {
  if (only === "antigravity") antigravityListed = true;
  return [
    cliModel("claude-code/opus"),
    codexModel(account),
    cliModel("antigravity/default"),
    ...(antigravityListed ? [cliModel("antigravity/pro")] : []),
    cliModel("kiro/auto"),
  ].filter((row) => !only || row.provider === only);
};

async function menu(start: string | null = "", pick: string | null = null) {
  let seen = {} as ReturnType<typeof useLocalAgentMenuModels>;
  let setAccount: (accounts: string | null) => void = () => {};
  let setWeb: (web: boolean) => void = () => {};
  function Probe() {
    const [accounts, set] = React.useState(start);
    const [web, setSide] = React.useState(false);
    const now = useLocalAgentMenuModels(pick, web, false, accounts);
    React.useEffect(() => {
      seen = now;
      setAccount = set;
      setWeb = setSide;
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  return {
    shown: () => seen.models?.map((row) => row.value) ?? [],
    now: () => seen,
    capabilities: () => seen.capabilities,
    account: (accounts: string | null) => act(async () => setAccount(accounts)),
    web: (web: boolean) => act(async () => setWeb(web)),
    unmount: () => act(async () => root.unmount()),
  };
}

void test("another account lists only its own CLI, and a late full answer keeps the new account's models", async () => {
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  models = async (account, only) => {
    if (!only) await held;
    return json({ models: cliModels(account, only) });
  };
  modelCalls = [];
  const m = await menu();
  await m.account("codex_account=work");
  await flush();
  assert.deepEqual(modelCalls, ["", "provider=codex-cli&codex_account=work"]);
  // One CLI alone is not a menu: a turn on another CLI would lose its pick.
  assert.deepEqual(m.shown(), []);
  const sent = localAgentModel("kiro/auto");
  release();
  await flush();
  assert.equal(await sent, "kiro/auto");
  const rows = ["claude-code/opus", "codex-cli/work-model", "antigravity/default", "kiro/auto"];
  assert.deepEqual(m.shown(), rows);
  assert.equal(modelCalls.length, 2);
  await m.unmount();
});

void test("another Pi, OpenCode or fx account asks for its own models", async () => {
  models = async (account, only) => json({ models: cliModels(account, only) });
  const m = await menu();
  await flush();
  const seen = globalThis.fetch;
  let asked: string[] = [];
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), "http://api.test");
    if (url.pathname === "/local/host-cli/models") asked.push(url.searchParams.toString());
    return seen(input, init);
  };
  try {
    for (const cli of ["pi", "opencode", "fx"]) {
      await m.account("");
      await flush();
      asked = [];
      await m.account(`${cli}_account=work`);
      await flush();
      assert.deepEqual(asked, [`${cli}_account=work&provider=${cli}`]);
    }
    // Another folder changes only OpenCode's models.
    await m.account("");
    await flush();
    asked = [];
    await m.account("folder=%2Fwork%2Fme%40home");
    await flush();
    assert.deepEqual(asked, ["folder=%2Fwork%2Fme%40home&provider=opencode"]);
  } finally {
    globalThis.fetch = seen;
    await m.unmount();
  }
});

void test("a turn never resolves its pick against the old account's models", async () => {
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  models = async (account, only) => {
    if (only) await held;
    return json({ models: cliModels(account, only) });
  };
  const m = await menu();
  await flush();
  modelCalls = [];
  await m.account("codex_account=work");
  answer = () => json({ accounts: two, chat: {} });
  const sent = localAgentModel("codex-cli/work-model", false, false, { chat: null, picks: { "codex-cli": "work" } });
  await flush();
  release();
  await flush();
  assert.equal(await sent, "codex-cli/work-model");
  assert.deepEqual(modelCalls, ["provider=codex-cli&codex_account=work"]);
  // A failed refresh keeps what is known of that same account.
  models = async (account, only) => (only ? json({}, 500) : json({ models: cliModels(account, only) }));
  await m.account("");
  await flush();
  assert.equal(await localAgentModel("codex-cli/default-model"), "codex-cli/default-model");
  await m.unmount();
});

void test("a change to an account lists only its CLI, and Antigravity's only for a pick", async () => {
  models = async (account, only) => json({ models: cliModels(account, only) });
  const m = await menu();
  await flush();
  modelCalls = [];
  const tell = async (login?: string, usable?: boolean, provider?: string) => {
    await act(async () => tellAccountsChanged(login, usable, provider));
    await flush();
    return modelCalls.splice(0);
  };
  assert.deepEqual(await tell("codex-cli@work", true), ["provider=codex-cli"]);
  assert.deepEqual(await tell("codex", false), ["provider=codex-cli"]);
  assert.deepEqual(await tell(undefined, undefined, "claude-code"), ["provider=claude-code"]);
  assert.deepEqual(await tell("antigravity", false), []);
  assert.deepEqual(await tell(), [""]);
  await m.web(true);
  await m.web(false);
  await act(async () => window.dispatchEvent(new Event("skynet:host-cli-providers-changed")));
  await flush();
  // Each list of all CLIs names no provider, so the backend does not start Antigravity.
  assert.deepEqual(modelCalls.splice(0), ["", ""]);
  assert.ok(!m.shown().includes("antigravity/pro"));

  await act(async () => listPickedCli("codex-cli/default-model"));
  await act(async () => listPickedCli(null));
  assert.deepEqual(modelCalls, []);
  await act(async () => listPickedCli("antigravity/default"));
  await flush();
  assert.deepEqual(modelCalls, ["provider=antigravity"]);
  assert.deepEqual(m.shown(), [
    "claude-code/opus",
    "codex-cli/default-model",
    "antigravity/default",
    "antigravity/pro",
    "kiro/auto",
  ]);
  await m.unmount();
});

void test("a saved Antigravity model stays the chat's model while Antigravity did not list its models", async () => {
  antigravityListed = false;
  models = async (account, only) =>
    json({ models: cliModels(account, only).map((row) => ({ ...row, capabilities: [row.provider] })) });
  const m = await menu("", "antigravity/flash");
  await flush();
  assert.ok(m.shown().includes("antigravity/flash"));
  assert.deepEqual([...(m.capabilities()?.get("antigravity/flash") ?? [])], ["antigravity"]);
  assert.equal(await localAgentModel("antigravity/flash"), "antigravity/flash");
  await act(async () => listPickedCli("antigravity/flash"));
  await flush();
  assert.ok(!m.shown().includes("antigravity/flash"));
  await m.unmount();
});

/** A list that waits for `release` when `held` says so. */
function holdModels(held: (account: string, only: string) => boolean) {
  const waiting = new Map<string, () => void>();
  models = async (account, only) => {
    if (held(account, only)) await new Promise<void>((resolve) => waiting.set(account, resolve));
    return json({ models: cliModels(account, only) });
  };
  return async (account: string) => {
    waiting.get(account)!();
    await flush();
  };
}
const refused = (key: "load_failed" | "not_available") => (error: unknown) =>
  error instanceof ModelNotSentError &&
  (key === "load_failed" ? /Could not load the CLI models/ : /does not have/).test(error.message);

void test("a change of account shows no model of the old account, and a quick send waits and is refused", async () => {
  const release = holdModels((account) => account === "slow");
  const m = await menu("", "codex-cli/default-model");
  await flush();
  assert.equal(m.now().cliList, "ready");
  assert.equal(m.now().refusal, null);
  await m.account("codex_account=slow");
  assert.equal(m.now().cliList, "loading");
  assert.deepEqual(m.shown(), []);
  // The user can send now: the turn waits for the list of its own account.
  assert.equal(m.now().refusal, null);
  const of = { chat: null, picks: { "codex-cli": "slow" } };
  answer = () => json({ accounts: { ...two, "codex-cli": [row("first", true), row("slow")] }, chat: {} });
  const old = assert.rejects(localAgentModel("codex-cli/default-model", false, false, of), refused("not_available"));
  const own = localAgentModel("codex-cli/slow-model", false, false, of);
  await flush();
  await release("slow");
  await old;
  assert.equal(await own, "codex-cli/slow-model");
  assert.equal(m.now().cliList, "ready");
  assert.ok(m.shown().includes("codex-cli/slow-model") && !m.shown().includes("codex-cli/default-model"));
  assert.ok(refused("not_available")(m.now().refusal));
  assert.match(m.now().refusal!.message, /codex-cli\/default-model/);
  await m.unmount();
});

void test("a late answer of the old account never lands in the new account's list", async () => {
  const release = holdModels((account) => account === "late" || account === "new");
  const m = await menu();
  await flush();
  await m.account("codex_account=late");
  await m.account("codex_account=new");
  await release("new");
  assert.ok(m.shown().includes("codex-cli/new-model"));
  await release("late");
  assert.ok(m.shown().includes("codex-cli/new-model") && !m.shown().includes("codex-cli/late-model"));
  await m.account("codex_account=late");
  assert.ok(m.shown().includes("codex-cli/late-model") && !m.shown().includes("codex-cli/new-model"));
  await m.unmount();
});

void test("a list that did not load is an error with a retry, and a send never moves to another CLI", async () => {
  models = async (account, only) =>
    account === "down" ? json({}, 500) : json({ models: cliModels(account, only) });
  const m = await menu("", "codex-cli/default-model");
  await flush();
  await m.account("codex_account=down");
  await flush();
  assert.equal(m.now().cliList, "failed");
  assert.deepEqual(m.shown(), []);
  assert.ok(refused("load_failed")(m.now().refusal));
  const of = { chat: null, picks: { "codex-cli": "down" } };
  answer = () => json({ accounts: { ...two, "codex-cli": [row("first", true), row("down")] }, chat: {} });
  // With no pick too: the menu does not know which CLI comes first.
  for (const pick of ["codex-cli/default-model", null]) {
    modelCalls = [];
    await assert.rejects(localAgentModel(pick, false, false, of), refused("load_failed"));
    assert.deepEqual(modelCalls, ["provider=codex-cli&codex_account=down"]);
  }
  models = async (account, only) => json({ models: cliModels(account, only) });
  await act(async () => m.now().reload!());
  await flush();
  assert.equal(m.now().cliList, "ready");
  assert.ok(m.shown().includes("codex-cli/down-model"));
  await m.unmount();
});

void test("a chat switch shows no model of the last chat until the new chat's accounts load", async () => {
  const chatAccounts: Record<string, string> = { a: "work", b: "first", c: "first" };
  let load = async () => {};
  answer = async (id) => {
    if (id !== "a") await load();
    return id === "c" ? json({ detail: "unreadable" }, 409) : json({ accounts: two, chat: { "codex-cli": chatAccounts[id] } });
  };
  models = async (account, only) => json({ models: cliModels(account, only) });
  let seen = {} as ReturnType<typeof useLocalAgentMenuModels>;
  let open: (id: string) => void = () => {};
  const onPick = () => {};
  const picks = {};
  function Probe() {
    const [id, setId] = React.useState("a");
    const own = useChatCliAccounts({ chat: id, picks, turn: 0, onPick });
    const now = useLocalAgentMenuModels(
      "codex-cli/first-model",
      false,
      false,
      own.listAccounts,
      own.error && !own.data ? own.reload : undefined,
    );
    React.useEffect(() => {
      open = setId;
      seen = now;
    });
    return null;
  }
  const codex = () => seen.models!.filter((r) => r.value.startsWith("codex-cli/")).map((r) => r.value);
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  await flush();
  assert.deepEqual(codex(), ["codex-cli/work-model"]);

  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  load = () => held;
  await act(async () => open("b"));
  assert.equal(seen.cliList, "loading");
  assert.deepEqual(codex(), []);
  // A quick send in chat b waits for b's accounts, not for a's.
  const sent = localAgentModel("codex-cli/first-model", false, false, { chat: "b", picks });
  await flush();
  release();
  await flush();
  assert.equal(await sent, "codex-cli/first-model");
  assert.equal(seen.cliList, "ready");
  assert.deepEqual(codex(), ["codex-cli/first-model"]);

  await act(async () => open("c"));
  await flush();
  assert.equal(seen.cliList, "failed");
  assert.deepEqual(codex(), []);
  await assert.rejects(
    localAgentModel("codex-cli/first-model", false, false, { chat: "c", picks }),
    refused("load_failed"),
  );
  answer = () => json({ accounts: two, chat: { "codex-cli": "first" } });
  await act(async () => seen.reload!());
  await flush();
  assert.equal(seen.cliList, "ready");
  await act(async () => root.unmount());
});

void test("a queued send uses its own chat's account, not the account on screen", async () => {
  models = async (account, only) => json({ models: cliModels(account, only) });
  answer = (id) => json({ accounts: two, chat: id === "other" ? { "codex-cli": "work" } : {} });
  const m = await menu("");
  await flush();
  const send = (pick: string) => localAgentModel(pick, false, false, { chat: "other", picks: {} });
  assert.equal(await send("codex-cli/work-model"), "codex-cli/work-model");
  await assert.rejects(send("codex-cli/default-model"), refused("not_available"));
  assert.ok(m.shown().includes("codex-cli/default-model") && !m.shown().includes("codex-cli/work-model"));
  await m.unmount();
});

void test("picks of Antigravity share one list, which the user can cancel", async () => {
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  models = async (account, only) => {
    if (only === "antigravity") await held;
    return json({ models: cliModels(account, only) });
  };
  const m = await menu("", "antigravity/default");
  await flush();
  modelCalls = [];
  assert.equal(m.now().cancelAntigravity, undefined);
  await act(async () => listPickedCli("antigravity/default"));
  await act(async () => listPickedCli("antigravity/default"));
  // The other CLIs stay usable, and a send does not wait here: the backend joins the running list.
  assert.equal(m.now().cliList, "ready");
  assert.equal(await localAgentModel("antigravity/default"), "antigravity/default");
  assert.deepEqual(modelCalls, ["provider=antigravity"]);
  await act(async () => m.now().cancelAntigravity!());
  await flush();
  assert.equal(cancels, 1);
  release();
  await flush();
  assert.equal(m.now().cancelAntigravity, undefined);
  await m.unmount();
});

/** The hook with the real menu, wired as in GeneralistPanel. */
async function openMenu(account: string, pick = "kiro/auto") {
  let now = {} as ReturnType<typeof useLocalAgentMenuModels>;
  let setAccount: (accounts: string | null) => void = () => {};
  let setWeb: (web: boolean) => void = () => {};
  function Probe() {
    const [accounts, set] = React.useState<string | null>(`codex_account=${account}`);
    const [web, setSide] = React.useState(false);
    const list = useLocalAgentMenuModels(pick, web, false, accounts);
    React.useEffect(() => {
      now = list;
      setAccount = set;
      setWeb = setSide;
    });
    return (
      <TooltipProvider>
        <ComposerModelMenu
          value={pick}
          onChange={() => {}}
          effort={null}
          onEffortChange={() => {}}
          models={list.models}
          allModels={list.allModels}
          side={list.side}
          cliModels={
            list.cliList || list.cancelAntigravity
              ? {
                  state: list.cliList ?? "ready",
                  onRetry: () => list.reload?.(),
                  onCancelAntigravity: list.cancelAntigravity,
                  onRetryAntigravity: list.retryAntigravity,
                }
              : undefined
          }
        />
      </TooltipProvider>
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(<Probe />));
  const buttons = (name: string) =>
    [...document.querySelectorAll('[role="menuitem"]')].filter((el) => el.textContent === name);
  return {
    open: async () => {
      const trigger = container.querySelector("button")!;
      assert.equal(trigger.disabled, false, "the model button works");
      await act(async () => trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
      await flush();
    },
    refusal: () => now.refusal,
    account: (accounts: string | null) => act(async () => setAccount(accounts)),
    web: (web: boolean) => act(async () => setWeb(web)),
    press: async (name: string) => {
      assert.equal(buttons(name).length, 1, `one ${name}`);
      await act(async () => buttons(name)[0]!.dispatchEvent(new MouseEvent("click", { bubbles: true })));
      await flush();
    },
    /** What the user sees of one CLI: its models, the messages, Retry and Cancel, and whether it is signed out. */
    view: (cli: string) => ({
      list: (now.models ?? []).map((r) => r.value).filter((value) => value.startsWith(`${cli}/`)),
      says: [...document.querySelectorAll('[role="menu"] [role="status"]')].map((el) => el.textContent),
      retry: buttons("Try again").length,
      cancel: buttons("Cancel").length,
      signedOut: !!now.signedOut?.some((out) => out.provider === cli),
    }),
    signedOutNames: () => now.signedOut?.map((out) => out.provider_label),
    unmount: async () => {
      await act(async () => root.unmount());
      container.remove();
    },
  };
}

const LOADING = "Loading the CLI models…";
const LOAD_FAILED = "Could not load the CLI models.";
const SIGN_IN = "Antigravity is loading its models. If a browser window opens, sign in there.";
const SIGN_IN_FAILED = "Could not load the Antigravity models.";
const QUIET = { says: [] as string[], retry: 0, cancel: 0, signedOut: false };
type View = typeof QUIET & { list: string[] };
type Menu = Awaited<ReturnType<typeof openMenu>>;

/** The fake backend of one row. Each request waits until the row answers it. */
function backend() {
  const waiting: Array<{ only: string; done: (response: Response) => void }> = [];
  models = (_account, only) => new Promise((done) => waiting.push({ only, done }));
  // The oldest request, or with `nth` -1 the newest one.
  const reply = async (only: string, response: Response, nth = 0) => {
    const request = waiting.filter((one) => one.only === only).at(nth);
    assert.ok(request, `a request for "${only}" waits`);
    waiting.splice(waiting.indexOf(request), 1);
    request.done(response);
    await flush();
  };
  const ok = (rows: string[], more = {}) => json({ models: rows.map(cliModel), signed_out: [], ...more });
  return {
    all: (codex: string) => reply("", ok([codex, "antigravity/default", "kiro/auto"])),
    codex: (...rows: string[]) => reply("codex-cli", ok(rows)),
    antigravity: (...rows: string[]) => reply("antigravity", ok(["antigravity/default", ...rows])),
    ok,
    reply,
    waits: (only: string) => waiting.filter((request) => request.only === only).length,
  };
}
type Backend = ReturnType<typeof backend>;

const tell = async (login: string, usable: boolean) => {
  await act(async () => tellAccountsChanged(login, usable));
  await flush();
};
const pickAntigravity = async () => {
  await act(async () => listPickedCli("antigravity/default"));
  await flush();
};
const signedOut = (cli: string) => ({ signed_out: [{ provider: cli, provider_label: cli }] });
const OLD = "codex-cli/old";
const NEW = "codex-cli/new";
const AGY = "antigravity/default";
const PRO = "antigravity/pro";
const agyRuns = { ...QUIET, list: [AGY], says: [SIGN_IN], cancel: 1 };

const STATES: Array<[state: string, cli: string, steps: (m: Menu, b: Backend) => Promise<void>, seen: View]> = [
  ["loading", "codex-cli", async () => {}, { ...QUIET, list: [], says: [LOADING] }],
  ["loaded", "codex-cli", (_, b) => b.all(NEW), { ...QUIET, list: [NEW] }],
  ["failed", "codex-cli", (_, b) => b.reply("", json({}, 500)), { ...QUIET, list: [], says: [LOAD_FAILED], retry: 1 }],
  [
    "failed, then Retry",
    "codex-cli",
    async (m, b) => {
      await b.reply("", json({}, 500));
      await m.press("Try again");
      await b.all(NEW);
    },
    { ...QUIET, list: [NEW] },
  ],
  [
    "signed out",
    "codex-cli",
    (_, b) => b.reply("", b.ok([AGY, "kiro/auto"], signedOut("codex-cli"))),
    { ...QUIET, list: [], signedOut: true },
  ],
  [
    // Its sign-in runs in Settings, so the menu keeps the list and has nothing to cancel.
    "sign-in running",
    "codex-cli",
    (_, b) => b.all(NEW),
    { ...QUIET, list: [NEW] },
  ],
  [
    "sign-in canceled",
    "codex-cli",
    async (_, b) => {
      await b.all(OLD);
      await tell("codex-cli", false);
      await b.reply("codex-cli", b.ok([], signedOut("codex-cli")));
    },
    { ...QUIET, list: [], signedOut: true },
  ],
  [
    "account changed during a load, new list loads",
    "codex-cli",
    async (_, b) => {
      await tell("codex-cli", true);
      await b.all(OLD);
    },
    { ...QUIET, list: [], says: [LOADING] },
  ],
  [
    "account changed during a load, new list loaded",
    "codex-cli",
    async (_, b) => {
      await tell("codex-cli", true);
      await b.codex(NEW);
      await b.all(OLD);
    },
    { ...QUIET, list: [NEW] },
  ],
  [
    "account changed during a load, new list failed",
    "codex-cli",
    async (_, b) => {
      await tell("codex-cli", true);
      await b.all(OLD);
      await b.reply("codex-cli", json({}, 500));
    },
    { ...QUIET, list: [], says: [LOAD_FAILED], retry: 1 },
  ],
  [
    "account changed during a load, while the chat's accounts were not known",
    "codex-cli",
    async (m, b) => {
      await m.account(null);
      await tell("codex-cli", true);
      await m.account("codex_account=unknown");
      await b.all(OLD);
      await b.codex(NEW);
    },
    { ...QUIET, list: [NEW] },
  ],
  [
    "account changed during a list of every CLI, which fails while the new list loads",
    "codex-cli",
    async (_, b) => {
      await tell("codex-cli", true);
      await b.reply("", json({}, 500));
    },
    { ...QUIET, list: [], says: [LOADING] },
  ],
  [
    "an older list fails while a newer one of the same account loads",
    "codex-cli",
    async (m, b) => {
      await b.all(NEW);
      await m.account("codex_account=older");
      await m.account("codex_account=between");
      await m.account("codex_account=older");
      await b.reply("codex-cli", json({}, 500));
    },
    { ...QUIET, list: [], says: [LOADING] },
  ],
  [
    "a newer list fails while an older one of the same account loads",
    "codex-cli",
    async (m, b) => {
      await b.all(NEW);
      await m.account("codex_account=newer");
      await m.account("codex_account=between-2");
      await m.account("codex_account=newer");
      await b.reply("codex-cli", json({}, 500), -1);
      assert.deepEqual(m.view("codex-cli").says, [LOADING]);
      await b.codex(OLD);
    },
    { ...QUIET, list: [OLD] },
  ],
  ["loaded", "antigravity", async (_, b) => (await b.all(NEW), await pickAntigravity(), b.antigravity(PRO)), { ...QUIET, list: [AGY, PRO] }],
  ["loading, with its sign-in running", "antigravity", async (_, b) => (await b.all(NEW), pickAntigravity()), agyRuns],
  [
    "sign-in running while the other CLIs load",
    "antigravity",
    async (m, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await m.account("codex_account=other-loads");
    },
    { ...agyRuns, list: [], says: [LOADING, SIGN_IN] },
  ],
  [
    "sign-in running while the other CLIs failed",
    "antigravity",
    async (m, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await m.account("codex_account=other-failed");
      await b.reply("codex-cli", json({}, 500));
    },
    { ...agyRuns, list: [], says: [LOAD_FAILED, SIGN_IN], retry: 1 },
  ],
  [
    "sign-in running on the Web side",
    "antigravity",
    async (m, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await m.web(true);
      await m.open();
    },
    // The fake server has no Web models.
    { ...agyRuns, list: [], says: [SIGN_IN, "No matching modelsTry another name or provider."] },
  ],
  ...[json({}, 500), json({ models: [cliModel(AGY)], signed_out: [], failed: true })].map(
    (response): (typeof STATES)[number] => [
      `failed with HTTP ${response.status}`,
      "antigravity",
      async (_, b) => {
        await b.all(NEW);
        await pickAntigravity();
        await b.reply("antigravity", response);
        // Another list neither starts Antigravity nor hides its error.
        await act(async () => window.dispatchEvent(new Event("skynet:host-cli-providers-changed")));
        await b.all(NEW);
        assert.equal(b.waits("antigravity"), 0);
      },
      { ...QUIET, list: [AGY], says: [SIGN_IN_FAILED], retry: 1 },
    ],
  ),
  [
    "failed, and the other CLIs failed too",
    "antigravity",
    async (m, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await b.reply("antigravity", json({}, 500));
      await m.account("codex_account=both-failed");
      await b.reply("codex-cli", json({}, 500));
    },
    { ...QUIET, list: [], says: [LOAD_FAILED, SIGN_IN_FAILED], retry: 2 },
  ],
  [
    "failed, and then the user removed Antigravity from the Mac",
    "antigravity",
    async (_, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await b.reply("antigravity", json({}, 500));
      await act(async () => window.dispatchEvent(new Event("skynet:host-cli-providers-changed")));
      await b.reply("", b.ok([NEW, "kiro/auto"]));
    },
    { ...QUIET, list: [] },
  ],
  [
    "failed, then Retry",
    "antigravity",
    async (m, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await b.reply("antigravity", json({}, 500));
      await m.press("Try again");
      assert.equal(b.waits("antigravity"), 1);
      assert.deepEqual(m.view("antigravity"), agyRuns);
      await b.antigravity(PRO);
    },
    { ...QUIET, list: [AGY, PRO] },
  ],
  [
    "signed out",
    "antigravity",
    async (_, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await b.reply("antigravity", b.ok([AGY], signedOut("antigravity")));
    },
    { ...QUIET, list: [AGY], signedOut: true },
  ],
  [
    "sign-in canceled",
    "antigravity",
    async (m, b) => {
      await b.all(NEW);
      await pickAntigravity();
      const before = cancels;
      await m.press("Cancel");
      assert.equal(cancels, before + 1);
      await b.antigravity();
    },
    { ...QUIET, list: [AGY] },
  ],
  [
    "account changed during a load",
    "antigravity",
    async (_, b) => {
      await b.all(NEW);
      await pickAntigravity();
      await tell("antigravity", false);
      assert.equal(b.waits("antigravity"), 1);
    },
    agyRuns,
  ],
];

for (const [n, [state, cli, steps, seen]] of STATES.entries()) {
  void test(`the menu of ${cli}: ${state}`, async () => {
    const b = backend();
    // An account of its own, so no row starts with the models of another one.
    const m = await openMenu(state.includes("not known") ? "unknown" : `row-${n}`);
    try {
      // The button opens the menu only when the menu has something to do, so that row opens it itself.
      if (!state.endsWith("Web side")) await m.open();
      await steps(m, b);
      await flush();
      assert.deepEqual(m.view(cli), seen);
    } finally {
      // End the lists that still run, with no failure left for the next row.
      for (const only of ["", "codex-cli", "antigravity"])
        while (b.waits(only)) await b.reply(only, b.ok([AGY, "kiro/auto"]));
      await pickAntigravity();
      await b.antigravity();
      await m.unmount();
    }
  });
}

const MODEL = "codex-cli/model";
const GONE = /This chat's account does not have/;
type Reply = "models" | "error" | "none";
type Step = Reply | "change";
/**
 * One list load of the account that a send needs. `change` is a new sign-in or the removal of the
 * account; a reply answers the oldest request that waits. `send` is what the send gives: the model
 * or the refusal. `menu` is what the menu shows when that account is on screen. `requests` counts
 * the lists of that account, on screen and off screen.
 */
const LOADS: Array<[outcome: string, steps: Step[], send: string | RegExp, menu: View, requests: number]> = [
  ["loaded", ["models"], MODEL, { ...QUIET, list: [MODEL] }, 1],
  ["failed", ["error"], /Could not load/, { ...QUIET, list: [], says: [LOAD_FAILED], retry: 1 }, 1],
  ["superseded, then loaded", ["change", "models", "models"], MODEL, { ...QUIET, list: [MODEL] }, 2],
  [
    "superseded, then failed",
    ["change", "models", "error"],
    /Could not load/,
    { ...QUIET, list: [], says: [LOAD_FAILED], retry: 1 },
    2,
  ],
  ["superseded by a change, and the old list fails", ["change", "error", "models"], MODEL, { ...QUIET, list: [MODEL] }, 2],
  [
    "superseded two times",
    ["change", "models", "change", "models", "models"],
    MODEL,
    { ...QUIET, list: [MODEL] },
    3,
  ],
  ["account gone", ["change", "models", "none"], GONE, { ...QUIET, list: [] }, 2],
];
// With the menu on the Web side, no list loads by itself after a change: only the send asks again.
for (const place of ["on screen", "off screen", "off screen, with the menu on the Web side"])
  for (const [n, [outcome, steps, gives, seen, requests]] of LOADS.entries()) {
    void test(`a send of a chat ${place}, list ${outcome}`, async () => {
      const onScreen = place === "on screen";
      const own = `send-${place.length}-${n}`;
      const waiting: Array<(response: Response) => void> = [];
      models = (account, only) =>
        account === own ? new Promise((done) => waiting.push(done)) : Promise.resolve(json({ models: cliModels(account, only) }));
      answer = () => json({ accounts: { ...two, "codex-cli": [...two["codex-cli"], row(own)] }, chat: {} });
      const m = await openMenu("work", MODEL);
      await flush();
      modelCalls = [];
      if (onScreen) await m.account(`codex_account=${own}`);
      if (place.endsWith("Web side")) await m.web(true);
      try {
        let result: string | null = "waits";
        void localAgentModel(MODEL, false, false, { chat: null, picks: { "codex-cli": own } }).then(
          (model) => (result = model),
          (error: Error) => {
            assert.ok(error instanceof ModelNotSentError);
            result = error.message;
          },
        );
        await flush();
        const replies: Record<Reply, () => Response> = {
          models: () => json({ models: [cliModel(MODEL)] }),
          error: () => json({}, 500),
          none: () => json({ models: [] }),
        };
        for (const step of steps) {
          assert.equal(result, "waits");
          if (step === "change") await tell(`codex-cli@${own}`, true);
          else waiting.shift()!(replies[step]());
          await flush();
        }
        assert.notEqual(result, "waits");
        if (gives instanceof RegExp) assert.match(result, gives);
        else assert.equal(result, gives);
        await flush();
        const lists = modelCalls.filter((call) => call.endsWith(own));
        assert.deepEqual(lists, Array(requests).fill(`provider=codex-cli&codex_account=${own}`));
        assert.ok(!modelCalls.some((call) => call.includes("antigravity")));
        await m.web(false);
        await flush();
        await m.open();
        // A chat off screen changes nothing in the menu.
        assert.deepEqual(m.view("codex-cli"), onScreen ? seen : { ...QUIET, list: ["codex-cli/work-model"] });
        // A pick of that model: the composer refuses it only when the send would refuse it.
        if (onScreen) assert.equal(m.refusal()?.message ?? MODEL, result);
      } finally {
        for (const done of waiting.splice(0)) done(json({ models: [] }));
        await m.unmount();
      }
    });
  }

/** What a change to a Codex account does. The first account is the default one, which a chat does not name. */
const CHANGES: Array<[change: string, own: string, make: (login: string) => void]> = [
  ["default-account change", "", () => tellAccountsChanged(undefined, undefined, "codex-cli")],
  ["new sign-in", "in", (login) => tellAccountsChanged(login, true)],
  ["sign-out", "out", (login) => tellAccountsChanged(login, false)],
];
/** The new list, what a send of a model from the old list gives, and what the menu then shows. */
const NEW_LISTS: Array<[list: string, response: () => Response, send: string | RegExp, menu: View]> = [
  ["has the model", () => json({ models: [cliModel(OLD)] }), OLD, { ...QUIET, list: [OLD] }],
  ["lacks the model", () => json({ models: [cliModel(NEW)] }), GONE, { ...QUIET, list: [NEW] }],
  [
    "is signed out",
    () => json({ models: [], ...signedOut("codex-cli") }),
    GONE,
    { ...QUIET, list: [], signedOut: true },
  ],
  ["fails", () => json({}, 500), /Could not load/, { ...QUIET, list: [], says: [LOAD_FAILED], retry: 1 }],
];
for (const [change, name, make] of CHANGES)
  for (const onScreen of [true, false])
    for (const during of [false, true])
      for (const [n, [list, response, gives, seen]] of NEW_LISTS.entries()) {
        const title = `${change} ${onScreen ? "on" : "off"} screen${during ? " while Claude Code loads" : ""}`;
        void test(`${title}: the old list is gone, and the new one ${list}`, async () => {
          const b = backend();
          const id = `${name}-${Number(onScreen)}${Number(during)}${n}`;
          const own = name && id;
          answer = () =>
            json({
              accounts: {
                "claude-code": [...two["claude-code"], row(`claude-${id}`)],
                "codex-cli": [...two["codex-cli"], row(own || "unused")],
              },
              chat: {},
            });
          const m = await openMenu(own, OLD);
          try {
            await b.all(OLD);
            // A failed refresh of the same sign-in keeps its list.
            await m.account(`codex_account=other-${id}`);
            await b.codex("codex-cli/other");
            await m.account(`codex_account=${own}`);
            await b.reply("codex-cli", json({}, 500));
            assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [OLD] });
            const claude = during ? `&claude_account=claude-${id}` : "";
            if (!onScreen) {
              await m.account(`codex_account=other-${id}`);
              await b.codex("codex-cli/other");
            } else if (during) await m.account(`codex_account=${own}${claude}`);

            let result: string | null = "waits";
            const send = async () => {
              const picks = { ...(own && { "codex-cli": own }), ...(during && { "claude-code": `claude-${id}` }) };
              void localAgentModel(OLD, false, false, { chat: null, picks }).then(
                (model) => (result = model),
                (error: Error) => (result = error.message),
              );
              await flush();
            };
            if (during) await send();
            modelCalls = [];
            await act(async () => make(`codex-cli@${own}`));
            await flush();
            if (onScreen) {
              await m.open();
              assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [], says: [LOADING] });
              assert.equal(m.refusal(), null);
            } else await b.codex("codex-cli/other");
            if (!during) await send();
            else await b.reply("claude-code", b.ok(["claude-code/opus"]));
            assert.equal(result, "waits");
            await b.reply("codex-cli", response());
            if (gives instanceof RegExp) assert.match(result, gives);
            else assert.equal(result, gives);
            const asked = own ? `provider=codex-cli&codex_account=${own}` : "provider=codex-cli";
            assert.equal(modelCalls.filter((call) => call.replace(claude, "") === asked).length, 1);
            assert.ok(!modelCalls.some((call) => call.includes("antigravity")));
            assert.deepEqual(m.view("codex-cli"), onScreen ? seen : { ...QUIET, list: ["codex-cli/other"] });
            if (onScreen) assert.equal(m.refusal()?.message ?? OLD, result);
            if (onScreen && seen.retry) {
              await m.press("Try again");
              await b.all(OLD);
              assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [OLD] });
            }
          } finally {
            for (const only of ["", "codex-cli", "claude-code"])
              while (b.waits(only)) await b.reply(only, b.ok([AGY, "kiro/auto"]));
            await m.unmount();
          }
        });
      }

/** Changes that end while no menu is on screen, for example on the Terms page. */
const UNSEEN: typeof CHANGES = [
  ...CHANGES,
  ["CLI update", "update", () => window.dispatchEvent(new Event("skynet:host-cli-providers-changed"))],
];
for (const [change, name, make] of UNSEEN)
  for (const during of [false, true])
    for (const [n, [list, response, gives, seen]] of NEW_LISTS.entries())
      void test(`${change} with no menu${during ? ", during a load" : ""}: the old list is gone, and the new one ${list}`, async () => {
        const b = backend();
        const own = name && `unseen-${name}-${Number(during)}${n}`;
        answer = () =>
          json({ accounts: { ...two, "codex-cli": [...two["codex-cli"], row(own || "unused")] }, chat: {} });
        const before = await openMenu(own, OLD);
        if (!during) await b.all(OLD);
        await before.unmount();
        modelCalls = [];
        await act(async () => make(`codex-cli@${own}`));
        await flush();
        assert.deepEqual(modelCalls, [], "no menu, no request");
        if (during) await b.all(OLD);
        const m = await openMenu(own, OLD);
        try {
          await m.open();
          assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [], says: [LOADING] });
          assert.equal(m.refusal(), null);
          let result: string | null = "waits";
          void localAgentModel(OLD, false, false, { chat: null, picks: own ? { "codex-cli": own } : {} }).then(
            (model) => (result = model),
            (error: Error) => (result = error.message),
          );
          await flush();
          assert.equal(result, "waits");
          // The list of every CLI has the other CLIs too.
          const body = await response().json();
          const every = [...(body.models ?? []), cliModel("kiro/auto")];
          await b.reply("", body.models ? json({ ...body, models: every }) : response());
          if (gives instanceof RegExp) assert.match(result, gives);
          else assert.equal(result, gives);
          assert.deepEqual(m.view("codex-cli"), seen);
          assert.equal(m.refusal()?.message ?? OLD, result);
          assert.deepEqual(modelCalls, [own && `codex_account=${own}`]);
          if (seen.retry) {
            await m.press("Try again");
            await b.all(OLD);
            assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [OLD] });
          }
        } finally {
          while (b.waits("")) await b.reply("", b.ok([AGY, "kiro/auto"]));
          await m.unmount();
        }
      });

const ENDS: Array<[what: string, run: () => Promise<void>]> = [
  ["a Claude Code sign-in", () => setUpClis(["claude"])],
  ["a CLI update", () => runUpdate("kiro")],
];
for (const [what, run] of ENDS)
  void test(`${what} from Settings that ends with no menu forgets the old list`, async () => {
    const b = backend();
    const before = await openMenu("settings");
    await b.reply("", b.ok(["claude-code/old", "kiro/auto"]));
    assert.deepEqual(before.view("claude-code").list, ["claude-code/old"]);
    await before.unmount();
    // The sign-in reads its state on a timer.
    mock.timers.enable({ apis: ["setTimeout"] });
    try {
      const ended = run();
      await flush();
      mock.timers.tick(SETUP_POLL_MS);
      await act(() => ended);
    } finally {
      mock.timers.reset();
    }
    const m = await openMenu("settings", "claude-code/old");
    await b.reply("", json({}, 500));
    await m.open();
    assert.deepEqual(m.view("claude-code"), { ...QUIET, list: [], says: [LOAD_FAILED], retry: 1 });
    await m.press("Try again");
    await b.reply("", b.ok(["claude-code/new", "kiro/auto"]));
    assert.deepEqual(m.view("claude-code"), { ...QUIET, list: ["claude-code/new"] });
    assert.match(m.refusal()!.message, GONE);
    await m.unmount();
  });

void test("an Antigravity sign-out in Settings keeps the menu's Antigravity models", async () => {
  const b = backend();
  const m = await openMenu("agy-out", PRO);
  await b.all(NEW);
  await pickAntigravity();
  await b.antigravity(PRO);
  await tell("antigravity", true);
  modelCalls = [];
  await tell("antigravity", false);
  assert.deepEqual(m.view("antigravity"), { ...QUIET, list: [AGY, PRO] });
  assert.equal(m.refusal(), null);
  assert.deepEqual(modelCalls, []);
  await m.unmount();
});

void test("a change of the providers forgets the list of every CLI", async () => {
  const b = backend();
  answer = () => json({ accounts: { ...two, "codex-cli": [...two["codex-cli"], row("providers")] }, chat: {} });
  const m = await openMenu("providers");
  const change = () => act(async () => window.dispatchEvent(new Event("skynet:host-cli-providers-changed")));
  const loading = { ...QUIET, list: [], says: [LOADING] };
  const failed = { ...QUIET, list: [], says: [LOAD_FAILED], retry: 1 };
  await m.open();
  await b.all(OLD);
  await change();
  assert.deepEqual(m.view("kiro"), loading);
  await b.reply("", json({}, 500));
  assert.deepEqual(m.view("kiro"), failed);

  // A send asks for every CLI in one list, so it never lists Antigravity by itself.
  modelCalls = [];
  let result = "waits";
  void localAgentModel(OLD, false, false, { chat: null, picks: { "codex-cli": "providers" } }).catch(
    (error: Error) => (result = error.message),
  );
  await flush();
  assert.deepEqual(modelCalls, ["codex_account=providers"]);
  assert.deepEqual(m.view("kiro"), loading);
  assert.equal(result, "waits");
  await b.reply("", json({}, 500));
  assert.match(result, /Could not load/);
  assert.deepEqual(m.view("kiro"), failed);

  await m.press("Try again");
  assert.deepEqual(m.view("kiro"), loading);
  // A list from before a change cannot bring back a CLI that is gone.
  await change();
  await b.reply("", b.ok([NEW, "kiro/auto"]), -1);
  await b.reply("", b.ok([OLD, "kiro/auto", "muse/auto"]));
  assert.deepEqual(m.view("kiro"), { ...QUIET, list: ["kiro/auto"] });
  assert.deepEqual(m.view("codex-cli").list, [NEW]);
  assert.deepEqual(m.view("muse").list, []);
  await m.unmount();
});

void test("a new sign-in's list answers a waiting send, however late the old list ends", async () => {
  const b = backend();
  const m = await openMenu("row-late");
  await b.all(NEW);
  await m.account("codex_account=late-old");
  answer = () => json({ accounts: { ...two, "codex-cli": [...two["codex-cli"], row("late-old")] }, chat: {} });
  const sent = localAgentModel(NEW, false, false, { chat: null, picks: { "codex-cli": "late-old" } });
  await tell("codex-cli", true);
  await b.reply("codex-cli", b.ok([NEW]), -1);
  assert.equal(await sent, NEW);
  await b.codex(OLD);
  assert.deepEqual(m.view("codex-cli").list, [NEW]);
  await m.unmount();
});

void test("a send does not fail for a failure from before it", async () => {
  models = async (account, only) => (account === "again" ? json({}, 500) : json({ models: cliModels(account, only) }));
  answer = () => json({ accounts: { ...two, "codex-cli": [...two["codex-cli"], row("again")] }, chat: {} });
  const m = await menu();
  await flush();
  const send = () => localAgentModel("codex-cli/again-model", false, false, { chat: null, picks: { "codex-cli": "again" } });
  await assert.rejects(send(), refused("load_failed"));
  models = async (account, only) => json({ models: cliModels(account, only) });
  assert.equal(await send(), "codex-cli/again-model");
  await m.unmount();
});

const SIGNED_OUT = "agent.cli.account_signed_out";

/** Send a message with `model`; the result ends its turn as the server's error does. */
async function sendTurn(model: string, picks: Record<string, string> = {}) {
  let lists: Parameters<typeof noteTurnRefusal>[0] = null;
  await localAgentModel(model, false, false, { chat: null, picks, listed: (used) => (lists = used) });
  return async (code: string | undefined, params?: Record<string, unknown>) => {
    await act(async () => noteTurnRefusal(lists, code, params));
    await flush();
  };
}
const codexAccounts = (...ids: string[]) => () =>
  json({ accounts: { ...two, "codex-cli": [row("first", true), ...ids.map((id) => row(id))] }, chat: {} });

void test("a turn that meets a sign-out marks its own account in the open menu, until a new sign-in", async () => {
  const b = backend();
  answer = codexAccounts("turn-out", "turn-other");
  const m = await openMenu("turn-other");
  await b.all(NEW);
  await m.account("codex_account=turn-out");
  await b.codex(NEW);
  await m.open();
  const good = { ...QUIET, list: [NEW] };
  const failTurn = await sendTurn(NEW, { "codex-cli": "turn-out" });
  const params = { provider: "codex-cli", account: "turn-out" };

  // Another failure, or one that names another account, says nothing about this sign-in.
  await failTurn(undefined);
  await failTurn("agent.cli.updating", params);
  await failTurn(SIGNED_OUT);
  await failTurn(SIGNED_OUT, {});
  // Claude Code has no models in this list, so it has no row to mark.
  await failTurn(SIGNED_OUT, { provider: "claude-code", account: "first" });
  assert.deepEqual(m.signedOutNames(), []);
  await failTurn(SIGNED_OUT, { ...params, account: "turn-other" });
  assert.deepEqual(m.view("codex-cli"), good);

  // A list from before the failure ends after it and must not undo the mark.
  await m.account("codex_account=turn-other");
  await m.account("codex_account=turn-out");
  modelCalls = [];
  // The backend sends this code when it does not know the account's email.
  await failTurn(`${SIGNED_OUT}_unknown`, params);
  assert.deepEqual(m.view("codex-cli"), { ...good, signedOut: true });
  while (b.waits("codex-cli")) await b.codex(NEW);
  assert.deepEqual(m.view("codex-cli"), { ...good, signedOut: true });
  assert.deepEqual(m.view("kiro"), { ...QUIET, list: ["kiro/auto"] });
  assert.deepEqual(m.view("antigravity"), { ...QUIET, list: [AGY] });
  assert.deepEqual(modelCalls, []);
  await m.account("codex_account=turn-other");
  while (b.waits("codex-cli")) await b.codex(NEW);
  assert.deepEqual(m.view("codex-cli"), good);

  await m.account("codex_account=turn-out");
  while (b.waits("codex-cli")) await b.codex(NEW);
  const late = await sendTurn(NEW, { "codex-cli": "turn-out" });
  await tell("codex-cli", true);
  await b.codex(OLD);
  assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [OLD] });
  // This turn ran on the old sign-in.
  await late(SIGNED_OUT, params);
  assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [OLD] });
  await m.unmount();
});

void test("a CLI with one account, which the list does not name, is marked too", async () => {
  const b = backend();
  answer = () => json({ accounts: { ...two, "claude-code": [row("first", true)] }, chat: { "claude-code": "first" } });
  const m = await openMenu("one-claude");
  await b.reply("", b.ok(["claude-code/opus", NEW, AGY]));
  const failTurn = await sendTurn("claude-code/opus", { "codex-cli": "one-claude" });
  await failTurn(SIGNED_OUT, { provider: "claude-code", account: "first" });
  assert.deepEqual(m.view("claude-code"), { ...QUIET, list: ["claude-code/opus"], signedOut: true });
  assert.equal(m.view("codex-cli").signedOut, false);
  await m.unmount();
});

void test("the mark names the CLI, also when the backend gave no name, and a turn with no list marks none", async () => {
  const b = backend();
  answer = codexAccounts("turn-names");
  const m = await openMenu("turn-names");
  const rows = [{ ...cliModel("kiro/auto"), provider_label: "Kiro CLI" }, cliModel(NEW), cliModel("acp:own/auto")];
  await b.reply("", json({ models: rows, signed_out: [] }));
  await act(async () => noteTurnRefusal(null, SIGNED_OUT, { provider: "kiro", account: "first" }));
  assert.deepEqual(m.signedOutNames(), []);
  const failTurn = await sendTurn(NEW, { "codex-cli": "turn-names" });
  await failTurn(SIGNED_OUT, { provider: "kiro", account: "first" });
  await failTurn(SIGNED_OUT, { provider: "codex-cli", account: "turn-names" });
  await failTurn(SIGNED_OUT, { provider: "acp:own", account: "first" });
  assert.deepEqual(m.signedOutNames()?.sort(), ["Codex", "Kiro CLI", "Own"]);
  await m.unmount();
});

void test("a turn that meets Antigravity's sign-out leaves its one row, and only a pick starts it again", async () => {
  const b = backend();
  answer = codexAccounts("agy-out");
  const m = await openMenu("agy-out");
  await b.all(NEW);
  await pickAntigravity();
  await b.antigravity(PRO);
  await m.open();
  const send = () => sendTurn(PRO, { "codex-cli": "agy-out" });
  const params = { provider: "antigravity", account: "first" };
  const late = await send();
  modelCalls = [];
  await (await send())(SIGNED_OUT, params);
  assert.deepEqual(m.view("antigravity"), { ...QUIET, list: [AGY], signedOut: true });
  assert.deepEqual(m.view("codex-cli"), { ...QUIET, list: [NEW] });
  assert.deepEqual(modelCalls, []);

  await pickAntigravity();
  await b.antigravity(PRO);
  assert.deepEqual(m.view("antigravity"), { ...QUIET, list: [AGY, PRO] });
  await late(SIGNED_OUT, params);
  assert.deepEqual(m.view("antigravity"), { ...QUIET, list: [AGY, PRO] });
  assert.deepEqual(modelCalls, ["provider=antigravity"]);
  await m.unmount();
});

void test("the skills menu never shows another account's skills", async () => {
  let shown: ReturnType<typeof useLocalSkills>;
  let setAccount: (id: string | null) => void = () => {};
  let setCli: (cli: { provider: string | null; account: string | null }) => void = () => {};
  function Probe() {
    const [account, set] = React.useState<string | null>("first");
    const [cli, pick] = React.useState<{ provider: string | null; account: string | null }>({
      provider: null,
      account: null,
    });
    const skills = useLocalSkills("/repo", account, cli, false);
    React.useEffect(() => {
      setAccount = set;
      setCli = pick;
      shown = skills;
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  await flush();
  assert.deepEqual(shown, [{ name: "first-skill", description: "/repo" }]);
  await act(async () => setAccount("work"));
  await flush();
  assert.deepEqual(shown, [{ name: "work-skill", description: "/repo" }]);
  // The chat engine tells the skills of the chat's CLI and account.
  for (const account of ["a1", "a2"]) {
    await act(async () => setCli({ provider: "codex-cli", account }));
    await flush();
    assert.deepEqual(shown, [{ name: `codex-cli-${account}-skill`, description: "/repo" }]);
  }
  await act(async () => setCli({ provider: null, account: null }));
  for (const account of ["broken", null]) {
    await act(async () => setAccount(account));
    await flush();
    assert.equal(shown, undefined);
  }
  await act(async () => root.unmount());
});

void test("a stored turn shows the number and the email that its account has now", async () => {
  const rows = [
    { ...row("first", true), name: "" },
    { ...row("a1"), name: "now@example.com" },
    { ...row("a2"), name: "" },
  ];
  const data = { accounts: { "codex-cli": rows }, chat: {} };
  const shown = (account: object, from: typeof data | null = data) =>
    turnAccountName(from, { provider: "codex-cli", ...account });
  const number = (n: number) => msg("cli_accounts.number", { n });
  assert.equal(shown({ id: "a1" }), `${number(2)} (now@example.com)`);
  assert.equal(shown({ id: "a1", email: "before@example.com" }), `${number(2)} (now@example.com)`);
  assert.equal(shown({ id: "a2" }), number(3));
  assert.equal(shown({ id: "a2", email: "before@example.com" }), `${number(3)} (before@example.com)`);
  // The only account of a CLI needs no number next to its email.
  const only = { accounts: { "codex-cli": [{ ...row("first", true), name: "me@example.com" }] }, chat: {} };
  assert.equal(shown({ id: "first" }, only), "me@example.com");
  assert.equal(shown({ id: "gone" }), msg("cli_accounts.error.removed"));
  // An older version stored the email and no id.
  assert.equal(shown({ email: "old@example.com" }), "old@example.com");
  assert.equal(shown({ name: "Old name" }), "Old name");
  // Nothing says that the account is gone while the list is not loaded.
  assert.equal(shown({ id: "a1" }, null), null);
  assert.equal(shown({ id: "a1", provider: "kiro" }), null);
  assert.equal(shown({}), null);
});
