import assert from "node:assert/strict";
import { test } from "node:test";

import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

const { stableSubagentLister, subagentChildren } = await import("./subagent-calls.ts");

const call = (id: string, parentId?: string): AgentToolCall => ({
  id,
  tool: "cli_tool",
  reason: "",
  status: "done",
  startedAt: 0,
  endedAt: 1,
  payload: parentId ? { kind: "command", parentId } : { kind: "subagent" },
});

test("a subagent's calls group under it, in their order", () => {
  const messages: AgentMessage[] = [
    { role: "assistant", content: "", toolCalls: [call("task"), call("a", "task"), call("b", "task"), call("solo")] },
  ];
  const groups = subagentChildren(messages);
  assert.deepEqual([...groups.keys()], ["task"]);
  assert.deepEqual(groups.get("task")?.map((c) => c.id), ["a", "b"]);
});

test("a call whose parent is in another turn, or is itself, stays top level", () => {
  const messages: AgentMessage[] = [
    { role: "assistant", content: "", toolCalls: [call("task")] },
    { role: "assistant", content: "", toolCalls: [call("x", "task"), call("y", "y")] },
  ];
  assert.equal(subagentChildren(messages).size, 0);
});

test("the stable lister keeps its list until a subagent call or one of its calls changes", () => {
  const task = call("task");
  const child = call("a", "task");
  const list = stableSubagentLister();
  const first = list([{ role: "assistant", content: "", toolCalls: [task, child] }]);
  assert.equal(list([{ role: "assistant", content: "more text", toolCalls: [task, child] }]), first);
  const changed = list([{ role: "assistant", content: "", toolCalls: [task, { ...child, status: "running" }] }]);
  assert.notEqual(changed, first);
  assert.equal(changed[0]?.call, task);
});
