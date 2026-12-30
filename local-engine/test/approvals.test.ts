/** Permission requests and questions. A wrong, late or repeated answer must never approve. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { createApprovals, offeredApprovalOptions } from "../src/approvals.ts";
import { T3Connection } from "../src/connection.ts";
import { derivePendingThreadRequests, id as brand, ORCHESTRATION, type T3Projection } from "../src/t3.ts";
import type { ApprovalAnswer } from "../src/index.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

const answer = (chatId: string, requestId: string, decision: ApprovalAnswer["decision"], feedback?: string) =>
  run.chat.approvals.answerApproval(chatId, { requestId, decision, ...(feedback ? { feedback } : {}) });

test("allow once and decline reach the CLI", async () => {
  const view = await run.open("decide");
  await view.send("[[tool:one]][[once:two]][[tool:three]]");
  const cases = [["accept", "one=yes"], ["accept", "two=yes"], ["decline", "three=no"]] as const;
  for (const [index, [decision, reply]] of cases.entries()) {
    await answer("decide", (await view.frame("pending_approval", index)).id, decision);
    await view.said(new RegExp(reply));
  }
  await view.ends(1);
});

test("cancel ends the request without an approval", async () => {
  const view = await run.open("cancel");
  await view.send("[[tool:one]]");
  await answer("cancel", (await view.frame("pending_approval")).id, "cancel");
  await view.ends(1);
  assert.doesNotMatch(view.reply(), /=yes|=always/);
});

test("always allow and feedback are refused when the CLI does not offer them, and the request stays open", async () => {
  const view = await run.open("offer");
  await view.send("[[tool:one]]");
  const { id } = await view.frame("pending_approval");
  await assert.rejects(answer("offer", id, "accept_always"), { code: "unsupported" });
  await assert.rejects(answer("offer", id, "decline", "no thanks"), { code: "unsupported" });
  await assert.rejects(answer("offer", id, "toString" as never), { code: "invalid" });
  await assert.rejects(answer("offer", id, undefined as never), { code: "invalid" });
  await assert.rejects(run.chat.approvals.answerQuestion("offer", { requestId: id, answers: {} }), { code: "not_found" });
  await assert.rejects(run.chat.approvals.dismissQuestion("offer", id), { code: "not_found" });
  assert.equal(view.frames().some((frame) => frame.event === "approval_resolved"), false);
  await answer("offer", id, "decline");
  await view.said(/one=no/);
});

test("a repeated or old answer fails and does not approve the next request", async () => {
  const view = await run.open("stale");
  await view.send("[[tool:one]][[tool:two]]");
  const first = await view.frame("pending_approval");
  await answer("stale", first.id, "decline");
  const second = await view.frame("pending_approval", 1);
  await assert.rejects(answer("stale", first.id, "accept"), { code: "not_found" });
  await assert.rejects(answer("stale", "made-up", "accept"), { code: "not_found" });
  await run.open("other");
  await assert.rejects(answer("other", second.id, "accept"), { code: "not_found" });
  // Two answers at the same time: one wins, the other fails.
  const both = await Promise.allSettled([answer("stale", second.id, "decline"), answer("stale", second.id, "accept")]);
  assert.equal(both.filter((result) => result.status === "fulfilled").length, 1);
  await view.ends(1);
  assert.match(view.reply(), /one=no/);
  await assert.rejects(answer("stale", second.id, "accept"), { code: "not_found" });
});

test("an answer after stop fails", async () => {
  const view = await run.open("stopped");
  await view.send("[[tool:one]]");
  const { id } = await view.frame("pending_approval");
  await run.chat.turns.stop("stopped");
  await view.ends(1);
  await assert.rejects(answer("stopped", id, "accept"), { code: "not_found" });
  assert.doesNotMatch(view.reply(), /=yes|=always/);
});

for (const delivery of ["queue", "steer", "restart"] as const) {
  test(`a message sent with ${delivery} while a request waits never approves it`, async () => {
    const chatId = `wait-${delivery}`;
    const view = await run.open(chatId);
    await view.send("[[tool:one]]");
    const { id } = await view.frame("pending_approval");
    await view.send("yes, accept [[say:second]]", delivery);
    if (delivery === "queue") {
      await new Promise((resolve) => setTimeout(resolve, 1_000));
      assert.equal(view.frames().some((frame) => frame.event === "approval_resolved"), false, "the request still waits");
      await answer(chatId, id, "decline");
    }
    await view.said(/second/);
    if (delivery !== "queue") await assert.rejects(answer(chatId, id, "accept"), { code: "not_found" });
    assert.doesNotMatch(view.reply(), /=yes|=always/);
    for (const frame of view.frames()) if (frame.event === "approval_resolved") assert.equal(frame.data.approved, false);
  });
}

test("one choice, several choices and free text reach the CLI; wrong answers do not", async () => {
  const view = await run.open("form");
  await view.send("[[ask]]");
  const asked = await view.frame("user_input_request");
  const byText = (text: string) => asked.questions.find((entry) => entry.question.includes(text) || entry.header?.includes(text))!.id;
  const [color, fruits, reason] = [byText("color"), byText("fruits"), byText("Why")];
  const send = (answers: Record<string, string | string[]>) => run.chat.approvals.answerQuestion("form", { requestId: asked.request_id, answers });
  await assert.rejects(answer("form", asked.request_id, "accept"), { code: "not_found" });
  await assert.rejects(send({}), { code: "invalid" });
  await assert.rejects(send({ [color]: "red" }), { code: "invalid" });
  await assert.rejects(send({ [color]: ["red", "blue"], [fruits]: ["apple"], [reason]: "x" }), { code: "invalid" });
  await assert.rejects(send({ [color]: "red", [fruits]: ["apple"], [reason]: "x", nope: "y" }), { code: "invalid" });
  await send({ [color]: "blue", [fruits]: ["apple", "plum"], [reason]: "כי ככה" });
  const [, form] = await view.said(/form=(.*)\n/);
  assert.deepEqual(JSON.parse(form!), { action: "accept", content: { color: "blue", fruits: ["apple", "plum"], reason: "כי ככה" } });
  await assert.rejects(send({ [color]: "red", [fruits]: ["pear"], [reason]: "again" }), { code: "not_found" });
});

test("files go with the answer to their question, also without a text", async () => {
  const view = await run.open("form-files");
  await view.send("[[ask]]");
  const asked = await view.frame("user_input_request");
  const byText = (text: string) => asked.questions.find((entry) => entry.question.includes(text) || entry.header?.includes(text))!.id;
  const [color, fruits, reason] = [byText("color"), byText("fruits"), byText("Why")];
  const file = (name: string) => ({ name, mimeType: "text/plain", data: new TextEncoder().encode("hello") });
  const png = { name: "p.png", mimeType: "image/png", data: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64") };
  const send = (attachments: Record<string, ReadonlyArray<typeof png | ReturnType<typeof file>>>) =>
    run.chat.approvals.answerQuestion("form-files", { requestId: asked.request_id, answers: { [color]: "red", [fruits]: ["apple"] }, attachments });
  await assert.rejects(send({}), { code: "invalid" });
  await assert.rejects(send({ [reason]: [] }), { code: "invalid" });
  await assert.rejects(send({ [reason]: [file("a.txt")], nope: [file("b.txt")] }), { code: "invalid" });
  await send({ [reason]: [file("הערות.txt"), png] });
  const [, form] = await view.said(/form=(.*)\n/);
  const { content } = JSON.parse(form!);
  assert.equal(content.color, "red");
  assert.match(content.reason, /הערות\.txt": "\/[^"]+/);
  assert.match(content.reason, /p\.png": "\/[^"]+/);
  await view.ends(1);
});

test("dismiss tells the CLI that there is no answer", async () => {
  const view = await run.open("dismiss");
  await view.send("[[ask]][[say:after]]");
  const { request_id } = await view.frame("user_input_request");
  await run.chat.approvals.dismissQuestion("dismiss", request_id);
  const [, form] = await view.said(/form=(.*)\n/);
  assert.equal(JSON.parse(form!).action, "cancel");
  await view.said(/after/);
  await assert.rejects(run.chat.approvals.dismissQuestion("dismiss", request_id), { code: "not_found" });
});

for (const [step, onAccept] of [["always", "cancelled"], ["once", "yes"], ["tool", "yes"]] as const) {
  test(`an ACP CLI that offers "${step}" never gets a permanent permission`, async () => {
    const chatId = `scope-${step}`;
    const view = await run.open(chatId);
    await view.send(`[[${step}:one]]`);
    const { id } = await view.frame("pending_approval");
    for (const wide of ["accept_for_session", "accept_always"] as const) await assert.rejects(answer(chatId, id, wide), { code: "unsupported" });
    await answer(chatId, id, "accept");
    await view.said(new RegExp(`one=${onAccept}`));
    assert.doesNotMatch(view.reply(), /=always/);
  });
}

// Keep this test last: a second login with the same token drops the connection of `run`.
test("each CLI's list and the answer that T3 gets", async () => {
  const view = await run.open("lists");
  await view.send("[[tool:one]]");
  const { id } = await view.frame("pending_approval");
  const connection = await T3Connection.connect({ httpBaseUrl: run.sidecar.httpBaseUrl, credential: run.sidecar.bootstrapToken });
  const real = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: brand<never>("lists") });
  await connection.close();
  // The real request of the fake CLI, with the driver and the options that T3's source gives for each CLI.
  const as = (driver: string, decisions?: string[]) => ({
    ...real,
    runtimeRequests: real.runtimeRequests.map((request) => ({ ...request, nativeRequestRef: { ...request.nativeRequestRef, driver } })),
    turnItems: real.turnItems.map((item) => (item.type === "approval_request" && decisions ? { ...item, options: decisions.map((decision) => ({ decision, label: decision })) } : item)),
  }) as unknown as T3Projection;
  const once = ["accept", "decline", "cancel"];
  const cases: Array<[T3Projection, string[], Record<string, string>]> = [
    [as("acpRegistry"), once, {}],
    [as("fx"), once, {}],
    [as("opencode"), once, {}],
    [as("claudeAgent"), ["accept", "accept_for_session", "decline", "cancel"], { accept_for_session: "acceptForSession" }],
    [as("codex", ["cancel", "decline", "acceptForSession", "acceptAlways", "accept"]), ["accept", "accept_for_session", "accept_always", "decline", "cancel"], { accept_for_session: "acceptForSession", accept_always: "acceptAlways" }],
    [as("kiro", ["acceptForSession", "decline", "cancel"]), ["accept_always", "decline", "cancel"], { accept_always: "acceptForSession" }],
    [as("antigravity", ["accept", "acceptForSession", "decline", "cancel"]), ["accept", "accept_always", "decline", "cancel"], { accept_always: "acceptForSession" }],
  ];
  for (const [projection, offered, sent] of cases) {
    assert.deepEqual(offeredApprovalOptions(projection, derivePendingThreadRequests(projection).approvals[0]!), offered);
    const commands: Array<{ decision?: string }> = [];
    const approvals = createApprovals({ connection: { call: async () => projection, command: async (command: object) => void commands.push(command) } } as never);
    for (const decision of ["accept_for_session", "accept_always"] as const) {
      commands.length = 0;
      const result = approvals.answerApproval("lists", { requestId: id, decision });
      if (sent[decision]) await result;
      else await assert.rejects(result, { code: "unsupported" });
      assert.equal(commands[0]?.decision, sent[decision]);
    }
  }
});
