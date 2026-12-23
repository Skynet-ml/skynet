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
const { useLocalAgentMenuModels } = await import("./use-local-models");
const { useLocalSkills } = await import("./use-local-skills");
const { act } = React;

after(() => dom.window.close());

const row = (id: string, isDefault = false) => ({ id, name: id, default: isDefault, paused: false });
const two = { "claude-code": [row("first", true), row("work")], "codex-cli": [row("first", true), row("work")] };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** The answer for `/accounts?chat=<id>`, or with "" for the plain list. */
let answer: (chat: string) => Response | Promise<Response> = () => json({});
let modelCalls: string[] = [];
let models: (account: string) => Promise<Response> = async () => json({ models: [] });
globalThis.fetch = async (input) => {
  const url = new URL(String(input), "http://api.test");
  if (url.pathname === "/local/host-cli/accounts") return answer(url.searchParams.get("chat") ?? "");
  if (url.pathname === "/local/host-cli/models") {
    const account = url.searchParams.get("codex_account") ?? "";
    modelCalls.push(account);
    return models(account);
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

void test("the model list follows the Codex account and drops a late answer for the old one", async () => {
  const model = (value: string) => ({ value, label: value, provider: "openai", reasoning_efforts: [] });
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  models = async (account) => {
    if (!account) await held;
    return json({ models: [model(account ? "codex-cli/work-model" : "codex-cli/default-model")] });
  };
  modelCalls = [];
  let shown = "";
  let setAccount: (id: string) => void = () => {};
  function Probe() {
    const [account, set] = React.useState("");
    const menu = useLocalAgentMenuModels(null, false, false, account);
    React.useEffect(() => {
      setAccount = set;
      shown = JSON.stringify(menu);
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  await act(async () => setAccount("codex_account=work"));
  await flush();
  assert.deepEqual(modelCalls, ["", "work"]);
  assert.match(shown, /work-model/);
  release();
  await flush();
  assert.match(shown, /work-model/);
  assert.doesNotMatch(shown, /default-model/);
  await act(async () => root.unmount());
});

void test("a change to the accounts loads the Codex models again", async () => {
  modelCalls = [];
  models = async () => json({ models: [] });
  function Probe() {
    useLocalAgentMenuModels(null, false, false, "");
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  await flush();
  const before = modelCalls.length;
  await act(async () => window.dispatchEvent(new Event("skynet:cli-accounts-changed")));
  await flush();
  assert.equal(modelCalls.length, before + 1);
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
