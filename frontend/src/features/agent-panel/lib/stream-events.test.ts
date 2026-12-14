import { test } from "node:test";
import assert from "node:assert/strict";
import { dispatchGeneralistEvent, errorDetails } from "./stream-events.ts";
import type { GeneralistAgentHandlers } from "./stream.ts";

type Call = [name: string, ...args: unknown[]];

/** Handlers that record every call, in order. */
function recorder(): { calls: Call[]; handlers: GeneralistAgentHandlers } {
  const calls: Call[] = [];
  const record =
    (name: string) =>
    (...args: unknown[]) => {
      calls.push([name, ...args]);
    };
  return {
    calls,
    handlers: {
      onReasoningPatch: record("reasoning"),
      onThinkingSummary: record("thinkingSummary"),
      onPlan: record("plan"),
      onToolPending: record("toolPending"),
      onToolPendingClear: record("toolPendingClear"),
      onToolArgsPatch: record("toolArgsPatch"),
      onToolStart: record("toolStart"),
      onToolEnd: record("toolEnd"),
      onToolOutput: record("toolOutput"),
      onPendingApproval: record("pendingApproval"),
      onApprovalResolved: record("approvalResolved"),
      onMessagePatch: record("message"),
      onMessageReset: record("messageReset"),
      onConversationMeta: record("conversationMeta"),
      onConversationTitle: record("conversationTitle"),
      onDone: record("done"),
      onTurnStats: record("turnStats"),
      onError: record("error"),
      onCompactionStart: record("compactionStart"),
      onCompaction: record("compaction"),
      onCompactionError: record("compactionError"),
      onSteerApplied: record("steerApplied"),
      onMediaNotice: record("mediaNotice"),
    },
  };
}

function dispatch(events: [string, Record<string, unknown>][]): Call[] {
  const { calls, handlers } = recorder();
  for (const [event, data] of events) {
    dispatchGeneralistEvent(handlers, event, data, () => "unknown failure");
  }
  return calls;
}

test("text chunks reach the reasoning and reply handlers", () => {
  const calls = dispatch([
    ["reasoning_patch", { chunk: "hmm" }],
    ["message_patch", { chunk: "שלום" }],
    ["message_patch", {}],
  ]);
  assert.deepEqual(calls, [
    ["reasoning", "hmm"],
    ["message", "שלום"],
    ["message", ""],
  ]);
});

test("a reset retracts the streamed reply before the text is refiled as reasoning", () => {
  const calls = dispatch([
    ["message_patch", { chunk: "Let me check." }],
    ["message_reset", {}],
    ["reasoning_patch", { chunk: "Let me check.\n" }],
  ]);
  assert.deepEqual(calls, [
    ["message", "Let me check."],
    ["messageReset"],
    ["reasoning", "Let me check.\n"],
  ]);
});

test("a plan and thinking labels reach their handlers, blank ones never", () => {
  const calls = dispatch([
    ["plan", { text: " I'll fill the inputs. " }],
    ["plan", { text: "  " }],
    ["thinking_summary", { index: 1, text: "Picked pairs" }],
    ["thinking_summary", { index: "1", text: "Picked pairs" }],
    ["thinking_summary", { index: 2, text: "" }],
  ]);
  assert.deepEqual(calls, [
    ["plan", "I'll fill the inputs."],
    ["thinkingSummary", { index: 1, text: "Picked pairs" }],
  ]);
});

test("stats sent after done reach their handler, an empty block never", () => {
  const calls = dispatch([
    ["turn_stats", { stats: { cents: 3 } }],
    ["turn_stats", {}],
  ]);
  assert.deepEqual(calls, [["turnStats", { cents: 3 }]]);
});

test("tool events carry their fields and default the missing ones", () => {
  const calls = dispatch([
    ["tool_start", { id: "c1", tool: "list_models", reason: "why", arguments: { q: 1 } }],
    ["tool_end", { id: "c1", tool: "list_models", result: { ok: true } }],
    ["tool_start", {}],
  ]);
  assert.deepEqual(calls, [
    ["toolStart", { id: "c1", tool: "list_models", reason: "why", arguments: { q: 1 } }],
    ["toolEnd", { id: "c1", tool: "list_models", status: "ok", result: { ok: true } }],
    ["toolStart", { id: "", tool: "", reason: "", arguments: {} }],
  ]);
});

test("server-worded status lines never reach the panel", () => {
  assert.deepEqual(dispatch([["status_patch", { chunk: "הסוכן מפעיל כלי…" }]]), []);
});

test("approval events reach their handlers", () => {
  const calls = dispatch([
    ["pending_approval", { id: "c2", tool: "delete_job", arguments: { id: "j" } }],
    ["approval_resolved", { id: "c2", tool: "delete_job", approved: 1 }],
  ]);
  assert.deepEqual(calls, [
    ["pendingApproval", { id: "c2", tool: "delete_job", arguments: { id: "j" } }],
    ["approvalResolved", { id: "c2", tool: "delete_job", approved: true }],
  ]);
});

test("conversation metadata reaches its handler", () => {
  assert.deepEqual(dispatch([["conversation_meta", { conversation_id: "k", title: "T" }]]), [
    ["conversationMeta", { conversation_id: "k", title: "T" }],
  ]);
});

test("conversation metadata passes the saved user message id", () => {
  assert.deepEqual(
    dispatch([["conversation_meta", { conversation_id: "k", title: "T", user_message_id: 9 }]]),
    [["conversationMeta", { conversation_id: "k", title: "T", user_message_id: 9 }]],
  );
});

test("a steer passes its saved row id only when the server sends a number", () => {
  assert.deepEqual(
    dispatch([
      ["steer_applied", { ids: ["s1"], text: "less", message_id: 12 }],
      ["steer_applied", { ids: ["s2"], text: "more", message_id: "12" }],
    ]),
    [
      ["steerApplied", { ids: ["s1"], text: "less", message_id: 12 }],
      ["steerApplied", { ids: ["s2"], text: "more" }],
    ],
  );
});

test("a model title reaches its own handler, not the meta handler", () => {
  const ev = { conversation_id: "k", title: "New", cut_title: "Old" };
  assert.deepEqual(dispatch([["conversation_title", ev]]), [["conversationTitle", ev]]);
});

test("done reports the requested and the served model, blank ones as null", () => {
  const calls = dispatch([
    ["done", { assistant_message: "hi", model: "openrouter/auto", served_model: "vendor/m" }],
    ["done", { assistant_message: "hi", model: "", served_model: 7 }],
  ]);
  assert.deepEqual(calls, [
    [
      "done",
      { assistant_message: "hi", model: "openrouter/auto", served_model: "vendor/m", stats: null },
    ],
    ["done", { assistant_message: "hi", model: null, served_model: null, stats: null }],
  ]);
});

test("an error carries its code, and falls back to the generic text", () => {
  const calls = dispatch([
    ["error", { error: "no credit", code: "insufficient_funds" }],
    ["error", {}],
  ]);
  assert.deepEqual(calls, [
    ["error", "no credit", "insufficient_funds"],
    ["error", "unknown failure", undefined],
  ]);
});

test("an unknown event is ignored", () => {
  assert.deepEqual(dispatch([["turn_metadata", { allowed_tools: [] }]]), []);
});

test("a pending tool call reaches its handler, a nameless one never", () => {
  const calls = dispatch([
    ["tool_pending", { index: 0, tool: "update_wizard_state" }],
    ["tool_pending", { index: 1 }],
  ]);
  assert.deepEqual(calls, [["toolPending", { tool: "update_wizard_state", index: 0 }]]);
});

test("an artifact call's streamed content reaches its handler with the pending row's index", () => {
  const calls = dispatch([
    ["tool_pending", { index: 2, tool: "create_artifact" }],
    ["tool_args_patch", { index: 2, tool: "create_artifact", chunk: "<p>שלום" }],
    ["tool_args_patch", { index: 2, tool: "create_artifact", chunk: "" }],
    ["tool_args_patch", { tool: "create_artifact", chunk: "no index" }],
    ["tool_args_patch", { index: 2, tool: "create_artifact", chunk: "</p>" }],
  ]);
  assert.deepEqual(calls, [
    ["toolPending", { tool: "create_artifact", index: 2 }],
    ["toolArgsPatch", { index: 2, tool: "create_artifact", chunk: "<p>שלום" }],
    ["toolArgsPatch", { index: 2, tool: "create_artifact", chunk: "</p>" }],
  ]);
});

test("a step start clears the pending tool rows", () => {
  const calls = dispatch([
    ["tool_pending", { index: 0, tool: "list_models" }],
    ["tool_pending_clear", {}],
  ]);
  assert.deepEqual(calls, [["toolPending", { tool: "list_models", index: 0 }], ["toolPendingClear"]]);
});

test("compaction events reach their handlers in order", () => {
  const entry = { summary: "s", kept_turns: 2 };
  const calls = dispatch([
    ["compaction_start", { reason: "threshold", kept_turns: 2 }],
    ["compaction_start", { reason: "manual", summarized_turns: 4 }],
    ["compaction", entry],
    ["compaction_error", { message: "x" }],
    ["compaction_error", { reason: "threshold", cents: 2.5 }],
  ]);
  assert.deepEqual(calls, [
    ["compactionStart", { reason: "threshold", summarizedTurns: null }],
    ["compactionStart", { reason: "manual", summarizedTurns: 4 }],
    ["compaction", entry],
    ["compactionError", { cents: null }],
    ["compactionError", { cents: 2.5 }],
  ]);
});

test("a media notice passes the reference ids, and an empty one is dropped", () => {
  const calls = dispatch([
    ["media_notice", { reference_ids: ["a", "b"] }],
    ["media_notice", { reference_ids: [] }],
    ["media_notice", {}],
  ]);
  assert.deepEqual(calls, [["mediaNotice", ["a", "b"]]]);
});

test("live command output reaches its tool row between tool_start and tool_end", () => {
  const calls = dispatch([
    ["tool_start", { id: "c1", tool: "exec_command", arguments: { cmd: "make" } }],
    ["tool_output", { id: "c1", chunk: "building\n" }],
    ["tool_output", { id: "c1", chunk: "tail\n", skipped: true }],
    ["tool_output", { id: "c1", chunk: "" }],
    ["tool_output", { chunk: "no id" }],
    ["tool_end", { id: "c1", tool: "exec_command", status: "ok", result: "Output:\nbuilding\ntail\n" }],
  ]);
  assert.deepEqual(calls, [
    ["toolStart", { id: "c1", tool: "exec_command", reason: "", arguments: { cmd: "make" } }],
    ["toolOutput", { id: "c1", chunk: "building\n", skipped: false }],
    ["toolOutput", { id: "c1", chunk: "tail\n", skipped: true }],
    ["toolEnd", { id: "c1", tool: "exec_command", status: "ok", result: "Output:\nbuilding\ntail\n" }],
  ]);
});

test("a usage-limit error keeps its fields and only an https buy link", () => {
  assert.deepEqual(
    errorDetails({
      provider: "claude",
      reset_at: "2026-12-12T20:00:00Z",
      model: "opus",
      buy_url: "https://claude.ai/settings/usage",
    }),
    {
      provider: "claude",
      resetAt: "2026-12-12T20:00:00Z",
      model: "opus",
      buyUrl: "https://claude.ai/settings/usage",
    },
  );
  assert.equal(errorDetails({ provider: "codex", buy_url: "javascript:alert(1)" })?.buyUrl, undefined);
  assert.equal(errorDetails({ buy_url: "https://chatgpt.com/settings/usage" }), undefined);
});
