/** Home screen widgets: an agent writes them with T3's own tools, and the requests of the user are kept until it did. */
import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { openLocalChat, type HomeWidgetsState, type LocalChat, type Sidecar } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions, watch } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;
let stateFile: string;

const open = () => openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, stateFile });

before(async () => {
  const baseDir = makeBaseDir();
  sidecar = await startSidecar(sidecarOptions(baseDir));
  folder = join(baseDir, "project");
  stateFile = join(baseDir, "adapter-state.json");
  mkdirSync(folder);
  chat = await open();
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

/** The state that the settings screen shows. */
async function state(fits: (state: HomeWidgetsState) => boolean, what: string): Promise<HomeWidgetsState> {
  let last: HomeWidgetsState | undefined;
  const stop = chat.homeWidgets.watch((next) => void (last = next), assert.ifError);
  try {
    for (let tries = 0; tries < 300; tries++) {
      if (last && fits(last)) return last;
      await sleep(100);
    }
    throw new Error(`No ${what}. Got ${JSON.stringify(last)}`);
  } finally {
    stop();
  }
}

const create = (id: string) =>
  chat.threads.create({ id, folder, title: id, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
const use = (tool: string, input: object) => `[[t3:${tool} ${Buffer.from(JSON.stringify(input)).toString("base64")}]]`;
const text = (value: string) => [{ type: "text", text: value }];

/** Lets the agent use the tool that it asks for. `index` counts the questions of the chat. */
async function allow(chatId: string, index = 0) {
  const view = watch(chat, chatId);
  const { id: requestId } = await view.frame("pending_approval", index);
  await chat.approvals.answerApproval(chatId, { requestId, decision: "accept" });
  await view.frame("turn_end", index);
  view.stop();
}

test("a widget that the user asks for shows as work, then as a widget with its chat", async () => {
  await chat.homeWidgets.track({ kind: "new", chatId: "maker", request: "open pull requests" });
  const asked = await state(({ inWork }) => inWork.length === 1, "request");
  assert.deepEqual(asked.inWork.map(({ request, chatId, failure }) => ({ request, chatId, failure })), [{ request: "open pull requests", chatId: "maker", failure: null }]);

  await create("maker");
  await chat.turns.send("maker", { messageId: "m1", text: use("t3_widget_set", { title: "Pull requests", elements: [...text("3 open"), { type: "gauge", label: "Done", value: 0.5 }] }) });
  await allow("maker");
  const made = await state(({ widgets, inWork }) => widgets.length === 1 && inWork.length === 0, "widget");
  const [widget] = made.widgets;
  assert.equal(widget!.title, "Pull requests");
  assert.deepEqual(widget!.elements, [{ type: "text", text: "3 open" }, { type: "gauge", label: "Done", value: 0.5 }]);
  assert.deepEqual(widget!.chat, { id: "maker", title: "maker" });
  assert.equal(widget!.busy, null);
  assert.equal(widget!.failure, null);
});

test("refresh now works in the widget's chat, keeps the last data when the agent writes nothing, and then takes new data", async () => {
  const before = (await state(({ widgets }) => widgets.length === 1, "widget")).widgets[0]!;
  await chat.homeWidgets.refresh(before.id, "maker", "[[sleep:1500]][[say:I did nothing]]");
  await state(({ widgets }) => widgets[0]?.busy === "refreshing", "refresh");
  const failed = (await state(({ widgets }) => widgets[0]?.failure !== null, "failure")).widgets[0]!;
  assert.equal(failed.failure, "not_written");
  assert.equal(failed.busy, null);
  assert.deepEqual([failed.elements, failed.refreshedAt], [before.elements, before.refreshedAt]);

  await chat.homeWidgets.refresh(before.id, "maker", use("t3_widget_set", { id: before.id, title: "Pull requests", elements: text("2 open") }));
  await state(({ widgets }) => widgets[0]?.busy === "refreshing" && widgets[0].failure === null, "second refresh");
  const view = watch(chat, "maker");
  const { id: requestId } = await view.frame("pending_approval");
  await chat.approvals.answerApproval("maker", { requestId, decision: "accept" });
  view.stop();
  const fresh = (await state(({ widgets }) => widgets[0]?.busy === null && widgets[0].failure === null, "new data")).widgets[0]!;
  assert.deepEqual(fresh.elements, text("2 open"));
  assert.ok(Date.parse(fresh.refreshedAt) > Date.parse(before.refreshedAt));
});

test("a request that the agent did not do stays after a restart, until the user takes it off the list", async () => {
  await chat.homeWidgets.track({ kind: "new", chatId: "stopped", request: "the last test run" });
  await create("stopped");
  await chat.turns.send("stopped", { messageId: "s1", text: "[[sleep:60000]]" });
  await sleep(1000);
  await chat.turns.stop("stopped");
  await state(({ inWork }) => inWork[0]?.failure === "stopped", "stopped request");

  await chat.close();
  chat = await open();
  const kept = await state(({ inWork }) => inWork.length === 1, "kept request");
  assert.deepEqual([kept.inWork[0]!.request, kept.inWork[0]!.failure], ["the last test run", "stopped"]);
  await chat.homeWidgets.dismiss(kept.inWork[0]!.id);
  await state(({ inWork }) => inWork.length === 0, "empty list");
});

test("the user removes a widget, and a change without a widget id is refused", async () => {
  await assert.rejects(chat.homeWidgets.track({ kind: "changing", chatId: "maker", request: "x" }), { code: "invalid" });
  const [widget] = (await state(({ widgets }) => widgets.length === 1, "widget")).widgets;
  await assert.rejects(chat.homeWidgets.refresh(widget!.id, "no-such-chat", "x"), { code: "not_found" });
  await chat.homeWidgets.remove(widget!.id);
  await state(({ widgets }) => widgets.length === 0, "removal");
});

test("taps change a checklist and a counter, a tap on something that moved does nothing, and a tap does not end a refresh", async () => {
  await chat.homeWidgets.track({ kind: "new", chatId: "tapper", request: "a list" });
  await create("tapper");
  const elements = [
    { type: "list", toggleable: true, items: [{ text: "Milk", done: false }, { text: "Bread" }] },
    { type: "counter", label: "Cups", value: 2, step: 2 },
    { type: "row", items: [
      { type: "button", label: "Open", action: { type: "url", url: "https://example.com/" } },
      { type: "button", label: "Again", action: { type: "prompt", text: "[[say:again]]" } },
      { type: "button", label: "Run", action: { type: "runTask", scheduledTaskId: "task-1" } },
    ] },
  ];
  await chat.turns.send("tapper", { messageId: "t1", text: use("t3_widget_set", { title: "Shopping", elements }) });
  await allow("tapper");
  const widget = (await state(({ widgets }) => widgets.length === 1, "widget")).widgets[0]!;
  assert.deepEqual(widget.elements, [
    ...elements.slice(0, 2),
    { type: "row", items: [
      { type: "button", label: "Open", action: { type: "url", url: "https://example.com/" } },
      { type: "button", label: "Again", action: { type: "prompt", text: "[[say:again]]" } },
      { type: "button", label: "Run", action: { type: "task", taskId: "task-1" } },
    ] },
  ]);

  await chat.homeWidgets.refresh(widget.id, "tapper", "[[sleep:3000]]");
  await state(({ widgets }) => widgets[0]?.busy === "refreshing", "refresh");
  assert.equal(await chat.homeWidgets.edit(widget.id, { type: "item", element: 0, item: 0, text: "Milk", done: true }), true);
  assert.equal(await chat.homeWidgets.edit(widget.id, { type: "counter", element: 1, label: "Cups", value: 4 }), true);
  assert.equal(await chat.homeWidgets.edit(widget.id, { type: "counter", element: 1, label: "Glasses", value: 9 }), false);
  const tapped = (await state(({ widgets }) => JSON.stringify(widgets[0]?.elements).includes('"value":4'), "taps")).widgets[0]!;
  assert.equal(tapped.busy, "refreshing");
  assert.deepEqual(tapped.elements.slice(0, 2), [
    { type: "list", toggleable: true, items: [{ text: "Milk", done: true }, { text: "Bread" }] },
    { type: "counter", label: "Cups", value: 4, step: 2 },
  ]);
  assert.equal((await state(({ widgets }) => widgets[0]?.failure !== null, "end")).widgets[0]!.failure, "not_written");

  await assert.rejects(chat.homeWidgets.ask("no-such-chat", "x"), { code: "not_found" });
  await chat.homeWidgets.ask("tapper", "[[say:again]]");
  assert.equal((await state(({ widgets }) => widgets.length === 1, "widget")).widgets[0]!.failure, "not_written");
});
