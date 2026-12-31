import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { randomUUID } from "node:crypto";
import { eventually, startFakeAccounts, type FakeAccounts } from "../fake/providers-setup.ts";
import type { T3Connection } from "../src/connection.ts";
import { openPty } from "../src/pty.ts";
import { WS_METHODS } from "../src/t3.ts";
import type { TerminalSession } from "../src/types.ts";
import { FAKE_ACCOUNT } from "./harness.ts";

let fake: FakeAccounts;
const chatId = randomUUID();
before(async () => {
  fake = await startFakeAccounts();
  await fake.chat.threads.create({ id: chatId, folder: fake.project, title: "t", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
});
after(() => fake?.stop());

function open(terminalId: string) {
  const seen = { text: "", exits: [] as (number | null)[] };
  const session = fake.chat.terminal.open({ chatId, terminalId, columns: 90, rows: 20 }, (output) => {
    if (output.type === "data") seen.text += output.data;
    else if (output.type === "exit") seen.exits.push(output.code);
  });
  return { seen, session, has: (text: string) => eventually(() => (seen.text.includes(text) ? true : undefined), `${text} in ${JSON.stringify(seen.text)}`) };
}

test("a shell opens in the chat folder, takes input and a new size, and gives its exit code", async () => {
  const { seen, session, has } = open("one");
  const terminal = await session;
  await has("$ ");
  await terminal.write("");
  await terminal.write("echo at-$(pwd); stty size\r");
  await has(`at-${fake.project}`);
  await has("20 90");
  await terminal.resize(101, 33);
  await terminal.write("stty size\r");
  await has("33 101");
  await terminal.write("exit 7\r");
  await eventually(() => seen.exits[0], "exit");
  assert.deepEqual(seen.exits, [7]);
});

test("the shell has T3's own project variables", async () => {
  const { session, has } = open("variables");
  const terminal = await session;
  await has("$ ");
  await terminal.write("echo root-$T3CODE_PROJECT_ROOT-[$T3CODE_WORKTREE_PATH]\r");
  await has(`root-${fake.project}-[]`);
  await terminal.close();
});

test("detach keeps the shell, a second open shows its old output, close ends it", async () => {
  const first = open("two");
  const terminal = await first.session;
  await first.has("$ ");
  await terminal.write("MARK=kept; echo first-$MARK\r");
  await first.has("first-kept");
  terminal.detach();
  const second = open("two");
  const again = await second.session;
  await second.has("first-kept");
  await again.write("echo second-$MARK\r");
  await second.has("second-kept");
  assert.ok(!first.seen.text.includes("second-kept"));
  await again.close();
  await eventually(() => (second.seen.exits.length > 0 ? true : undefined), "exit after close");
  assert.deepEqual(first.seen.exits, []);
  const third = open("two");
  const fresh = await third.session;
  await third.has("$ ");
  await fresh.write("echo new-[$MARK]\r");
  await third.has("new-[]");
  assert.ok(!third.seen.text.includes("first-kept"));
  await fresh.close();
});

test("clear drops the old output in the engine too, and the shell runs on", async () => {
  const first = open("clear");
  const terminal = (await first.session) as TerminalSession & { clear(): Promise<void> };
  await first.has("$ ");
  await terminal.write("MARK=kept; echo old-$MARK\r");
  await first.has("old-kept");
  await terminal.clear();
  // The view that is open clears its screen.
  await first.has("\x1bc");
  terminal.detach();
  const second = open("clear");
  const again = await second.session;
  await again.write("echo new-$MARK\r");
  await second.has("new-kept");
  assert.ok(!second.seen.text.includes("old-kept"));
  await again.close();
});

test("an unknown chat opens no terminal", async () => {
  await assert.rejects(fake.chat.terminal.open({ chatId: randomUUID(), terminalId: "x", columns: 80, rows: 24 }, () => {}), { code: "not_found" });
});

test("input waits for the first output, because T3 takes the terminal from a shell that still starts", async () => {
  const written: string[] = [];
  let show = (_data: string) => {};
  const connection = {
    call: async (tag: string, input: { data: string }) => void (tag === WS_METHODS.terminalWrite && written.push(input.data)),
    subscribe: (tag: string, _input: unknown, onItem: (event: unknown) => void) => {
      if (tag === WS_METHODS.terminalAttach) show = (data) => onItem({ type: "output", data });
      return () => {};
    },
  } as unknown as T3Connection;
  const terminal = await openPty(connection, { threadId: "t", terminalId: "one", cwd: "/", columns: 80, rows: 24 }, () => {});
  const writes = Promise.all([terminal.write("a"), terminal.write("b")]);
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.deepEqual(written, []);
  show("$ ");
  await writes;
  assert.deepEqual(written, ["a", "b"]);
  terminal.detach();
});

test("only a shell that asks for it stops when its chat is done", async () => {
  const opened: Array<Record<string, unknown>> = [];
  const connection = {
    call: async (tag: string, input: Record<string, unknown>) => void (tag === WS_METHODS.terminalOpen && opened.push(input)),
    subscribe: () => () => {},
  } as unknown as T3Connection;
  for (const extra of [{}, { stopOnSettle: true }])
    (await openPty(connection, { threadId: "t", terminalId: "one", cwd: "/", columns: 80, rows: 24, ...extra }, () => {})).detach();
  assert.deepEqual(opened.map((input) => input.stopOnSettle), [undefined, true]);
});

// The sandbox of these tests stops `ps`, with which T3 looks for a running command.
test("a view tells whether a command runs in its own shell, also one that started before", async () => {
  let list = (_event: unknown) => {};
  const connection = {
    call: async () => {},
    subscribe: (tag: string, _input: unknown, onItem: (event: unknown) => void) => {
      if (tag === WS_METHODS.subscribeTerminalMetadata) list = onItem;
      return () => {};
    },
  } as unknown as T3Connection;
  const seen: unknown[] = [];
  const terminal = await openPty(connection, { threadId: "t", terminalId: "one", cwd: "/", columns: 80, rows: 24 }, (output) => seen.push(output));
  const shell = (terminalId: string, hasRunningSubprocess: boolean, label = "Terminal 1") => ({ threadId: "t", terminalId, hasRunningSubprocess, label });
  list({ type: "snapshot", terminals: [shell("two", false), shell("one", true, "npm")] });
  assert.deepEqual(seen.splice(0), [{ type: "activity", running: true, command: "npm" }]);
  list({ type: "upsert", terminal: shell("one", true, "vim") });
  assert.deepEqual(seen.splice(0), [{ type: "activity", running: true, command: "vim" }]);
  list({ type: "upsert", terminal: shell("two", false) });
  assert.deepEqual(seen, []);
  list({ type: "upsert", terminal: shell("one", false) });
  assert.deepEqual(seen, [{ type: "activity", running: false }]);
  terminal.detach();
});
