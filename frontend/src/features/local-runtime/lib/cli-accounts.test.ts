import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import type { CliAccounts } from "./cli-accounts";

const srcUrl = new URL("../../../", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    return nextResolve(specifier, context);
  },
});

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { ACCOUNT_CLIS, accountErrorKey, carriedAccounts, chatAccount, listAccountsOf, noteSignIn, pickedCliAccount, skillsAccount, turnAccount } = await import("./cli-accounts.ts");

const account = (id: string, extra = {}) => ({ id, name: id, default: false, paused: false, ...extra });
const data = (chat: Record<string, string> = {}): CliAccounts => ({
  accounts: {
    "claude-code": [account("first", { default: true }), account("work"), account("old", { paused: true })],
    "codex-cli": [account("first", { default: true })],
  },
  chat,
});

test("a pick goes only with a model of the same CLI", () => {
  const picks = { "claude-code": "work" };
  assert.equal(pickedCliAccount(picks, "claude-code/opus"), "work");
  assert.equal(pickedCliAccount(picks, "codex-cli/gpt"), undefined);
  assert.equal(pickedCliAccount(picks, "openrouter/openai/gpt"), undefined);
  assert.equal(pickedCliAccount(picks, null), undefined);
});

test("the CLIs of the backend can have several accounts, and a CLI without a proven second sign-in cannot", () => {
  assert.deepEqual([...ACCOUNT_CLIS], ["claude-code", "codex-cli", "pi", "opencode", "fx", "antigravity", "acp:factory-droid"]);
  assert.equal(pickedCliAccount({ pi: "work" }, "pi/openai/gpt"), "work");
  assert.equal(pickedCliAccount({ opencode: "work" }, "opencode/openai/gpt"), "work");
  assert.equal(pickedCliAccount({ fx: "work" }, "fx/codex:gpt"), "work");
  assert.equal(pickedCliAccount({ antigravity: "work" }, "antigravity/default"), "work");
  assert.equal(pickedCliAccount({ "acp:factory-droid": "work" }, "acp:factory-droid/glm"), "work");
});

test("one account, or no accounts, gives nothing to choose", () => {
  assert.equal(chatAccount(data(), "codex-cli"), null);
  assert.equal(chatAccount(data(), "antigravity"), null);
  assert.equal(chatAccount(data(), null), null);
  assert.equal(chatAccount(null, "claude-code"), null);
});

test("the pick wins over the chat's account, and that wins over the default", () => {
  const chat = { "claude-code": "work" };
  assert.equal(chatAccount(data(), "claude-code")?.current?.id, "first");
  assert.equal(chatAccount(data(chat), "claude-code")?.current?.id, "work");
  assert.equal(chatAccount(data(chat), "claude-code", "first")?.current?.id, "first");
});

test("only a chat that already ran on another account switches", () => {
  assert.equal(chatAccount(data(), "claude-code", "work")?.switches, false);
  assert.equal(chatAccount(data({ "claude-code": "first" }), "claude-code", "work")?.switches, true);
  assert.equal(chatAccount(data({ "claude-code": "work" }), "claude-code", "work")?.switches, false);
});

test("a removed account is never replaced silently, also when one account is left", () => {
  assert.equal(chatAccount(data({ "claude-code": "gone" }), "claude-code")?.current, null);
  const last = chatAccount(data({ "codex-cli": "gone" }), "codex-cli");
  assert.equal(last?.current, null);
  assert.deepEqual(last?.rows.map((row) => row.id), ["first"]);
});

test("a paused account is open only to the chat that already uses it", () => {
  const disabled = (chat?: Record<string, string>) =>
    chatAccount(data(chat), "claude-code")?.rows.filter((row) => row.disabled).map((row) => row.id);
  assert.deepEqual(disabled(), ["old"]);
  assert.deepEqual(disabled({ "claude-code": "old" }), []);
});

test("an unknown reason gets the general message", () => {
  assert.equal(accountErrorKey("too_many"), "cli_accounts.error.too_many");
  assert.equal(accountErrorKey("toString"), "cli_accounts.error.failed");
});

test("an account that is not known is asked for, also with one account, until a pick", () => {
  const lost = { ...data(), chat_unreadable: ["claude-code", "codex-cli"] };
  assert.equal(chatAccount(lost, "claude-code")?.current, null);
  assert.equal(chatAccount(lost, "claude-code")?.unreadable, true);
  assert.deepEqual(chatAccount(lost, "codex-cli")?.rows.map((row) => row.id), ["first"]);
  assert.equal(chatAccount(lost, "claude-code", "work")?.current?.id, "work");
  assert.equal(chatAccount(lost, "claude-code", "work")?.unreadable, false);
  // A chat that moved without a known account carries the empty pick.
  assert.equal(chatAccount(data({ "claude-code": "work" }), "claude-code", "")?.unreadable, true);
  assert.equal(chatAccount(data({ "claude-code": "gone" }), "claude-code")?.unreadable, false);
});

test("the model list follows the pick, then the chat, then the default", () => {
  assert.equal(listAccountsOf(null, {}), "");
  assert.equal(listAccountsOf(null, { "codex-cli": "work" }), "codex_account=work");
  const both = data({ "claude-code": "work", "codex-cli": "work" });
  both.accounts["codex-cli"] = both.accounts["claude-code"]!;
  assert.equal(listAccountsOf(both, { "codex-cli": "first" }), "codex_account=first&claude_account=work");
  assert.equal(listAccountsOf(both, {}), "codex_account=work&claude_account=work");
  assert.equal(listAccountsOf(both, { "claude-code": "first" }), "codex_account=work&claude_account=first");
  // With one account there is nothing to tell apart, so the chats share one list.
  both.accounts["claude-code"] = both.accounts["claude-code"]!.slice(0, 1);
  assert.equal(listAccountsOf(both, {}), "codex_account=work");
  both.accounts["codex-cli"] = both.accounts["claude-code"];
  assert.equal(listAccountsOf(both, {}), "");
  // The other CLIs with accounts list what the picked sign-in gives too.
  for (const [cli, param] of [
    ["pi", "pi_account"],
    ["opencode", "opencode_account"],
    ["fx", "fx_account"],
    ["acp:factory-droid", "droid_account"],
  ] as const) {
    const other = data({ [cli]: "work" });
    assert.equal(listAccountsOf(other, {}), "");
    other.accounts[cli] = other.accounts["claude-code"]!;
    assert.equal(listAccountsOf(other, {}), `${param}=work`);
    assert.equal(listAccountsOf(other, { [cli]: "first" }), `${param}=first`);
  }
  // A project can have its own OpenCode models, so the list names the chat's folder.
  assert.equal(listAccountsOf(data(), {}, "/work/my app"), "folder=%2Fwork%2Fmy+app");
  assert.equal(listAccountsOf(data(), {}, null), "");
});

test("the skills menu asks for the account of the next message", () => {
  const model = "claude-code/opus";
  const work = data();
  work.accounts["claude-code"]!.forEach((row) => (row.default = row.id === "work"));
  assert.equal(skillsAccount(work, model, {}), "work");
  assert.equal(skillsAccount(data(), model, { "claude-code": "work" }), "work");
  assert.equal(skillsAccount(data({ "claude-code": "work" }), model, {}), "work");
  assert.equal(skillsAccount(data({ "claude-code": "work" }), model, { "claude-code": "first" }), "first");
  // The turn on another model loads the first account's skills.
  assert.equal(skillsAccount(work, "codex-cli/gpt", { "claude-code": "work" }), "first");
  assert.equal(skillsAccount(work, null, {}), "first");
  // Not known, so another account's skills must not show.
  assert.equal(skillsAccount(null, model, {}), null);
  assert.equal(skillsAccount(data({ "claude-code": "gone" }), model, {}), null);
  assert.equal(skillsAccount({ ...data(), chat_unreadable: ["claude-code"] }, model, {}), null);
  const one = data();
  one.accounts["claude-code"] = one.accounts["claude-code"]!.slice(0, 1);
  assert.equal(skillsAccount(one, model, {}), "first");
});

test("the account of the next message is the one of the CLI that runs its model", () => {
  const chat = data({ "claude-code": "work", "codex-cli": "first" });
  const codexToo = { ...chat, accounts: { ...chat.accounts, "codex-cli": chat.accounts["claude-code"]! } };
  for (const [accounts, model, picks, expected] of [
    [codexToo, "claude-code/opus", {}, "work"],
    [codexToo, "codex-cli/gpt", {}, "first"],
    [codexToo, "codex-cli/gpt", { "codex-cli": "work" }, "work"],
    [codexToo, "codex-cli/gpt", { "claude-code": "work" }, "first"],
    [null, "codex-cli/gpt", {}, null],
    // A CLI with one account, and a model of no CLI.
    [null, "muse/m", {}, "first"],
    [null, null, {}, "first"],
  ] as const)
    assert.equal(turnAccount(accounts, model, picks), expected, `${model} ${JSON.stringify(picks)}`);
});

test("a chat that moves keeps its accounts and marks the ones that are not known", () => {
  const chat = data({ "claude-code": "work" });
  assert.deepEqual(carriedAccounts(chat, {}, "c1"), { "claude-code": "work" });
  assert.deepEqual(carriedAccounts(chat, { "claude-code": "first" }, "c1"), { "claude-code": "first" });
  assert.deepEqual(carriedAccounts({ ...chat, chat_unreadable: ["codex-cli"] }, {}, "c1"), {
    "claude-code": "work",
    "codex-cli": "",
  });
  const unknown = Object.fromEntries(ACCOUNT_CLIS.map((cli) => [cli, ""]));
  assert.deepEqual(carriedAccounts(null, { "claude-code": "work" }, "c1"), { ...unknown, "claude-code": "work" });
  assert.deepEqual(carriedAccounts(null, {}, null), {});
});

test("a full or blocked session storage still tells a change once", () => {
  let events = 0;
  let stored: string | null = null;
  let full = false;
  const sessionStorage = {
    getItem: () => stored,
    setItem: (_key: string, value: string) => {
      if (full) throw new Error("full");
      stored = value;
    },
  };
  Object.assign(globalThis, { window: { sessionStorage, dispatchEvent: () => (events += 1) } });
  try {
    noteSignIn("claude-code@work", false);
    full = true;
    for (let read = 0; read < 3; read += 1) noteSignIn("claude-code@work", true);
    assert.equal(events, 1);
    noteSignIn("codex-cli@work", true);
    assert.equal(events, 1);
  } finally {
    Reflect.deleteProperty(globalThis, "window");
  }
});
