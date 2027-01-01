/** Answers of T3 that come late, in the wrong order, or not at all. T3 is a fake here: each test holds its answers. */
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, get } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { test } from "node:test";
import { createComputerLinks } from "../src/computer-links.ts";
import type { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import { createHandoff } from "../src/handoff.ts";
import { createImport } from "../src/import.ts";
import { linkedChatId, linkedEngines } from "../src/linked-engine.ts";
import { createMcpScope } from "../src/mcp-scope.ts";
import { createMcp, detachInheritedTools, OWN_PREFIX } from "../src/mcp.ts";
import { createMovedChat } from "../src/moved-chat.ts";
import { createOutsideApps } from "../src/outside-apps.ts";
import { createProjectActions } from "../src/project-actions.ts";
import { createProviders } from "../src/providers.ts";
import { PendingImports } from "../src/pending-imports.ts";
import { createRequests } from "../src/requests.ts";
import { Shell } from "../src/shell.ts";
import { createSourceControl } from "../src/source-control.ts";
import { DateTime, ORCHESTRATION, WS_METHODS } from "../src/t3.ts";
import { LocalChatError, type MovedChatState, type OutsideAppsState, type RequestsApi } from "../src/types.ts";

type Answer = (input: any) => unknown;

function held<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((ok, no) => ([resolve, reject] = [ok, no]));
  return { promise, resolve, reject };
}

/** T3 without a server: one function for each method. */
function fake(answers: Readonly<Record<string, Answer>>, shell: object = {}) {
  const calls: Array<readonly [string, any]> = [];
  const feeds = new Map<string, (item: any) => void>();
  const connection = {
    call: async (method: string, input: unknown) => {
      calls.push([method, input]);
      const answer = answers[method];
      if (!answer) throw new Error(`No fake answer for ${method}`);
      return answer(input);
    },
    subscribe: (method: string, _input: unknown, listener: (item: any) => void) => {
      feeds.set(method, listener);
      return () => void feeds.delete(method);
    },
  };
  const context = { connection, shell: { ready: async () => {}, onChange: () => () => {}, ...shell } } as unknown as Context;
  return { context, connection: connection as unknown as T3Connection, calls, feed: (method: string, item: unknown) => feeds.get(method)!(item) };
}

test("an unfinished import is tried again only while its computer is linked, and a link that comes late counts", async (t) => {
  const folder = mkdtempSync(join(tmpdir(), "imports-"));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  writeFileSync(join(folder, `skynet-linked-imports-${createHash("sha256").update("gone").digest("hex").slice(0, 32)}.json`), "{}");
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const settle = async () => {
    for (let turn = 0; turn < 20; turn++) await new Promise(setImmediate);
  };
  const tick = async () => (t.mock.timers.tick(10_000), settle());
  let answer: () => unknown = () => ({ links: [] });
  const { connection, calls } = fake({ [WS_METHODS.peerLinksList]: () => answer() });
  Object.assign(connection, { onState: () => () => {} });
  const engines = linkedEngines(connection);
  const lists = () => calls.filter(([method]) => method === WS_METHODS.peerLinksList).length;
  engines.stateFolder = folder;

  engines.recover();
  await settle();
  await tick();
  await tick();
  assert.equal(lists(), 1, "nothing is left to do after the unlink");

  // The new link comes while an older list is on its way.
  const old = held<unknown>();
  answer = () => old.promise;
  engines.recover();
  await settle();
  answer = () => ({ links: [{ environmentId: "gone", status: "unreachable", access: "full-access" }] });
  engines.recover();
  old.resolve({ links: [] });
  await settle();
  const seen = lists();
  assert.ok(seen > 2, "the new link is looked at");
  await tick();
  assert.ok(lists() > seen, "a linked computer that does not answer is tried again");

  // Only a new link helps these two, and a new link starts the recovery by itself.
  for (const dead of [{ status: "expired", access: "full-access" }, { status: "reachable", access: "auto" }]) {
    answer = () => ({ links: [{ environmentId: "gone", ...dead }] });
    engines.recover();
    await settle();
    const last = calls.length;
    await tick();
    await tick();
    assert.equal(calls.length, last, `no request repeats for ${JSON.stringify(dead)}`);
  }
});

test("a refused link is tried again with longer waits, until it opens and the mode is lower, or until it is gone", async (t) => {
  const folder = mkdtempSync(join(tmpdir(), "imports-"));
  t.after(() => rmSync(folder, { recursive: true, force: true }));
  const file = join(folder, `skynet-linked-imports-${createHash("sha256").update("there").digest("hex").slice(0, 32)}.json`);
  writeFileSync(file, JSON.stringify({ project: [] }));
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const settle = async () => {
    for (let turn = 0; turn < 20; turn++) await new Promise(setImmediate);
  };
  let links: unknown[] = [{ environmentId: "there", status: "reachable", access: "full-access" }];
  let reason = "refused";
  const { connection, calls } = fake({
    [WS_METHODS.peerLinksList]: () => ({ links }),
    [WS_METHODS.peerLinksPairClient]: () => ({ type: "unsupported", reason }),
    [WS_METHODS.peerLinksThreadItem]: () => ({}),
  });
  Object.assign(connection, { onState: () => () => {} });
  const engines = linkedEngines(connection);
  engines.stateFolder = folder;
  const tries = () => calls.filter(([method]) => method === WS_METHODS.peerLinksList).length;
  /** The seconds until the next try. */
  const wait = async () => {
    const before = tries();
    for (let seconds = 5; seconds <= 1_000; seconds += 5) {
      t.mock.timers.tick(5_000);
      await settle();
      if (tries() > before) return seconds;
    }
    return null;
  };

  engines.recover();
  await settle();
  const waits = [await wait(), await wait(), await wait()];
  reason = "link_access";
  for (let turn = 0; turn < 4; turn++) waits.push(await wait());
  assert.deepEqual(waits, [10, 20, 40, 80, 160, 300, 300]);

  engines.recover();
  await settle();
  assert.equal(await wait(), 10, "a call from outside starts again at the short wait");

  // The refusal passes. Only the session is a fake from here on.
  const chat = { id: "import:one", projectId: "project", runtimeMode: "full-access" };
  const session = {
    connection: { state: "connected", onState: () => () => {}, command: async ({ runtimeMode }: { runtimeMode: string }) => void (chat.runtimeMode = runtimeMode) },
    shell: { ready: async () => {}, onChange: () => () => {}, summaries: () => [chat], thread: () => chat, until: async (test: () => unknown) => test() },
  } as unknown as ConstructorParameters<typeof PendingImports>[0];
  const refuse = engines.open.bind(engines);
  engines.open = async () => ({ environmentId: "there", name: "there", ...session, pending: new PendingImports(session, file) }) as never;
  assert.equal(await wait(), 20);
  assert.equal(chat.runtimeMode, "approval-required", "the next try lowers the mode");

  engines.open = refuse;
  links = [];
  assert.equal(await wait(), 40);
  assert.equal(await wait(), null, "a link that is not in the list ends the tries");
});

test("a moved chat keeps the newest text when an older read ends last", async () => {
  const slow = held<unknown>();
  const AT = DateTime.makeUnsafe(1);
  const command = { id: "slow", type: "command_execution", status: "completed", outputOmitted: true, input: "ls", ordinal: 0, title: null, startedAt: AT, completedAt: AT, updatedAt: AT };
  const { context, feed, calls } = fake({
    [WS_METHODS.peerLinksList]: () => ({ links: [] }),
    [WS_METHODS.peerLinksThreadItem]: () => slow.promise,
  });
  const seen: MovedChatState[] = [];
  const errors: unknown[] = [];
  const stop = createMovedChat(context).watch(linkedChatId("env", "there"), (state) => seen.push(state), (error) => errors.push(error));
  const snapshot = (sequence: number, title: string, turnItems: unknown[]) => ({
    kind: "snapshot",
    snapshotSequence: sequence,
    projection: {
        thread: { id: "there", title, modelSelection: { instanceId: "codex", model: "m" }, runtimeMode: "approval-required", interactionMode: "default", activeProviderThreadId: "native" },
        visibleTurnItems: turnItems.map((item) => ({ item })),
        turnItems,
        runs: [], runtimeRequests: [], nodes: [], providerTurns: [], messages: [], attempts: [], plans: [], checkpoints: [], subagents: [],
        providerThreads: [{ id: "native", goal: null }],
    },
  });
  await sleep(10);
  feed(WS_METHODS.peerLinksSubscribeThread, snapshot(1, "old", [command]));
  await sleep(50);
  assert.ok(calls.some(([method]) => method === WS_METHODS.peerLinksThreadItem), `the first read waits: ${String(errors[0])}`);
  feed(WS_METHODS.peerLinksSubscribeThread, snapshot(2, "new", []));
  await sleep(350);
  assert.equal(seen.at(-1)?.title, "new");
  slow.resolve({ item: { ...command, outputOmitted: undefined, output: "files" } });
  await sleep(50);
  stop();
  assert.deepEqual([seen.at(-1)?.title, errors], ["new", []]);
});

test("a server that only the folder has stays when its switches change", async () => {
  const mcpServers = { own: { transport: { type: "http", url: "http://127.0.0.1:1/mcp" }, enabled: true }, off: { enabled: false } };
  const { context, calls } = fake(
    { [WS_METHODS.serverGetSettings]: () => ({ projectSettingsOverrides: { p1: { mcpServers } } }), [WS_METHODS.serverUpdateSettings]: () => ({}) },
    { projectIdForFolder: () => "p1" },
  );
  await createMcpScope(context).setFolder("/work/app", {});
  const patches = calls.filter(([method]) => method === WS_METHODS.serverUpdateSettings).map(([, input]) => input.patch);
  assert.deepEqual(patches, [{ removeProjectMcpServer: { projectId: "p1", name: "off" } }]);
});

test("the chat list lives on when the archived chats cannot be read, and gets them later", async (t) => {
  const thread = (id: string) => ({ id, title: id, projectId: "p1", archivedAt: null });
  let refuse = true;
  const { connection, feed } = fake({
    [ORCHESTRATION.getArchivedShellSnapshot]: () => {
      if (refuse) throw new LocalChatError("refused", "Busy.");
      return { threads: [thread("archived")] };
    },
  });
  const shell = new Shell(connection);
  t.after(() => shell.close());
  const errors: unknown[] = [];
  shell.onChange(() => {}, (error) => errors.push(error));
  feed(ORCHESTRATION.subscribeShell, { kind: "snapshot", resolvedRepositoryIdentityRoots: undefined, snapshot: { snapshotSequence: 1, projects: [], threads: [thread("one")], archivedThreads: [] } });
  await shell.ready();
  feed(ORCHESTRATION.subscribeShell, { kind: "thread.updated", sequence: 2, thread: thread("two") });
  const ids = () => [...shell.threads()].map(({ id }) => String(id)).sort();
  assert.deepEqual([ids(), errors], [["one", "two"], []]);
  refuse = false;
  await sleep(1300);
  assert.deepEqual(ids(), ["archived", "one", "two"]);
});

/** Settings that T3 reads at once and writes a moment later, as over a socket. */
function settingsFake(first: Record<string, any>, more: Record<string, Answer> = {}) {
  let settings = first;
  let reads = 0;
  const made = fake({
    // The first read is the slowest.
    [WS_METHODS.serverGetSettings]: async () => {
      const answer = structuredClone(settings);
      await sleep(reads++ ? 5 : 60);
      return answer;
    },
    [WS_METHODS.serverUpdateSettings]: async ({ patch, providerInstanceMutation: change }) => {
      await sleep(5);
      settings = { ...settings, ...patch };
      if (change) settings["providerInstances"] = { ...settings["providerInstances"], [change.instanceId]: change.instance };
      return settings;
    },
    ...more,
  });
  return { ...made, now: () => settings };
}

test("two account choices at the same time both stay", async () => {
  const { context, now } = settingsFake({ sourceControlCredentials: {}, sourceControlHosts: {}, githubHosts: {} });
  const api = createSourceControl(context);
  await Promise.all([api.setAccount({ kind: "github", host: "one.example", account: "a" }), api.setAccount({ kind: "github", host: "two.example", account: "b" })]);
  const text = JSON.stringify(now());
  assert.ok(text.includes("one.example") && text.includes("two.example"), text);
});

test("the last of two fast actions for all folders wins", async () => {
  const settle = { id: "settle", name: "Settle", command: "one", icon: "play", runOnWorktreeCreate: false, runOnSettle: true };
  const { context, now } = settingsFake({ defaultProjectScripts: [settle], projectSettingsOverrides: {} });
  const api = createProjectActions(context);
  await Promise.all([
    api.setSettleAction({ action: { id: "settle", name: "Settle", command: "two" } }),
    api.setSettleAction({ action: { id: "settle", name: "Settle", command: "three" } }),
  ]);
  assert.equal(now()["defaultProjectScripts"].length, 1);
  assert.equal(now()["defaultProjectScripts"][0].command, "three");
});

test("a color and a usage access that change at the same time both stay", async () => {
  const { context, now } = settingsFake(
    { providerInstances: { claude: { driver: "claudeAgent", enabled: true } } },
    { [WS_METHODS.serverGetConfig]: async () => ({ settings: structuredClone(now()), providers: [{ instanceId: "claude", driver: "claudeAgent", enabled: true, models: [] }] }) },
  );
  const api = createProviders(context);
  await Promise.all([api.setColor("claude", "#112233"), api.save({ account: "claude", driver: "claudeAgent", name: "Work" } as never)]);
  const { claude } = now()["providerInstances"];
  assert.deepEqual([claude.accentColor, claude.displayName], ["#112233", "Work"]);
});

test("the last of two fast switches of a folder's server wins", async () => {
  const { context, calls } = fake(
    {
      [WS_METHODS.serverGetSettings]: async () => (await sleep(5), { projectSettingsOverrides: { p1: { mcpServers: { notes: { enabled } } } } }),
      [WS_METHODS.serverUpdateSettings]: async ({ patch }) => (await sleep(5), (enabled = patch.setProjectMcpServer.server.enabled), {}),
    },
    { projectIdForFolder: () => "p1" },
  );
  let enabled = false;
  const api = createMcpScope(context);
  await Promise.all([api.setFolder("/work/app", { notes: true }), api.setFolder("/work/app", { notes: false })]);
  assert.equal(enabled, false);
  assert.ok(calls.length > 0);
});

test("two sign-in notices that a person closes at the same time both stay closed", async () => {
  const { context, now } = settingsFake({ dismissedMcpSignIns: [] });
  const api = createMcp(context);
  await Promise.all([api.dismissSignIn("one"), api.dismissSignIn("two")]);
  assert.deepEqual([...now()["dismissedMcpSignIns"]].sort(), ["one", "two"]);
});

/** One chat whose list shows a change a moment after T3 took it. T3 replaces all tool settings at once. */
function switchesFake(first: Record<string, boolean>) {
  const row = { id: "chat", createdBy: "agent", activeRunId: null, toolOverrides: { shell: false, mcpServers: first } };
  let threads = [row];
  const listeners = new Set<() => void>();
  const shell = {
    threads: () => threads,
    thread: () => threads[0]!,
    onChange: (listener: () => void) => (listeners.add(listener), () => void listeners.delete(listener)),
    until: async (look: () => unknown) => {
      while (look() === undefined) await sleep(1);
    },
  };
  const { context, connection } = fake({ [WS_METHODS.serverGetSettings]: () => ({ mcpServers: {}, projectSettingsOverrides: {} }) }, shell);
  const show = (next: typeof threads) => ((threads = next), listeners.forEach((listener) => listener()));
  let sent = 0;
  Object.assign(connection, {
    command: async ({ toolOverrides }: any) => {
      sent += 1;
      await sleep(5);
      void sleep(20).then(() => threads.length > 0 && show([{ ...row, toolOverrides }]));
    },
  });
  return { context, show, sent: () => sent, now: () => threads[0]?.toolOverrides };
}

const PARENT = `${OWN_PREFIX}parent`;

test("a person's switch and the removal of the parent's server at the same time both stay", async () => {
  const { context, show, now } = switchesFake({ [PARENT]: true, notes: true });
  const stop = detachInheritedTools(context);
  show([...(context.shell.threads() as never)]);
  await createMcpScope(context).setChat("chat", { notes: false });
  stop();
  assert.deepEqual(now(), { shell: false, mcpServers: { notes: false } });
});

test("a chat that a person deletes while its switch changes does not hold the next change", async () => {
  const { context, show, sent } = switchesFake({});
  const scope = createMcpScope(context);
  const change = scope.setChat("chat", { notes: false });
  while (sent() === 0) await sleep(1);
  show([]);
  await change;
});

const LINK = { environmentId: "env", label: "Studio", access: "full-access", status: "connected" };
const chat = (handoffBlocked = false) => ({ id: "chat", handoffBlocked, handoff: null });

test("two moves of one chat at the same time start one move", async () => {
  const { context, calls } = fake(
    { [WS_METHODS.peerLinksList]: async () => (await sleep(5), { links: [LINK] }), [WS_METHODS.threadHandoffStart]: () => new Promise(() => {}) },
    { thread: () => chat() },
  );
  const { api, close } = createHandoff(context);
  const results = await Promise.allSettled([api.start("chat", "env"), api.start("chat", "env")]);
  assert.equal(await api.proceed("chat", "start"), "busy");
  close();
  assert.deepEqual(results.map(({ status }) => status), ["fulfilled", "rejected"]);
  assert.equal(calls.filter(([method]) => method === WS_METHODS.threadHandoffStart).length, 1);
});

test("a run that starts during the check makes the move wait", async () => {
  let blocked = false;
  const { context, calls } = fake(
    { [WS_METHODS.peerLinksList]: async () => ((blocked = true), { links: [LINK] }), [WS_METHODS.threadHandoffStart]: () => new Promise(() => {}) },
    { thread: () => chat(blocked) },
  );
  const { api, close } = createHandoff(context);
  await api.start("chat", "env");
  assert.equal(await api.proceed("chat", "start"), "busy");
  close();
  assert.ok(!calls.some(([method]) => method === WS_METHODS.threadHandoffStart));
});

test("a waiting move ends with its chat, also when an import brings the chat back under its old id", async () => {
  let gone = false;
  let change = () => {};
  const { context, calls } = fake(
    { [WS_METHODS.peerLinksList]: async () => ({ links: [LINK] }), [WS_METHODS.threadHandoffStart]: () => new Promise(() => {}) },
    { thread: () => chat(!gone), isGone: () => gone, onChange: (listener: () => void) => ((change = listener), () => {}) },
  );
  const { api, close } = createHandoff(context);
  await api.start("chat", "env");
  change();
  assert.equal(await api.proceed("chat", "go"), "busy", "the chat still works: the move waits");
  gone = true;
  change();
  gone = false;
  assert.equal(await api.proceed("chat", "go"), "over");
  close();
  assert.ok(!calls.some(([method]) => method === WS_METHODS.threadHandoffStart));
});

interface Rows {
  readonly runs: readonly { readonly id: string; readonly status: string }[];
  readonly turnItems: readonly { readonly id: string; readonly runId?: string }[];
}

/**
 * How T3 reads a chat. With "turnItems" it gives only the last rows, without those of a removed turn. Without them it
 * gives the full records. One item comes by its id, from any place in the chat.
 */
function requestReads(rows: () => Rows): Readonly<Record<string, Answer>> {
  return {
    [ORCHESTRATION.getTurnItem]: ({ itemId }: { itemId: string }) => ({ item: rows().turnItems.find(({ id }) => id === itemId) ?? null }),
    [ORCHESTRATION.getThreadProjection]: ({ fields }: { fields: readonly string[] }) => {
      const { runs, turnItems } = rows();
      if (!fields.includes("turnItems")) return { runs };
      const kept = runs.filter(({ status }) => status !== "rolled_back");
      const removed = new Set(runs.filter((run) => !kept.includes(run)).map(({ id }) => id));
      return { runs: kept, turnItems: turnItems.filter(({ runId }) => !runId || !removed.has(runId)).slice(-75) };
    },
  };
}

test("a yes to a move request is not reported as done when the connection was lost", async () => {
  const { context } = fake(
    {
      [WS_METHODS.peerLinksList]: () => ({ links: [LINK] }),
      ...requestReads(() => ({ runs: [], turnItems: [{ id: "ask", type: "handoff_request", handoffStatus: "pending" }] })),
      [WS_METHODS.threadHandoffStart]: async () => {
        await sleep(5);
        throw new LocalChatError("disconnected", "Gone.");
      },
    },
    { thread: () => chat() },
  );
  const { api, close } = createHandoff(context);
  await api.start("chat", "env", undefined, "ask");
  await assert.rejects(api.proceed("chat", "start"), (error: LocalChatError) => error.code === "disconnected");
  close();
});

/** A chat with an agent's request to move it. T3 takes each move and does not end it. */
function asked(answer: () => unknown = () => new Promise(() => {})) {
  const thread = { ...chat(true), latestUserMessageAt: null as DateTime.Utc | null };
  const card = { id: "ask", type: "handoff_request", handoffStatus: "pending", runId: "run" };
  const run = { id: "run", status: "completed" };
  const items = [card];
  const reads = requestReads(() => ({ runs: [{ ...run }], turnItems: items.map((item) => ({ ...item })) }));
  /** What T3 does before it answers a read of the request. */
  const reading: { wait: () => unknown } = { wait: () => {} };
  const made = fake(
    {
      [WS_METHODS.peerLinksList]: () => ({ links: [LINK] }),
      ...Object.fromEntries(
        Object.entries(reads).map(([method, read]) => [
          method,
          async (input: unknown) => {
            await reading.wait();
            return read(input);
          },
        ]),
      ),
      [WS_METHODS.threadHandoffStart]: () => {
        const result = answer();
        card.handoffStatus = "accepted";
        return result;
      },
      [WS_METHODS.threadHandoffCancel]: () => {},
    },
    { thread: () => ({ ...thread }) },
  );
  const handoff = createHandoff(made.context);
  const sent = () => made.calls.filter(([method]) => method === WS_METHODS.threadHandoffStart).map(([, input]) => input as { turnItemId?: string });
  return { thread, card, run, items, reading, ...handoff, requests: createRequests(made.context, handoff), sent, moves: () => sent().length };
}

for (const requestId of [undefined, "ask"]) {
  test(`a move that waits starts only when its caller says go (${requestId ?? "the user's"})`, async () => {
    const { api, thread, moves, close } = asked();
    await api.start("chat", "env", undefined, requestId);
    assert.equal(await api.proceed("chat", "start"), "busy");
    assert.equal(moves(), 0, "T3 must not keep the wait, because it starts the move by itself");
    thread.handoffBlocked = false;
    assert.equal(await api.proceed("chat", "hold"), "held");
    assert.equal(moves(), 0);
    assert.equal(await api.proceed("chat", "go"), "busy");
    assert.equal(moves(), 1);
    close();
  });
}

test("a start whose answer its caller lost does not begin the move by itself", async () => {
  const links = held<unknown>();
  const { context, calls } = fake({ [WS_METHODS.peerLinksList]: () => links.promise }, { thread: () => chat() });
  const { api, close } = createHandoff(context);
  const start = api.start("chat", "env");
  assert.equal(await api.proceed("chat", "hold"), "busy", "the start can still add the move");
  links.resolve({ links: [LINK] });
  await start;
  assert.equal(await api.proceed("chat", "hold"), "held");
  assert.ok(!calls.some(([method]) => method === WS_METHODS.threadHandoffStart));
  close();
});

test("a move that is held for too long ends with a reason, and another one can start", async () => {
  const { api, thread, close } = asked();
  const states: unknown[] = [];
  api.watch("chat", (state) => states.push(state), assert.ifError);
  thread.handoffBlocked = false;
  await api.start("chat", "env");
  assert.equal(await api.proceed("chat", "end"), "over");
  assert.deepEqual(states.at(-1), { phase: "failed", computer: "Studio", reason: "unknown" });
  assert.equal(await api.proceed("chat", "go"), "over");
  await api.start("chat", "env");
  close();
});

test("a card that is still open cannot accept a request of a removed turn", async () => {
  const { api, run, requests, sent, close } = asked();
  run.status = "rolled_back";
  const { status, answerable } = await requests.read("chat", "ask");
  assert.deepEqual([status, answerable], ["cancelled", false]);
  await assert.rejects(api.start("chat", "env", undefined, "ask"), { code: "refused" });
  assert.equal(await api.proceed("chat", "start"), "over");
  assert.equal(sent().length, 0);
  close();
});

for (const [type, field, answer] of [
  ["secret_request", "secretStatus", (api: RequestsApi) => api.saveSecret("chat", "ask", { "": "made-up" })],
  ["link_request", "linkStatus", (api: RequestsApi) => api.useLinked("chat", "ask", "env")],
  ["feedback_request", "feedbackStatus", (api: RequestsApi) => api.closeReport("chat", "ask", "send")],
] as const) {
  test(`a request of a removed turn is closed and takes no answer (${type})`, async () => {
    const run = { id: "run", status: "completed" };
    const card = { id: "ask", type, [field]: "pending", runId: "run", preview: {} };
    const { context, calls } = fake({
      ...requestReads(() => ({ runs: [run], turnItems: [card] })),
      [WS_METHODS.peerLinksList]: () => ({ links: [LINK] }),
      [WS_METHODS.secretsAnswerRequest]: () => {},
      [WS_METHODS.peerLinksAnswerRequest]: () => {},
      [WS_METHODS.agentFeedbackAnswerRequest]: () => {},
    });
    const requests = createRequests(context, { holds: () => false, drop: () => {} });
    const answers = () => calls.filter(([method]) => /answer/i.test(method)).length;
    const read = async () => {
      const { status, answerable } = await requests.read("chat", "ask");
      return [status, answerable];
    };
    assert.deepEqual(await read(), ["pending", true]);
    await answer(requests);
    assert.equal(answers(), 1, "an open request takes its answer");
    run.status = "rolled_back";
    assert.deepEqual(await read(), ["cancelled", false]);
    await assert.rejects(answer(requests), { code: "refused", reason: "already_answered" });
    assert.equal(answers(), 1, "T3 must not get the answer");
    Object.assign(card, { [field]: "declined" });
    const before = calls.length;
    assert.deepEqual(await read(), ["declined", false]);
    assert.equal(calls.length, before + 1, "an answered request needs one read");
  });
}

test("an accepted move goes on when many later rows follow its card", async () => {
  const { api, thread, card, items, requests, sent, close } = asked();
  await api.start("chat", "env", undefined, "ask");
  for (let row = 0; row < 600; row++) items.push({ ...card, id: `later-${row}`, type: "command_execution" });
  assert.equal((await requests.read("chat", "ask")).status, "accepted");
  thread.handoffBlocked = false;
  assert.equal(await api.proceed("chat", "go"), "busy");
  assert.deepEqual(sent().map((input) => input.turnItemId), ["ask"]);
  close();
});

for (const gone of ["removed turn", "answered elsewhere"]) {
  test(`an accepted move that waits ends when its request is no longer open (${gone})`, async () => {
    const { api, thread, card, run, holds, requests, moves, close } = asked();
    await api.start("chat", "env", undefined, "ask");
    assert.equal(await api.proceed("chat", "start"), "busy");
    if (gone === "removed turn") run.status = "rolled_back";
    else card.handoffStatus = "declined";
    const { status, answerable } = await requests.read("chat", "ask");
    assert.deepEqual([status, answerable], [gone === "removed turn" ? "cancelled" : "declined", false], "no card says that the move goes on");
    thread.handoffBlocked = false;
    assert.equal(await api.proceed("chat", "go"), "over");
    assert.equal(moves(), 0);
    assert.equal(holds("chat", "ask"), false);
    close();
  });
}

for (const [change, answer] of [["cancel", "over"], ["new move", "busy"], ["new turn", "busy"], ["new message", "over"]] as const) {
  test(`what happens while T3 reads the request of a move wins (${change})`, async () => {
    const { api, thread, reading, moves, close } = asked();
    await api.start("chat", "env", undefined, "ask");
    thread.handoffBlocked = false;
    const read = held<void>();
    reading.wait = () => read.promise;
    const going = api.proceed("chat", "go");
    await sleep(0);
    if (change === "cancel" || change === "new move") await api.cancel("chat");
    if (change === "new move") await api.start("chat", "env");
    if (change === "new turn") thread.handoffBlocked = true;
    if (change === "new message") thread.latestUserMessageAt = DateTime.makeUnsafe(Date.now() + 1000);
    read.resolve();
    assert.equal(await going, answer);
    assert.equal(moves(), 0);
    close();
  });
}

test("a move that T3 refuses because the chat still works goes on later with its request", async () => {
  let works = true;
  const { api, thread, card, sent, close } = asked(() => {
    if (works) throw new LocalChatError("refused", "Background subagents are still working in this thread.");
    return new Promise(() => {});
  });
  await api.start("chat", "env", undefined, "ask");
  thread.handoffBlocked = false;
  assert.equal(await api.proceed("chat", "go"), "busy");
  assert.equal(card.handoffStatus, "pending", "T3 refuses before it takes the request");
  works = false;
  assert.equal(await api.proceed("chat", "go"), "busy");
  assert.deepEqual(sent().map((input) => input.turnItemId), ["ask", "ask"]);
  close();
});

for (const failure of ["error", "no answer"]) {
  test(`a move is held while T3 does not tell the state of its request (${failure})`, async (t) => {
    const { api, thread, reading, moves, close } = asked();
    await api.start("chat", "env", undefined, "ask");
    thread.handoffBlocked = false;
    t.mock.timers.enable({ apis: ["setTimeout"] });
    reading.wait = () => {
      if (failure === "error") throw new LocalChatError("disconnected", "Gone.");
      return new Promise(() => {});
    };
    const going = api.proceed("chat", "go");
    await new Promise((resolve) => setImmediate(resolve));
    t.mock.timers.tick(10_000);
    assert.equal(await going, "held");
    assert.equal(moves(), 0);
    assert.equal(await api.proceed("chat", "end"), "over");
    close();
  });
}

for (const [status, runStatus] of [["pending", "completed"], ["declined", "completed"], ["pending", "rolled_back"], ["gone", "completed"]] as const) {
  test(`another try after a refusal keeps the agent's request only while it is open (${status}, turn ${runStatus})`, async () => {
    const offline = () => {
      throw new LocalChatError("refused", "This computer is offline.");
    };
    const { api, thread, card, run, items, sent, close } = asked(offline);
    const states: ({ phase: string } | null)[] = [];
    api.watch("chat", (state) => states.push(state), assert.ifError);
    await api.start("chat", "env", undefined, "ask");
    thread.handoffBlocked = false;
    assert.equal(await api.proceed("chat", "go"), "busy");
    assert.equal(states.at(-1)?.phase, "failed");
    if (status === "gone") items.length = 0;
    else card.handoffStatus = status;
    run.status = runStatus;
    for (let tries = 0; tries < 2; tries++) {
      await api.retry("chat");
      await api.proceed("chat", "start").catch(() => {});
      await sleep(0);
      assert.equal(states.at(-1)?.phase, "failed", "the user can try again");
    }
    const kept = status === "pending" && runStatus === "completed" ? "ask" : undefined;
    assert.deepEqual(sent().map((input) => input.turnItemId), ["ask", kept, kept]);
    close();
  });
}

test("a request that waits shows its yes, and a newer message or a no ends the wait", async () => {
  const { api, requests, thread, moves, close } = asked();
  const read = async () => {
    const { status, answerable } = await requests.read("chat", "ask");
    return { status, answerable };
  };
  await api.start("chat", "env", undefined, "ask");
  assert.deepEqual(await read(), { status: "accepted", answerable: false });
  thread.handoffBlocked = false;
  thread.latestUserMessageAt = DateTime.makeUnsafe(Date.now() + 1000);
  assert.equal(await api.proceed("chat", "go"), "over");
  assert.equal((await read()).status, "pending");

  thread.latestUserMessageAt = null;
  await api.start("chat", "env", undefined, "ask");
  await requests.declineHandoff("chat", "ask");
  assert.equal(await api.proceed("chat", "go"), "over");
  assert.equal(moves(), 0);
  close();
});

test("a chat is gone only when the whole list, archive included, does not have it", async () => {
  const archive = [new LocalChatError("refused", "Busy."), { threads: [] }];
  const { connection, feed } = fake({
    [ORCHESTRATION.getArchivedShellSnapshot]: () => {
      const answer = archive.shift();
      if (answer instanceof Error) throw answer;
      return answer;
    },
  });
  const shell = new Shell(connection);
  feed(ORCHESTRATION.subscribeShell, { kind: "snapshot", snapshot: { projects: [], threads: [] } });
  await shell.ready();
  assert.equal(shell.isGone("chat"), false, "the archive did not answer");
  for (let tries = 0; tries < 300 && !shell.isGone("chat"); tries++) await sleep(10);
  assert.equal(shell.isGone("chat"), true);
  shell.close();
});

test("a link that T3 did not end stays usable, and a wrong name is refused in words", async () => {
  const { context, connection } = fake({
    [WS_METHODS.peerLinksUnlink]: () => {
      throw new LocalChatError("refused", "Busy.");
    },
  });
  Object.assign(connection, { onState: () => () => {} });
  const closed: string[] = [];
  linkedEngines(connection).close = (environmentId) => void closed.push(environmentId);
  const api = createComputerLinks(context);
  await assert.rejects(api.changeHere({ name: 5 } as never), (error: LocalChatError) => error.code === "invalid");
  await assert.rejects(api.changeHere({ previewTunnel: "yes" } as never), (error: LocalChatError) => error.code === "invalid");
  await assert.rejects(api.disconnect("env"), /Busy/);
  assert.deepEqual(closed, []);
});

test("a late scan does not replace a newer one, and keeps the entries of an account scan", async () => {
  const pages = [held<string[]>(), held<string[]>(), held<string[]>()];
  let asked = 0;
  const page = async () => ({ sessions: (await pages[asked++]!.promise).map((sessionId) => ({ sessionId, cwd: "/work/app", title: null, updatedAt: null })) });
  const { context, connection } = fake(
    {
      [WS_METHODS.agentSessionsScan]: () => ({ candidates: [] }),
      [WS_METHODS.serverGetConfig]: () => ({ providers: [{ instanceId: "pi", driver: "pi", enabled: true, nativeSessions: { canList: true, canDelete: true } }] }),
      [WS_METHODS.serverListAcpRegistrySessions]: page,
      [WS_METHODS.serverDeleteAcpRegistrySession]: () => ({}),
    },
    { projectIdForFolder: () => "p1", folderPath: () => "/work/app" },
  );
  Object.assign(connection, {
    subscribe: (_method: string, _input: unknown, listener: (item: unknown) => void) => {
      queueMicrotask(() => listener({ kind: "snapshot", snapshot: { projects: [{ id: "p1", workspaceRoot: "/work/app" }] } }));
      return () => {};
    },
  });
  const api = createImport(context, undefined);
  const old = api.scan();
  await sleep(5);
  const account = api.scan({ account: "pi", folder: "/work/app" });
  await sleep(5);
  pages[1]!.resolve(["account"]);
  await account;
  const fresh = api.scan();
  await sleep(5);
  pages[2]!.resolve(["fresh"]);
  await fresh;
  pages[0]!.resolve(["old"]);
  await old;
  await assert.rejects(api.delete("pi:old"), /no such session/);
  await api.delete("pi:fresh");
});

test("an account scan during a full scan keeps its entries", async () => {
  const slow = held<{ candidates: [] }>();
  let session = "account";
  const { context, connection } = fake(
    {
      [WS_METHODS.agentSessionsScan]: () => slow.promise,
      [WS_METHODS.serverGetConfig]: () => ({ providers: [{ instanceId: "pi", driver: "pi", enabled: true, nativeSessions: { canList: true, canDelete: true } }] }),
      [WS_METHODS.serverListAcpRegistrySessions]: () => ({ sessions: [{ sessionId: session, cwd: "/work/app", title: null, updatedAt: null }] }),
      [WS_METHODS.serverDeleteAcpRegistrySession]: () => ({}),
    },
    { projectIdForFolder: () => "p1", folderPath: () => "/work/app" },
  );
  Object.assign(connection, {
    subscribe: (_method: string, _input: unknown, listener: (item: unknown) => void) => {
      queueMicrotask(() => listener({ kind: "snapshot", snapshot: { projects: [{ id: "p1", workspaceRoot: "/work/app" }] } }));
      return () => {};
    },
  });
  const api = createImport(context, undefined);
  const full = api.scan();
  await api.scan({ account: "pi", folder: "/work/app" });
  session = "full";
  slow.resolve({ candidates: [] });
  await full;
  await api.delete("pi:account");
  await api.delete("pi:full");
});

test("an app that asks twice at once waits once, and a closed door keeps no request", async (t) => {
  const engine = createServer((_request, response) => {
    setTimeout(() => response.end(JSON.stringify({ clientName: "App", redirectHost: "app.example" })), 150);
  });
  await new Promise<void>((resolve) => engine.listen(0, "127.0.0.1", resolve));
  const outside = createOutsideApps({ connection: { http: { baseUrl: `http://127.0.0.1:${(engine.address() as AddressInfo).port}` } } as T3Connection });
  t.after(async () => {
    await outside.close();
    engine.closeAllConnections();
    engine.close();
  });
  let state!: OutsideAppsState;
  outside.api.watch((next) => (state = next), () => {});
  await outside.api.setEnabled(true);
  const ask = (query: string) =>
    new Promise<string | undefined>((resolve) => {
      get(new URL(`/oauth/mcp/authorize?${query}`, state.url!), (answer) => (answer.resume(), resolve(answer.headers.location))).on("error", () => resolve(undefined));
    });
  const [first, second] = await Promise.all([ask("client_id=a"), ask("client_id=a")]);
  assert.equal(state.requests.length, 1);
  assert.equal(first, second);
  const last = ask("client_id=b");
  await sleep(50);
  await outside.api.setEnabled(false);
  await last;
  await sleep(200);
  await outside.api.setEnabled(true);
  assert.deepEqual(state.requests, []);
});
