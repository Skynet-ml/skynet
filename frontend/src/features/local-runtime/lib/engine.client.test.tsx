import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://app.test/" });
Object.assign(dom.window, {
  __APP_MESSAGES__: {},
  __APP_ENV__: { apiUrl: "http://api.test", appVersion: "0", localMode: true },
});
// The CLI icons ask for the colour scheme when they load.
const matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
Object.assign(dom.window, { matchMedia });
Object.assign(globalThis, { matchMedia, window: dom.window, document: dom.window.document, HTMLElement: dom.window.HTMLElement, Event: dom.window.Event });

type Line = Record<string, unknown>;
let state = "ready";
let calls: Array<{ path: string; args: unknown }> = [];
let antigravity = "signed_out";
/** What the engine says of Cursor; null: an engine that does not know it. */
let cursor: { signIn: string; cursor: { sdkMissing: boolean } } | null = null;
/** Writes one line to the open sign-in; null ends it. */
let write: (line: Line | null) => void = () => {};
/** Whether the engine refuses the sign-in at once. */
let refuseSignIn = false;
/** Why the engine ends each watch. */
let watchEnd = "off";
const watchPath = "/local/engine/v1/test/watch";
/** The session store of the second Claude account. */
let continuation: string | null = "home";

const select = (id: string, choices: string[], role?: string) => ({
  id, label: id, type: "select", role, choices: choices.map((each, i) => ({ id: each, label: each, isDefault: i === 0 })),
});
const claudeModels = [
  { id: "plain", name: "Plain", service: "Kimi", acceptsAudio: true, options: [] },
  {
    id: "opus",
    name: "Opus",
    options: [
      select("effort", ["low", "xhigh", "max", "ultrathink"]),
      select("contextWindow", ["200k", "1m"]),
      { id: "ultracode", label: "Ultracode", type: "boolean", choices: [] },
    ],
  },
  {
    id: "smart",
    name: "Smart",
    isDefault: true,
    options: [
      select("effort", ["high", "low"]),
      select("contextWindow", ["200k", "1m"]),
      select("agent", ["build"], "mode"),
      { id: "thinking", label: "Thinking", type: "boolean", choices: [], current: true },
    ],
  },
];
const codexModels = [{ id: "gpt", name: "GPT", options: [select("reasoningEffort", ["low"]), select("serviceTier", ["fast"])] }];

globalThis.fetch = async (input, init) => {
  const path = decodeURIComponent(String(input).replace("http://api.test", ""));
  const args = init?.body ? (JSON.parse(String(init.body)) as { args?: unknown }).args : undefined;
  calls.push({ path, args });
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  if (path === "/local/engine/status") return json({ state, message: null });
  if (path === watchPath) return json({ code: "disconnected", message: "Down.", reason: watchEnd }, 503);
  if (path === "/local/host-cli/accounts/engine") return json({ accounts: [] });
  if (path.endsWith("/models/listClis"))
    return json({
      result: [
        { account: "claudeAgent", driver: "claudeAgent", continuation: "home", installed: true, steer: true, planMode: true, models: claudeModels, services: [{ name: "Kimi", unavailable: null }, { name: "Z.ai", unavailable: "raw text" }], needsUpdate: [{ id: "next", name: "Next", minVersion: "3.0.0" }] },
        { account: "claudeAgent-work", driver: "claudeAgent", continuation, installed: true, steer: null, planMode: null, models: [claudeModels[0]] },
        { account: "codex", installed: true, steer: false, planMode: false, models: codexModels },
        { account: "pi", installed: true, steer: null, planMode: null, models: [] },
        { account: "cursor", installed: true, steer: false, planMode: true, models: [{ id: "a", name: "A", options: [] }, { id: "b", name: "B", isDefault: true, options: [] }] },
      ],
    });
  if (path.endsWith("/providers/list")) return json({
      result: [
        { account: "antigravity", installed: true, signIn: antigravity },
        { account: "claudeAgent-work", installed: true, signIn: "signed_in", color: "#112233" },
        ...(cursor ? [{ account: "cursor", installed: true, ...cursor }] : []),
      ],
    });
  if (path.endsWith("/providers/signIn")) {
    if (refuseSignIn) return json({ code: "unsupported", message: "no terminal", reason: null }, 422);
    const encoder = new TextEncoder();
    const body = new ReadableStream({
      start(controller) {
        write = (line) => (line ? controller.enqueue(encoder.encode(`${JSON.stringify(line)}\n`)) : controller.close());
        write({ type: "session", id: "s1" });
      },
    });
    return new Response(body, { headers: { "content-type": "application/x-ndjson" } });
  }
  return json({ result: null });
};

const { keepEngineWatch } = await import("@/features/local-engine");
const { engineAccountId, engineModelChoice, engineReady, signOutEverywhere } = await import("@/features/local-runtime");
const { engineModelNotes, readEngineLists, withEngineModels } = await import("./engine-models");
const { hostCliCatalog } = await import("./local-models");
const hosts = await import("../hooks/use-host-cli-providers");
const paths = () => calls.map((each) => each.path);

void test("an account id is the same as in the backend", () => {
  assert.equal(engineAccountId("claude-code"), "claudeAgent");
  assert.equal(engineAccountId("codex-cli", "first"), "codex");
  assert.equal(engineAccountId("acp:factory-droid", "ab12"), "acp-factory-droid-ab12");
  assert.equal(engineAccountId("opencode", "ab12"), "opencode-ab12");
});

void test("the engine is not ready while it is off", async () => {
  state = "off";
  assert.equal(await engineReady(), false);
  assert.equal(await readEngineLists(), null);
  state = "ready";
  assert.equal(await engineReady(), true);
});

void test("a kept watch opens again when only the watch saw that the engine was down", async () => {
  for (const reason of ["off", "failed"]) {
    watchEnd = reason;
    assert.equal(await engineReady(), true);
    calls = [];
    const opens = () => paths().filter((path) => path === watchPath).length;
    let stop = () => {};
    await new Promise<void>((resolve) => (stop = keepEngineWatch("test", "watch", [], () => {}, () => resolve())));
    assert.equal(opens(), 1);
    assert.equal(await engineReady(), true);
    // The poll tells the watch after its first wait of two seconds.
    await new Promise((resolve) => setTimeout(resolve, 2_200));
    assert.equal(opens(), 2, reason);
    stop();
  }
});

void test("engine models replace the rows of the CLIs that have them", async () => {
  const row = (value: string, label: string) => ({
    value, label, provider: "x", reasoning_efforts: [], capabilities: ["images", "fast_mode"],
  });
  const rows = [row("claude-code/smart", "My name"), row("claude-code/old", "Old"), row("pi/m", "M"), row("kiro/k", "K")];
  const lists = await readEngineLists();
  const merged = withEngineModels(rows, lists, () => null);
  assert.deepEqual(merged.map((each) => each.value), ["claude-code/smart", "claude-code/plain", "claude-code/opus", "pi/m", "kiro/k"]);
  const [smart, plain, opus] = merged;
  assert.deepEqual(opus!.reasoning_efforts, ["low", "xhigh", "max", "ultrathink"]);
  assert.equal(smart!.label, "My name");
  assert.deepEqual(smart!.reasoning_efforts, ["high", "low"]);
  assert.deepEqual(smart!.capabilities, ["images", "effort", "plan_mode", "steer"]);
  assert.deepEqual(smart!.options!.map((each) => [each.id, each.default]), [["contextWindow", "200k"], ["thinking", true]]);
  assert.deepEqual(plain!.reasoning_efforts, []);
  assert.deepEqual([plain!.service, opus!.service], ["Kimi", undefined]);
  assert.equal(hostCliCatalog(merged).find((each) => each.value === "claude-code/plain")!.service, "Kimi");
  const audio = (value: string) => Boolean(hostCliCatalog(merged).find((each) => each.value === value)?.acceptsAudio);
  assert.deepEqual([audio("claude-code/plain"), audio(opus!.value)], [true, false]);
  assert.deepEqual(engineModelNotes("claude-code", lists, null), {
    cli: "claude-code",
    unavailable: ["Z.ai"],
    needsUpdate: [{ id: "next", name: "Next", minVersion: "3.0.0" }],
  });
  assert.equal(engineModelNotes("codex-cli", lists, null), null);
  const work = withEngineModels(rows, lists, (cli) => (cli === "claude-code" ? "work" : null));
  assert.deepEqual(work[0]!.capabilities, ["images"]);
  assert.deepEqual(withEngineModels(rows, null, () => null), rows);
});

void test("Cursor's models come from the engine, and only when a chat can run", async () => {
  const shown = async (signIn: string, sdkMissing: boolean) => {
    cursor = { signIn, cursor: { sdkMissing } };
    return withEngineModels([], await readEngineLists(), () => null);
  };
  const rows = await shown("signed_in", false);
  assert.deepEqual(rows.map((row) => [row.value, row.label, row.provider_label]), [["cursor/b", "B", "Cursor"], ["cursor/a", "A", "Cursor"]]);
  assert.deepEqual(rows[0]!.capabilities, ["plan_mode"]);
  assert.deepEqual((await engineModelChoice("cursor/b")), { account: "cursor", model: "b" });
  assert.deepEqual(await shown("signed_in", true), []);
  assert.deepEqual(await shown("signed_out", false), []);
  cursor = null;
});

void test("a turn sends only the options that its model has", async () => {
  assert.deepEqual(
    await engineModelChoice("claude-code/smart", { effort: "low", options: { contextWindow: "1m", other: "x" } }),
    { account: "claudeAgent", model: "smart", options: { effort: "low", contextWindow: "1m" } },
  );
  assert.deepEqual(await engineModelChoice("codex-cli/gpt", { effort: "max", options: { service_tier: "fast" } }), {
    account: "codex", model: "gpt", options: { serviceTier: "fast" },
  });
  assert.deepEqual(await engineModelChoice("claude-code/opus[1m]", { effort: "ultrathink" }), {
    account: "claudeAgent", model: "opus", options: { effort: "ultrathink", contextWindow: "1m" },
  });
  assert.deepEqual(await engineModelChoice("claude-code/opus[1m]", { options: { contextWindow: "200k" } }), {
    account: "claudeAgent", model: "opus", options: { contextWindow: "200k" },
  });
  assert.deepEqual(await engineModelChoice("claude-code/opus", { effort: "ultracode" }), {
    account: "claudeAgent", model: "opus", options: { effort: "xhigh", ultracode: true },
  });
});

void test("a sign-in runs in the engine and shows in Skynet's terminal", async () => {
  calls = [];
  const starting = hosts.startHostLogin("claude-code@work");
  await new Promise((resolve) => setTimeout(resolve, 20));
  write({ type: "value", value: { type: "terminal", output: "Paste " } });
  const login = await starting;
  assert.ok("status" in login && login.status === "running");
  assert.ok(paths().indexOf("/local/host-cli/accounts/engine") < paths().findIndex((path) => path.endsWith("/signIn")));
  assert.deepEqual(calls.find((each) => each.path.endsWith("/signIn"))!.args, ["claudeAgent-work"]);
  assert.equal((await hosts.readHostLoginOutput("claude-code@work", 0)).data, "Paste ");
  const next = hosts.readHostLoginOutput("claude-code@work", 6);
  write({ type: "value", value: { type: "terminal", output: "code" } });
  assert.deepEqual(((read) => [read.data, read.offset])(await next), ["code", 10]);
  await hosts.sendHostLogin("claude-code@work", "abc\r");
  assert.ok(paths().includes("/local/engine/sessions/s1/reply"));
  const last = hosts.readHostLoginOutput("claude-code@work", 10);
  write({ type: "value", value: { type: "done" } });
  write(null);
  assert.equal((await last).status, "done");
  assert.ok(!paths().some((path) => path.endsWith("/login")), "Skynet starts no second sign-in");
});

void test("an agent's sign-in address reaches the screen, and only the user's yes goes back", async () => {
  calls = [];
  const starting = hosts.startHostLogin("claude-code@web");
  await new Promise((resolve) => setTimeout(resolve, 20));
  write({ type: "value", value: { type: "browser", url: "https://example.test/in" } });
  const login = await starting;
  assert.ok("status" in login);
  assert.deepEqual([login.url, login.needs_consent, login.opens_page], ["https://example.test/in", true, true]);
  assert.ok(!paths().some((path) => path.endsWith("/reply")));
  assert.equal((await hosts.agreeHostLogin("claude-code@web")).needs_consent, false);
  assert.ok(JSON.stringify(calls.find((each) => each.path.endsWith("/reply"))).includes('"confirm":true'));
  write({ type: "value", value: { type: "done" } });
  write(null);
});

void test("Skynet's sign-in runs when the engine cannot, and for the Cursor row", async () => {
  refuseSignIn = true;
  calls = [];
  await hosts.startHostLogin("pi").catch(() => {});
  assert.ok(paths().some((path) => path.startsWith("/local/host-cli/providers/pi/login")));
  refuseSignIn = false;
  calls = [];
  await hosts.startHostLogin("acp:cursor").catch(() => {});
  assert.ok(!paths().some((path) => path.endsWith("/signIn")));
});

void test("the sign-out also ends the engine's own sign-in of Antigravity", async () => {
  antigravity = "signed_in";
  calls = [];
  assert.equal(await signOutEverywhere("antigravity", null, () => Promise.reject(new Error("409"))), null);
  assert.ok(paths().some((path) => path.endsWith("/providers/signOut")));
  await assert.rejects(signOutEverywhere("codex-cli", null, () => Promise.reject(new Error("409"))));
});

void test("an account that keeps the chat's session has a mark, and the note says so", async () => {
  const { chatAccountNote, chatAccountRows } = await import("./chat-account-menu");
  const rows = [
    { id: "first", name: "Mac", paused: false, disabled: false },
    { id: "work", name: "Work", paused: false, disabled: false },
  ];
  const data = { chat: { "claude-code": "first" } } as unknown as Parameters<typeof chatAccountRows>[1];
  const account = { rows, current: rows[1], switches: true } as unknown as Parameters<typeof chatAccountRows>[2];
  const marks = () => chatAccountRows("claude-code", data, account).map((row) => row.continues);
  continuation = "home";
  await readEngineLists();
  assert.deepEqual(marks(), [false, true]);
  assert.deepEqual(chatAccountRows("claude-code", data, account).map((row) => row.color), [null, "#112233"]);
  const same = chatAccountNote("claude-code", data, account);
  for (const other of ["other home", null]) {
    continuation = other;
    await readEngineLists();
    assert.deepEqual(marks(), [false, false]);
    assert.notEqual(chatAccountNote("claude-code", data, account), same);
  }
});
