/** Contract: a pending tool row shows at once and the started call takes it over. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import type { AgentToolCall } from "../../../shared/ui/agent/types.ts";
import {
  dropPendingToolCalls,
  endSteeredCalls,
  endToolCalls,
  isPendingToolCall,
  pendingToolCall,
  placeToolCall,
  shiftPastDropped,
  settleToolCalls,
} from "./pending-tool-calls.ts";

function started(id: string, tool: string, now: number): AgentToolCall {
  return { id, tool, reason: "", status: "running", startedAt: now, endedAt: null };
}

test("a started call takes over the first placeholder for its tool", () => {
  let calls = placeToolCall([], pendingToolCall("search", 0, 10));
  calls = placeToolCall(calls, pendingToolCall("fetch", 1, 11));
  calls = placeToolCall(calls, started("c1", "fetch", 50));
  assert.deepEqual(
    calls.map((row) => [row.id, row.tool, row.startedAt]),
    [
      ["pending:0", "search", 10],
      ["c1", "fetch", 11],
    ],
  );
});

test("a subagent's call leaves the parent's placeholder alone", () => {
  let calls = placeToolCall([], pendingToolCall("subagent", 0, 10));
  calls = placeToolCall(calls, pendingToolCall("exec_command", 1, 11));
  calls = placeToolCall(calls, started("s1", "subagent", 20));
  calls = placeToolCall(calls, {
    ...started("s1/c1", "exec_command", 30),
    payload: { parentId: "s1" },
  });
  assert.deepEqual(
    calls.map((row) => [row.id, row.startedAt]),
    [
      ["s1", 10],
      ["pending:1", 11],
      ["s1/c1", 30],
    ],
  );
});

test("a started call with no placeholder goes last", () => {
  const calls = placeToolCall([started("c1", "search", 1)], started("c2", "search", 2));
  assert.deepEqual(
    calls.map((row) => row.id),
    ["c1", "c2"],
  );
});

test("a stopped turn leaves no row running", () => {
  // A row left running kept the turn header's "Working for" clock going.
  const done: AgentToolCall = { ...started("c0", "fetch", 1), status: "done", endedAt: 2 };
  const calls = [done, started("c1", "search", 3), pendingToolCall("fetch", 0, 4)];
  assert.deepEqual(
    endToolCalls(calls, "stopped", 9).map((row) => [row.id, row.status, row.endedAt]),
    [
      ["c0", "done", 2],
      ["c1", "error", 9],
    ],
  );
});

test("a cut turn ends the background work that its CLI runs only during the reply", () => {
  const left = (id: string, extra: Record<string, unknown>): AgentToolCall => ({
    ...started(id, "bash", 1),
    status: "done",
    endedAt: 2,
    payload: { background: true, ...extra },
  });
  const over = { stoppable: false, backgroundEnd: "completed" };
  const calls = [left("kept", {}), left("bound", { stoppable: false }), left("over", over)];
  for (const [cause, reason] of [
    ["stopped", "cli_closed"],
    ["failed", "cli_closed"],
    ["connection_lost", "connection_lost"],
  ] as const) {
    assert.deepEqual(
      endToolCalls(calls, cause, 9).map((row) => [row.payload?.backgroundEnd, row.payload?.backgroundReason]),
      [
        [undefined, undefined],
        ["lost", reason],
        ["completed", undefined],
      ],
    );
  }
});

test("a stop ends a script and its calls as stopped, and the other rows as before", () => {
  const nested = (id: string, parentId: string): AgentToolCall => ({
    ...started(id, "read_file", 3),
    payload: { parentId },
  });
  const calls: AgentToolCall[] = [
    { ...started("s", "run_code", 1), payload: { kind: "code" } },
    { ...nested("n1", "s"), status: "done", endedAt: 4 },
    nested("n2", "s"),
    nested("n3", "n2"),
    nested("other", "sub"),
    started("c1", "search", 5),
  ];
  assert.deepEqual(
    endToolCalls(calls, "stopped", 9).map((row) => [row.id, row.status, row.endedAt, row.payload?.stopped]),
    [
      ["s", "done", 9, true],
      ["n1", "done", 4, undefined],
      ["n2", "done", 9, true],
      ["n3", "done", 9, true],
      ["other", "error", 9, undefined],
      ["c1", "error", 9, undefined],
    ],
  );
});

test("a stopped turn says that the user stopped its subagents and commands", () => {
  const agent = { ...started("a", "spawn_agent", 1), payload: { kind: "subagent", model: "m" } };
  const command = { ...started("b", "Bash", 1), payload: { kind: "command" } };
  const own = started("c", "exec_command", 1);
  const end = { background: true, backgroundEnd: "cancelled", backgroundEndedAt: 9, backgroundReason: "user" };
  assert.deepEqual(
    endToolCalls([agent, command, own], "stopped", 9).map((row) => [row.status, row.endedAt, row.payload]),
    [
      ["done", 9, { kind: "subagent", model: "m", stopped: true }],
      ["done", 9, { kind: "command", ...end }],
      ["done", 9, end],
    ],
  );
});

// The backend's test of a reload reads the same file.
const saved = JSON.parse(
  readFileSync(new URL("../../../../../backend/core/api/tests/turn_end_rows.json", import.meta.url), "utf8"),
) as Record<string, Record<string, unknown[]>>;

for (const cause of ["stopped", "failed", "connection_lost"] as const) {
  test(`a turn that ended as ${cause} shows its rows live as a reload does`, () => {
    const calls = [
      { ...started("a", "subagent", 1), payload: { kind: "subagent" } },
      { ...started("b", "shell", 2), payload: { kind: "command" } },
      started("c", "lookup", 3),
    ];
    const shown = endToolCalls(calls, cause, 9).map((row) => {
      const { stopped, backgroundEnd, backgroundReason } = row.payload ?? {};
      return [row.tool, [row.status, stopped ?? null, backgroundEnd ?? null, backgroundReason ?? null]];
    });
    assert.deepEqual(Object.fromEntries(shown), saved[cause]);
  });
}

for (const cause of ["stopped", "failed", "connection_lost"] as const) {
  test(`a turn that ended as ${cause} gives a script's calls the end that a reload shows`, () => {
    const calls = [
      { ...started("s", "run_code", 1), payload: { kind: "code" } },
      { ...started("a", "subagent", 2), payload: { parentId: "s", kind: "subagent" } },
      { ...started("b", "shell", 3), payload: { parentId: "s", kind: "command" } },
      { ...started("c", "lookup", 4), payload: { parentId: "s" } },
    ];
    const shown = endToolCalls(calls, cause, 9).map((row) => {
      const { stopped, backgroundEnd, backgroundReason } = row.payload ?? {};
      return [row.tool, [row.status, stopped ?? null, backgroundEnd ?? null, backgroundReason ?? null]];
    });
    // The script and its plain call did not fail; its work ends as work outside a script does.
    const cut = ["done", true, null, null];
    assert.deepEqual(Object.fromEntries(shown), { ...saved[cause], run_code: cut, lookup: cut });
  });
}

test("a finished turn ends a row that lost its end event, and keeps the others", () => {
  const failed: AgentToolCall = { ...started("c0", "fetch", 1), status: "error", endedAt: 2 };
  assert.deepEqual(
    settleToolCalls([failed, started("c1", "search", 3)], 9).map((row) => [row.status, row.endedAt]),
    [
      ["error", 2],
      ["done", 9],
    ],
  );
});

test("placeholders that never started are dropped, started rows kept", () => {
  const calls = [started("c1", "search", 1), pendingToolCall("fetch", 0, 2)];
  assert.equal(isPendingToolCall(calls[1]), true);
  assert.deepEqual(
    dropPendingToolCalls(calls).map((row) => row.id),
    ["c1"],
  );
});

test("a thinking segment keeps its place when placeholders before it drop", () => {
  const calls = [
    started("c1", "read", 1),
    pendingToolCall("edit", 0, 2),
    started("c2", "search", 3),
    pendingToolCall("fetch", 1, 4),
  ];
  const segments = [{ toolsBefore: 0 }, { toolsBefore: 1 }, { toolsBefore: 2 }, { toolsBefore: 4 }];
  // The kept rows are c1, c2: a segment after both placeholders now sits after c2.
  assert.deepEqual(
    shiftPastDropped(calls, segments).map((s) => s.toolsBefore),
    [0, 1, 1, 2],
  );
  const none = [started("c1", "read", 1)];
  assert.equal(shiftPastDropped(none, segments), segments, "no placeholder keeps the same array");
});

for (const kind of ["subagent", "command"]) {
  test(`a ${kind} that nobody saw finish ends as lost, never as done`, () => {
    const work = { ...started("s1", "Agent", 1), payload: { kind } };
    const [row, other] = settleToolCalls([work, started("c1", "search", 1)], 9);
    assert.equal(row!.status, "done");
    assert.deepEqual(row!.payload, {
      kind,
      background: true,
      backgroundEnd: "lost",
      backgroundEndedAt: 9,
      backgroundReason: "turn_ended",
    });
    assert.equal(other!.payload, undefined);
  });
}

test("work above a steer that runs only during the reply ends with it", () => {
  const bound: AgentToolCall = {
    ...started("c1", "exec_command", 1),
    status: "done",
    endedAt: 2,
    payload: { kind: "command", background: true, stoppable: false },
  };
  const own: AgentToolCall = { ...bound, payload: { ...bound.payload, stoppable: true } };
  const messages = [{ toolCalls: [bound] }, { toolCalls: [own] }, {}, { toolCalls: [bound] }];
  const ended = endSteeredCalls(messages, "stopped", 9);
  assert.equal(ended[0]?.toolCalls?.[0]?.payload?.backgroundEnd, "lost");
  // Work that goes on without the reply stays, and the last message ends on its own.
  assert.equal(ended[1], messages[1]);
  assert.equal(ended[3], messages[3]);
});
