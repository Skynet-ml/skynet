/** Send with files, steer, queue, model, mode and permission changes. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import type { ChatSnapshot } from "../src/index.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

type View = Awaited<ReturnType<typeof run.open>>;
const latest = (view: View): ChatSnapshot | undefined =>
  view.updates.flatMap((update) => (update.type === "snapshot" || update.type === "chat" ? [update.snapshot as ChatSnapshot] : [])).at(-1);
const queued = (view: View, count: number) => view.until(() => (latest(view)?.queued.length === count ? latest(view)!.queued : undefined), `${count} queued`);

const png = { name: "dot.png", mimeType: "image/png", data: Uint8Array.from(Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64")) };

test("an image reaches the CLI as a picture, a file as a path", async () => {
  const view = await run.open("files");
  await run.chat.turns.send("files", {
    messageId: "m1",
    text: "[[blocks]]",
    attachments: [png, { name: "הערות.txt", mimeType: "text/plain", data: new TextEncoder().encode("hello") }],
  });
  await view.ends(1);
  assert.match(view.reply(), /image\(image\/png,iVBORw0/);
  assert.match(view.reply(), /\.txt/);
  if (process.env["DUMP"]) console.log(view.reply());
  await assert.rejects(run.chat.turns.send("files", { messageId: "m2", text: "x", attachments: [{ name: "empty.txt", mimeType: "text/plain", data: new Uint8Array() }] }));
});

test("the same message id sends one message", async () => {
  const view = await run.open("same");
  for (let index = 0; index < 2; index++) await run.chat.turns.send("same", { messageId: "m1", text: "[[say:only]]", attachments: [png] });
  await view.ends(1);
  await new Promise((resolve) => setTimeout(resolve, 1_000));
  assert.equal(view.reply().match(/only/g)?.length, 1);
  assert.equal(latest(view)?.queued.length, 0);
});

test("queue: edit, cancel, and run after the turn", async () => {
  const view = await run.open("queue");
  await view.send("[[say:first]][[sleep:3000]]");
  await view.said(/first/);
  await view.send("[[say:second]]");
  await view.send("[[say:third]]");
  const [second, third] = await queued(view, 2);
  await run.chat.turns.editQueued("queue", second!.turnId, "[[say:edited]]");
  await run.chat.turns.cancelQueued("queue", third!.turnId);
  await queued(view, 1);
  await view.said(/edited/);
  await view.ends(2);
  assert.doesNotMatch(view.reply(), /second|third/);
  await assert.rejects(run.chat.turns.cancelQueued("queue", second!.turnId), { code: "refused" });
  await assert.rejects(run.chat.turns.editQueued("queue", second!.turnId, "late"), { code: "refused" });
});

test("stop holds the queue and resumeQueue runs it", async () => {
  const view = await run.open("hold");
  await view.send("[[say:first]][[sleep:60000]]");
  await view.said(/first/);
  await view.send("[[say:second]]");
  await queued(view, 1);
  await run.chat.turns.stop("hold");
  await view.ends(1);
  await view.until(() => (latest(view)?.queued[0]?.held ? true : undefined), "held");
  await new Promise((resolve) => setTimeout(resolve, 1_000));
  assert.doesNotMatch(view.reply(), /second/);
  await run.chat.turns.resumeQueue("hold");
  await view.said(/second/);
});

for (const delivery of ["steer", "restart"] as const) {
  test(`${delivery} reaches the CLI before the running turn would end`, async () => {
    const view = await run.open(delivery);
    await view.send("[[say:first]][[sleep:60000]][[say:never]]");
    await view.said(/first/);
    await view.send("[[say:second]]", delivery);
    await view.said(/second/);
    assert.doesNotMatch(view.reply(), /never/);
  });
}

test("setModel changes the model and options, and moves the chat to another account", async () => {
  const view = await run.open("model");
  await view.send("[[state]]");
  await view.said(/state=agent-a,build,small,low/);
  await view.ends(1);
  await run.chat.turns.setModel("model", { account: "turns_a", model: "large", options: { effort: "high" } });
  await view.send("[[state]]");
  await view.said(/state=agent-a,build,large,high/);
  await view.ends(2);
  await run.chat.turns.setModel("model", { account: "turns_b", model: "default" });
  await view.send("[[state]][[blocks]]");
  await view.said(/state=agent-b/);
  await view.ends(3);
  assert.equal((await run.chat.threads.list()).find((entry) => entry.id === "model")?.model.account, "turns_b");
  if (process.env["DUMP"]) console.log(view.reply());
  await assert.rejects(run.chat.turns.setModel("model", { account: "nobody", model: "x" }), { code: "refused" });
});

test("setModel to another account is refused while a turn runs", async () => {
  const view = await run.open("busy");
  await view.send("[[say:first]][[sleep:60000]]");
  await view.said(/first/);
  await assert.rejects(run.chat.turns.setModel("busy", { account: "turns_b", model: "default" }), { code: "refused" });
  await run.chat.turns.stop("busy");
});

test("setInteractionMode plan reaches the CLI and goes back", async () => {
  const view = await run.open("plan");
  await run.chat.turns.setInteractionMode("plan", "plan");
  await view.send("[[state]]");
  await view.said(/state=agent-a,plan/);
  await view.ends(1);
  await run.chat.turns.setInteractionMode("plan", "default");
  await view.send("[[state]]");
  await view.said(/state=agent-a,build/);
});

test("setInteractionMode plan is refused for a CLI without it", async () => {
  await run.chat.threads.create({ id: "noplan", folder: run.folder, title: "x", model: { account: "pi", model: "default" }, permissionMode: "approval-required" });
  await assert.rejects(run.chat.turns.setInteractionMode("noplan", "plan"), { code: "unsupported" });
});

test("setPermissionMode decides whether the CLI must ask", async () => {
  const view = await run.open("permission");
  await assert.rejects(run.chat.turns.setPermissionMode("permission", undefined as never), { code: "invalid" });
  await run.chat.turns.setPermissionMode("permission", "full-access");
  await view.send("[[tool:one]]");
  await view.said(/one=yes/);
  await view.ends(1);
  assert.equal(view.frames().some((frame) => frame.event === "pending_approval"), false);
  await run.chat.turns.setPermissionMode("permission", "approval-required");
  await view.send("[[tool:two]]");
  await run.chat.approvals.answerApproval("permission", { requestId: (await view.frame("pending_approval")).id, decision: "decline" });
  await view.said(/two=no/);
});

test("stopSubagent refuses an unknown subagent", async () => {
  await run.open("subagent");
  await assert.rejects(run.chat.turns.stopSubagent("subagent", "nobody"), { code: "not_found" });
});
