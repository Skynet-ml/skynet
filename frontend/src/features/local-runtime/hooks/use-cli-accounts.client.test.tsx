/*
 * Mounts the hooks for a chat's CLI accounts in jsdom. use-cli-accounts.render.test.ts spawns it
 * through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { CliAccounts } from "../lib/cli-accounts";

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
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  customElements: dom.window.customElements,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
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

const { createRoot } = await import("react-dom/client");
const { useChatCliAccount, useChatCliAccounts } = await import("./use-cli-accounts");
const { listPickedCli, localAgentModel, useLocalAgentMenuModels } = await import("./use-local-models");
const { tellAccountsChanged } = await import("../lib/cli-accounts");
const { useLocalSkills } = await import("./use-local-skills");
const { act } = React;

after(() => dom.window.close());

const row = (id: string, isDefault = false) => ({ id, name: id, default: isDefault, paused: false });
const two = { "claude-code": [row("first", true), row("work")], "codex-cli": [row("first", true), row("work")] };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** The answer for `/accounts?chat=<id>`, or with "" for the plain list. */
let answer: (chat: string) => Response | Promise<Response> = () => json({});
/** The query of each model list, with the provider first. */
let modelCalls: string[] = [];
let models: (account: string, only: string) => Promise<Response> = async () => json({ models: [] });
globalThis.fetch = async (input) => {
  const url = new URL(String(input), "http://api.test");
  if (url.pathname === "/local/host-cli/accounts") return answer(url.searchParams.get("chat") ?? "");
  if (url.pathname === "/local/host-cli/models") {
    const account = url.searchParams.get("codex_account") ?? "";
    const only = url.searchParams.get("provider") ?? "";
    modelCalls.push([only && `provider=${only}`, account && `codex_account=${account}`].filter(Boolean).join("&"));
    return models(account, only);
  }
  if (url.pathname === "/local/skills") {
    const account = url.searchParams.get("claude_account");
    if (account === "broken") return json({}, 500);
    return json({ skills: [{ name: `${account}-skill`, description: url.searchParams.get("folder") }] });
  }
  return json({ detail: "not here" }, 404);
};

const flush = () =>
  act(async () => {
    for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
  });

async function chat(id: string | null, model: string, start: Record<string, string> = {}) {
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
    const accounts = useChatCliAccounts({ chat: id, picks: now, turn: n, onPick });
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
  assert.deepEqual(m.seen().carried, { "claude-code": "", "codex-cli": "" });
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

async function menu(start = "", pick: string | null = null) {
  let seen = {} as ReturnType<typeof useLocalAgentMenuModels>;
  let setAccount: (accounts: string) => void = () => {};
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
    capabilities: () => seen.capabilities,
    account: (accounts: string) => act(async () => setAccount(accounts)),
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
  const sent = localAgentModel("codex-cli/work-model");
  await flush();
  release();
  await flush();
  assert.equal(await sent, "codex-cli/work-model");
  assert.deepEqual(modelCalls, ["provider=codex-cli&codex_account=work"]);
  // A failed list leaves the account's models unknown, so the turn asks for them again.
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

void test("a chat switch keeps the list's accounts until the new chat's accounts load", async () => {
  answer = () => json({ accounts: two, chat: { "codex-cli": "work" } });
  const seen: string[] = [];
  let open: (id: string) => void = () => {};
  const onPick = () => {};
  const picks = {};
  function Probe() {
    const [id, setId] = React.useState("a");
    const { listAccounts } = useChatCliAccounts({ chat: id, picks, turn: 0, onPick });
    React.useEffect(() => {
      open = setId;
      if (seen.at(-1) !== listAccounts) seen.push(listAccounts);
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  await flush();
  await act(async () => open("b"));
  await flush();
  assert.deepEqual(seen, ["", "codex_account=work"]);
  await act(async () => root.unmount());
});

void test("the skills menu never shows another account's skills", async () => {
  let shown: ReturnType<typeof useLocalSkills>;
  let setAccount: (id: string | null) => void = () => {};
  function Probe() {
    const [account, set] = React.useState<string | null>("first");
    const skills = useLocalSkills("/repo", account);
    React.useEffect(() => {
      setAccount = set;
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
  for (const account of ["broken", null]) {
    await act(async () => setAccount(account));
    await flush();
    assert.equal(shown, undefined);
  }
  await act(async () => root.unmount());
});
