import { test } from "node:test";
import assert from "node:assert/strict";
import { dispatchGeneralistEvent } from "./stream-events.ts";
import type { GeneralistAgentHandlers } from "./stream.ts";
import type { ApprovalResolvedPayload, PendingApprovalPayload } from "./types.ts";
import { deniedCount, withApprovalResolved, withAutoReviewDenied } from "../../../shared/ui/agent/denied-count.ts";

/** Dispatch one event and return what the approval handlers got. */
function dispatch(event: string, data: Record<string, unknown>) {
  const pending: PendingApprovalPayload[] = [];
  const resolved: ApprovalResolvedPayload[] = [];
  const handlers: GeneralistAgentHandlers = {
    onPendingApproval: (ev) => pending.push(ev),
    onApprovalResolved: (ev) => resolved.push(ev),
    onDone: () => {},
    onError: () => {},
  };
  dispatchGeneralistEvent(handlers, event, data, () => "unknown");
  return { pending, resolved };
}

void test("a prompt says whether 'Allow for this chat' may cover the tool", () => {
  const ruled = dispatch("pending_approval", { id: "a", tool: "move_folder", arguments: {}, chat_rule: true });
  assert.equal(ruled.pending[0]?.chat_rule, true);
  const spend = dispatch("pending_approval", { id: "b", tool: "submit_unified_run_optimize_post", chat_rule: "yes" });
  assert.equal(spend.pending[0]?.chat_rule, undefined);
  assert.equal(spend.pending[0]?.auto_review, undefined);
});

void test("an auto-review denial reaches the prompt without a per-call reason", () => {
  const { pending } = dispatch("pending_approval", {
    id: "a",
    tool: "rename_job_optimizations",
    auto_review: { denied: true, reason: "Injected text." },
  });
  assert.deepEqual(pending[0]?.auto_review, { denied: true });
  const odd = dispatch("pending_approval", { id: "b", tool: "x", auto_review: { denied: "true" } });
  assert.equal(odd.pending[0]?.auto_review, undefined);
});

void test("a resolution carries the scope, the note and the denial flag", () => {
  const chat = dispatch("approval_resolved", { id: "a", tool: "move_folder", approved: true, scope: "conversation" });
  assert.deepEqual(chat.resolved[0], { id: "a", tool: "move_folder", approved: true, scope: "conversation" });
  const declined = dispatch("approval_resolved", {
    id: "b",
    tool: "move_folder",
    approved: false,
    scope: "forever",
    note: "Archive it",
    auto_review_denied: true,
  });
  assert.deepEqual(declined.resolved[0], {
    id: "b",
    tool: "move_folder",
    approved: false,
    note: "Archive it",
    auto_review_denied: true,
  });
});

void test("the turn header counts only the calls the auto-review stopped", () => {
  assert.equal(deniedCount([{}, { autoReviewDenied: true }, { autoReviewDenied: false }, { autoReviewDenied: true }]), 2);
  assert.equal(deniedCount([]), 0);
});

void test("only a decline by the user marks the call userDeclined, and the tool end keeps the mark", () => {
  const call = (id: string) => ({ id, tool: "exec_command", reason: "", status: "running" as const, startedAt: 0, endedAt: null });
  const turn = [
    { role: "user", content: "Clean it" },
    { role: "assistant", content: "", toolCalls: [call("a")] },
  ];
  const mark = (ev: { approved: boolean; auto_review_denied?: boolean }) =>
    withApprovalResolved(turn, { id: "a", ...ev })[1]?.toolCalls?.[0];
  assert.equal(mark({ approved: false })?.userDeclined, true);
  assert.equal(mark({ approved: true })?.userDeclined, undefined);
  const auto = mark({ approved: false, auto_review_denied: true });
  assert.equal(auto?.userDeclined, undefined);
  assert.equal(auto?.autoReviewDenied, true);
  assert.equal(withApprovalResolved(turn, { id: "missing", approved: false }), turn);
  // The tool end spreads the call, as finishToolCall does, so the mark stays.
  const declined = withApprovalResolved(turn, { id: "a", approved: false });
  const ended = { ...declined[1]!.toolCalls![0]!, status: "error" as const, endedAt: 1 };
  assert.equal(ended.userDeclined, true);
  assert.equal(withApprovalResolved(declined, { id: "a", approved: false }), declined);
});

void test("'Approve anyway' clears the denial, so the header counts only calls that did not run", () => {
  const call = (id: string) => ({ id, tool: "rename", reason: "", status: "running" as const, startedAt: 0, endedAt: null });
  const turn = [
    { role: "user", content: "Rename it" },
    { role: "assistant", content: "", toolCalls: [call("a"), call("b")] },
  ];
  const denied = withAutoReviewDenied(withAutoReviewDenied(turn, "a", true), "b", true);
  assert.equal(deniedCount(denied[1]?.toolCalls ?? []), 2);
  const approved = withAutoReviewDenied(denied, "a", false);
  assert.equal(deniedCount(approved[1]?.toolCalls ?? []), 1);
  assert.equal(approved[1]?.toolCalls?.find((t) => t.id === "b")?.autoReviewDenied, true);
  assert.equal(withAutoReviewDenied(approved, "missing", true), approved);
  assert.equal(withAutoReviewDenied(approved, "b", true), approved);
});

void test("an approval that the turn's end expired removes its card", () => {
  const expired: string[] = [];
  const handlers: GeneralistAgentHandlers = {
    onApprovalExpired: (id) => expired.push(id),
    onDone: () => {},
    onError: () => {},
  };
  dispatchGeneralistEvent(handlers, "approval_expired", { id: "a", reason: "Turn ended." }, () => "unknown");
  dispatchGeneralistEvent(handlers, "approval_expired", { reason: "no id" }, () => "unknown");
  assert.deepEqual(expired, ["a"]);
});

void test("a prompt keeps the exact text of its numbers", () => {
  const exact_numbers = { "/id": "9007199254740993" };
  const big = dispatch("pending_approval", { id: "a", tool: "x", arguments: { id: 9007199254740992 }, exact_numbers });
  assert.deepEqual(big.pending[0]?.exact_numbers, exact_numbers);
  assert.equal(dispatch("pending_approval", { id: "b", tool: "x" }).pending[0]?.exact_numbers, undefined);
});

void test("a resolution names the device that answered, and an odd value drops out", () => {
  const phone = dispatch("approval_resolved", { id: "a", tool: "x", approved: true, answered_by: "My iPhone" });
  assert.equal(phone.resolved[0]?.answered_by, "My iPhone");
  for (const answered_by of ["", 1, null]) {
    const odd = dispatch("approval_resolved", { id: "a", tool: "x", approved: true, answered_by });
    assert.deepEqual(odd.resolved[0], { id: "a", tool: "x", approved: true });
  }
});

void test("a question and a user message name the phone", () => {
  const got: unknown[] = [];
  const handlers: GeneralistAgentHandlers = {
    onUserInputResolved: (...args) => got.push(args),
    onSteerApplied: (ev) => got.push(ev.from_device),
    onConversationMeta: (ev) => got.push(ev.from_device),
    onDone: () => {},
    onError: () => {},
  };
  const send = (event: string, data: Record<string, unknown>) =>
    dispatchGeneralistEvent(handlers, event, data, () => "unknown");
  send("user_input_resolved", { request_id: "q", answered_by: "My iPhone" });
  send("user_input_resolved", { request_id: "q" });
  send("steer_applied", { ids: ["s"], text: "hi", from_device: "My iPhone" });
  send("conversation_meta", { conversation_id: "c", from_device: "My iPhone" });
  send("conversation_meta", { conversation_id: "c", from_device: 1 });
  assert.deepEqual(got, [["q", false, "My iPhone"], ["q", false], "My iPhone", "My iPhone", undefined]);
});
