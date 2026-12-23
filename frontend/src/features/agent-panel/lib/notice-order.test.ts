/** Tests for where a CLI's notices show in a turn, and when a retry reads as recovered. */

import assert from "node:assert/strict";
import test from "node:test";

import type { AgentMessage, AgentToolCall, ProviderNotice } from "@/shared/ui/agent/types";

const { noticeRecovered, noticesBeforeCalls, trailingNotices } = await import("./notice-order.ts");

const call = (id: string, startedAt: number, payload?: Record<string, unknown>): AgentToolCall => ({
  id,
  tool: "Bash",
  reason: "",
  status: "done",
  startedAt,
  endedAt: startedAt + 1,
  payload,
});
const notice = (kind: string, at: number | undefined, level: ProviderNotice["level"] = "warning"): ProviderNotice => ({
  level,
  kind,
  message: kind,
  retryInS: null,
  at,
});

test("an info notice goes before the first top-level call that started after it", () => {
  const early = notice("compaction", 150, "info");
  const late = notice("compaction", 500, "info");
  const unknown = notice("compaction", undefined, "info");
  const warning = notice("retry", 150);
  const message: AgentMessage = {
    role: "assistant",
    content: "",
    toolCalls: [call("a", 100), call("child", 200, { parentId: "b" }), call("b", 300)],
    notices: [early, late, unknown, warning],
  };
  const before = noticesBeforeCalls([message]);
  // The subagent's own call never takes a notice; its parent does.
  assert.deepEqual([...before.keys()], ["b"]);
  assert.deepEqual(before.get("b"), [early]);
  // A warning stays at the turn's end, where no closed step group can hide it.
  assert.deepEqual(trailingNotices(message), [late, unknown, warning]);
});

test("a notice skips an error call that a later run of its tool replaced", () => {
  const retry = notice("retry", 150, "info");
  const message: AgentMessage = {
    role: "assistant",
    content: "",
    toolCalls: [{ ...call("failed", 200), status: "error" }, call("again", 300)],
    notices: [retry],
  };
  assert.deepEqual(noticesBeforeCalls([message]).get("again"), [retry]);
  assert.deepEqual(trailingNotices(message), []);
});

test("a notice skips a to-do list call, which the chat does not draw", () => {
  const compacted = notice("compaction", 150, "info");
  const todo = { ...call("todo", 200), tool: "TodoWrite" };
  const message: AgentMessage = {
    role: "assistant",
    content: "",
    toolCalls: [todo, call("next", 300)],
    notices: [compacted],
  };
  assert.deepEqual([...noticesBeforeCalls([message]).keys()], ["next"]);
  // With no later call it stays at the turn's end.
  assert.deepEqual(trailingNotices({ ...message, toolCalls: [todo] }), [compacted]);
});

test("a retry reads as recovered once the turn goes on, but not after a later error", () => {
  const retry = notice("retry", 100);
  const base: AgentMessage = { role: "assistant", content: "", notices: [retry] };
  assert.equal(noticeRecovered(retry, base, true), false);
  assert.equal(noticeRecovered(retry, { ...base, toolCalls: [call("a", 120)] }, true), true);
  assert.equal(noticeRecovered(retry, { ...base, content: "Done." }, false), true);
  assert.equal(noticeRecovered(retry, { ...base, content: "Done." }, true), false);
  const failed = { ...base, content: "Done.", notices: [retry, notice("error", 130, "error")] };
  assert.equal(noticeRecovered(retry, failed, false), false);
  const again = { ...base, toolCalls: [call("a", 120)], notices: [retry, notice("retry", 110)] };
  assert.equal(noticeRecovered(retry, again, false), false);
  // Only a retry can recover.
  const limit = notice("rate_limit", 100);
  assert.equal(noticeRecovered(limit, { ...base, notices: [limit], content: "Done." }, false), false);
});
