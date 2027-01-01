import { test } from "node:test";
import assert from "node:assert/strict";
import { dispatchGeneralistEvent, parseEventId, storedNotices, storedTodos } from "./stream-events.ts";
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
      onStartSteps: record("startSteps"),
      onToolPending: record("toolPending"),
      onToolPendingClear: record("toolPendingClear"),
      onToolArgsPatch: record("toolArgsPatch"),
      onToolNames: record("toolNames"),
      onToolStart: record("toolStart"),
      onToolEnd: record("toolEnd"),
      onToolOutput: record("toolOutput"),
      onBackgroundEnd: record("backgroundEnd"),
      onSubagentWaiting: record("subagentWaiting"),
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
      onUserInputRequest: record("userInputRequest"),
      onUserInputResolved: record("userInputResolved"),
      onUserInputUndelivered: record("userInputUndelivered"),
      onTodoUpdate: record("todoUpdate"),
      onContextUsage: record("contextUsage"),
      onCliCompaction: record("cliCompaction"),
      onProviderNotice: record("providerNotice"),
      onAccountSwitched: record("accountSwitched"),
      onPromptSuggestions: record("promptSuggestions"),
      onGoalUpdate: record("goalUpdate"),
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

test("the CLI's id of a Skynet call reaches the handlers", () => {
  const calls = dispatch([
    ["tool_start", { id: "row", tool: "list", reason: "", arguments: {}, native_id: "use1" }],
    ["tool_end", { id: "call", tool: "list", status: "ok", result: 1, native_id: "use1" }],
  ]);
  assert.deepEqual(calls, [
    ["toolStart", { id: "row", tool: "list", reason: "", arguments: {}, nativeId: "use1" }],
    ["toolEnd", { id: "call", tool: "list", status: "ok", result: 1, nativeId: "use1" }],
  ]);
});

test("a script's end carries its outcome for the row", () => {
  const outcome = { state: "declined" };
  assert.deepEqual(
    dispatch([["tool_end", { id: "s", tool: "run_code", status: "error", result: "x", outcome }]]),
    [["toolEnd", { id: "s", tool: "run_code", status: "error", result: "x", outcome }]],
  );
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

test("a CLI approval passes its kind, title and detail; an unknown kind drops", () => {
  const native = {
    id: "c3",
    tool: "Bash",
    arguments: {},
    kind: "command",
    title: "Run npm test",
    detail: "npm test",
    session_warning: "Runs without asking again",
  };
  assert.deepEqual(
    dispatch([
      ["pending_approval", native],
      [
        "pending_approval",
        {
          id: "c4",
          tool: "x",
          arguments: {},
          kind: "bogus",
          title: "",
          detail: 3,
          session_warning: "",
        },
      ],
    ]),
    [
      ["pendingApproval", native],
      ["pendingApproval", { id: "c4", tool: "x", arguments: {} }],
    ],
  );
});

test("an approval says whether a note with a yes reaches the agent", () => {
  const call = { id: "c5", tool: "run_code", arguments: {} };
  assert.deepEqual(
    dispatch([
      ["pending_approval", { ...call, comment: true }],
      ["pending_approval", { ...call, comment: "yes" }],
    ]),
    [
      ["pendingApproval", { ...call, comment: true }],
      ["pendingApproval", call],
    ],
  );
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

test("conversation metadata passes that the server ran a turn just before", () => {
  assert.deepEqual(dispatch([["conversation_meta", { conversation_id: "k", title: "T", after_wake: true }]]), [
    ["conversationMeta", { conversation_id: "k", title: "T", after_wake: true }],
  ]);
});

test("the saved times of a turn's writes reach the meta and done handlers", () => {
  const times = { updated_from: "2026-01-01T00:00:00+00:00", updated_at: "2026-01-01T00:00:01+00:00" };
  const first = { updated_from: null, updated_at: times.updated_from };
  const [meta, end] = dispatch([
    ["conversation_meta", { conversation_id: "k", title: "T", ...first }],
    ["done", { assistant_message: "hi", ...times }],
  ]);
  assert.deepEqual(meta, ["conversationMeta", { conversation_id: "k", title: "T", ...first }]);
  assert.deepEqual(end, ["done", { assistant_message: "hi", model: null, served_model: null, stats: null, ...times }]);
});

test("the end of background work reaches its handler, one with no call or outcome never", () => {
  const end = { id: "a1", backgroundEnd: "completed", backgroundEndedAt: 5 };
  assert.deepEqual(dispatch([["background_end", end], ["background_end", { id: "a1" }], ["background_end", {}]]), [
    ["backgroundEnd", end],
  ]);
  const full = {
    ...end,
    backgroundReason: "time_limit",
    backgroundExitCode: 0,
    backgroundOutput: "last line",
    backgroundReport: "The answer.",
  };
  assert.deepEqual(dispatch([["background_end", full]]), [["backgroundEnd", full]]);
});

test("a steer passes its saved row id only when the server sends a number", () => {
  assert.deepEqual(
    dispatch([
      ["steer_applied", { ids: ["s1"], text: "less", message_id: 12 }],
      ["steer_applied", { ids: ["s2"], text: "more", message_id: "12" }],
      ["steer_applied", { ids: ["s3"], text: "> 🙂ich? No", model_parts: [[2, 7]] }],
    ]),
    [
      ["steerApplied", { ids: ["s1"], text: "less", modelParts: undefined, message_id: 12 }],
      ["steerApplied", { ids: ["s2"], text: "more", modelParts: undefined }],
      ["steerApplied", { ids: ["s3"], text: "> 🙂ich? No", modelParts: [[2, 8]] }],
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
    ["error", { error: "busy", code: "agent.cli.updating", params: { cli: "Codex" } }],
    ["error", {}],
  ]);
  assert.deepEqual(calls, [
    ["error", "no credit", "insufficient_funds", undefined],
    ["error", "busy", "agent.cli.updating", { cli: "Codex" }],
    ["error", "unknown failure", undefined, undefined],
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

test("message_patch passes a local CLI's phase and parent id", () => {
  const calls = dispatch([
    ["message_patch", { chunk: "Reading files", phase: "commentary" }],
    ["message_patch", { chunk: "Done", phase: "final", parent_id: "sub-1" }],
    ["message_patch", { chunk: "x", phase: "other" }],
  ]);
  assert.deepEqual(calls, [
    ["message", "Reading files", { phase: "commentary" }],
    ["message", "Done", { phase: "final", parentId: "sub-1" }],
    ["message", "x"],
  ]);
});

test("a patch that replaces earlier text passes how much it replaces", () => {
  const calls = dispatch([
    ["message_patch", { chunk: "Hi", replace: 5 }],
    ["message_patch", { chunk: "", phase: "final", replace: 2 }],
    ["message_patch", { chunk: "x", replace: -1 }],
    ["reasoning_patch", { chunk: "Plan B", replace: 4 }],
    ["reasoning_patch", { chunk: "y", replace: "3" }],
  ]);
  assert.deepEqual(calls, [
    ["message", "Hi", { replace: 5 }],
    ["message", "", { phase: "final", replace: 2 }],
    ["message", "x"],
    ["reasoning", "Plan B", 4],
    ["reasoning", "y"],
  ]);
});

test("tool_end is Skynet's own only when the server says true", () => {
  const end = { tool: "update_wizard_state", status: "ok" };
  const calls = dispatch([
    ["tool_end", { ...end, id: "c1", own: true }],
    ["tool_end", { ...end, id: "c2" }],
    ["tool_end", { ...end, id: "c3", own: "true" }],
  ]);
  assert.deepEqual(
    calls.map(([, data]) => (data as { own?: true }).own),
    [true, undefined, undefined],
  );
});

test("tool_end says when work that goes on has no stop of its own", () => {
  const end = { tool: "bash", status: "ok", background: true };
  const calls = dispatch([
    ["tool_end", { ...end, id: "c1", stoppable: false }],
    ["tool_end", { ...end, id: "c2" }],
  ]);
  assert.deepEqual(
    calls.map(([, data]) => (data as { stoppable?: boolean }).stoppable),
    [false, undefined],
  );
});

test("tool_end says why a tagged model got no subagent", () => {
  const end = { tool: "subagent", status: "error" };
  const calls = dispatch([
    ["tool_end", { ...end, id: "c1", startFailure: "credit" }],
    ["tool_end", { ...end, id: "c2" }],
  ]);
  assert.deepEqual(
    calls.map(([, data]) => (data as { startFailure?: string }).startFailure),
    ["credit", undefined],
  );
});

test("tool_end says that a call drew a page or an app, and nothing else", () => {
  const end = { tool: "subagent", status: "error" };
  const calls = dispatch([
    ["tool_end", { ...end, id: "c1", visual: "html" }],
    ["tool_end", { ...end, id: "c2", visual: "other" }],
  ]);
  assert.deepEqual(
    calls.map(([, data]) => (data as { visual?: string }).visual),
    ["html", undefined],
  );
});

test("tool_start says whether a stop reaches the subagent", () => {
  const start = { tool: "Agent", kind: "subagent" };
  const calls = dispatch([
    ["tool_start", { ...start, id: "a1", stoppable: true }],
    ["tool_start", { ...start, id: "a2", stoppable: false }],
    ["tool_start", { tool: "bash", kind: "command", id: "c1" }],
  ]);
  assert.deepEqual(
    calls.map(([, data]) => (data as { stoppable?: boolean }).stoppable),
    [true, false, undefined],
  );
});

test("tool_start and tool_end carry kind, parent, changes and exit code", () => {
  const calls = dispatch([
    [
      "tool_start",
      { id: "c1", tool: "Bash", kind: "command", parent_id: "s1", arguments: { command: "ls" } },
    ],
    [
      "tool_end",
      {
        id: "c1",
        tool: "Bash",
        status: "ok",
        exit_code: 2,
        changes: [
          { path: "a.py", change: "update", diff: "@@ -1 +1 @@" },
          { change: "add" },
          { path: "b.py", change: "copy", diff: "", old_path: "a.py" },
        ],
      },
    ],
    ["tool_end", { id: "c2", tool: "Read", status: "ok", exit_code: "1" }],
  ]);
  assert.deepEqual(calls, [
    [
      "toolStart",
      {
        id: "c1",
        tool: "Bash",
        reason: "",
        arguments: { command: "ls" },
        kind: "command",
        parentId: "s1",
      },
    ],
    [
      "toolEnd",
      {
        id: "c1",
        tool: "Bash",
        status: "ok",
        result: undefined,
        changes: [
          { path: "a.py", change: "update", diff: "@@ -1 +1 @@" },
          { path: "b.py", change: "copy", diff: "", oldPath: "a.py" },
        ],
        exitCode: 2,
      },
    ],
    ["toolEnd", { id: "c2", tool: "Read", status: "ok", result: undefined }],
  ]);
});

test("pending_approval passes the reason and a false session scope only", () => {
  const calls = dispatch([
    ["pending_approval", { id: "a", tool: "Bash", reason: "Needs network", session_scope: false }],
    ["pending_approval", { id: "b", tool: "Bash", reason: "", session_scope: true }],
  ]);
  assert.deepEqual(calls, [
    [
      "pendingApproval",
      { id: "a", tool: "Bash", arguments: {}, reason: "Needs network", session_scope: false },
    ],
    ["pendingApproval", { id: "b", tool: "Bash", arguments: {} }],
  ]);
});

test("pending_approval passes the pull request that it asks for", () => {
  const pull = { repository: "acme/shop", files: [], diff: "+a", truncated: true };
  const calls = dispatch([["pending_approval", { id: "a", tool: "x", pull_request: pull }]]);
  assert.deepEqual(calls, [["pendingApproval", { id: "a", tool: "x", arguments: {}, pull_request: pull }]]);
});

test("pending_approval keeps the CLI's known options and drops an empty list", () => {
  const calls = dispatch([
    ["pending_approval", { id: "a", tool: "x", options: ["accept", "bogus", "cancel"] }],
    ["pending_approval", { id: "b", tool: "x", options: ["bogus"] }],
  ]);
  assert.deepEqual(calls, [
    ["pendingApproval", { id: "a", tool: "x", arguments: {}, options: ["accept", "cancel"] }],
    ["pendingApproval", { id: "b", tool: "x", arguments: {} }],
  ]);
});

test("a subagent's approval and question name the subagent call", () => {
  const calls = dispatch([
    ["pending_approval", { id: "a", tool: "Bash", parent_id: "sa-1" }],
    ["user_input_request", { request_id: "r", questions: [{ id: "q", question: "Which?" }], parent_id: "sa-1" }],
    ["pending_approval", { id: "b", tool: "Bash" }],
  ]) as Array<[string, { parentId?: string }]>;
  assert.deepEqual(calls.map(([, data]) => data.parentId), ["sa-1", "sa-1", undefined]);
});

test("user_input_request keeps a question with no text, so the panel words it", () => {
  const calls = dispatch([
    ["user_input_request", { request_id: "r9", questions: [{ id: "q1", question: "", header: "" }] }],
  ]);
  assert.deepEqual(calls, [
    [
      "userInputRequest",
      {
        requestId: "r9",
        questions: [{ id: "q1", question: "", header: "", options: [], multiSelect: false }],
      },
    ],
  ]);
});

test("user_input_request keeps valid questions and drops empty requests", () => {
  const calls = dispatch([
    [
      "user_input_request",
      {
        request_id: "r1",
        questions: [
          {
            id: "q1",
            question: "Which language?",
            header: "Language",
            options: [
              { label: "Python", description: "Fast to write" },
              { description: "no label" },
            ],
            multi_select: true,
          },
          { question: "no id" },
        ],
      },
    ],
    ["user_input_request", { request_id: "r2", questions: [] }],
    ["user_input_resolved", { request_id: "r1" }],
    ["user_input_resolved", { request_id: "r3", expired: true }],
    ["user_input_undelivered", { questions: [{ id: "q1", question: "Which?" }], answers: { q1: ["Go", 3], q2: "x" } }],
    ["user_input_resolved", {}],
  ]);
  assert.deepEqual(calls, [
    [
      "userInputRequest",
      {
        requestId: "r1",
        questions: [
          {
            id: "q1",
            question: "Which language?",
            header: "Language",
            options: [{ label: "Python", description: "Fast to write" }],
            multiSelect: true,
          },
        ],
      },
    ],
    ["userInputResolved", "r1", false],
    ["userInputResolved", "r3", true],
    [
      "userInputUndelivered",
      {
        questions: [{ id: "q1", question: "Which?", header: "", options: [], multiSelect: false }],
        answers: { q1: ["Go"], q2: [] },
      },
    ],
  ]);
});

test("a to-do list that the CLI removed clears the list", () => {
  const steps = [{ step: "Read", status: "pending" }];
  assert.deepEqual(dispatch([["todo_update", { explanation: "", steps, status: "superseded" }]]), [
    ["todoUpdate", { explanation: "", steps: [] }],
  ]);
});

test("todo_update, context_usage, notices, suggestions and goals parse", () => {
  const calls = dispatch([
    [
      "todo_update",
      {
        explanation: "Plan",
        steps: [
          { step: "Read", status: "completed" },
          { step: "Fix", status: "odd" },
          {},
          { step: "Ship", status: "in_progress", active_form: "Shipping" },
        ],
      },
    ],
    [
      "context_usage",
      { used_tokens: 1200, context_window: 200000, cost_usd: null, output_tokens: "x" },
    ],
    [
      "provider_notice",
      { level: "warning", kind: "rate_limit", message: "Slow down", retry_in_s: 5 },
    ],
    ["provider_notice", { level: "loud", message: "" }],
    ["prompt_suggestions", { suggestions: ["Run tests", " ", 3] }],
    ["goal_update", { objective: "Ship it", status: "active" }],
    ["goal_update", { status: "active" }],
    ["goal_update", { objective: "", status: "cleared" }],
  ]);
  assert.deepEqual(calls, [
    [
      "todoUpdate",
      {
        explanation: "Plan",
        steps: [
          { step: "Read", status: "completed" },
          { step: "Fix", status: "pending" },
          { step: "Ship", status: "in_progress", activeForm: "Shipping" },
        ],
      },
    ],
    [
      "contextUsage",
      {
        usedTokens: 1200,
        contextWindow: 200000,
        inputTokens: null,
        cachedInputTokens: null,
        outputTokens: null,
        costUsd: null,
      },
    ],
    ["providerNotice", { level: "warning", kind: "rate_limit", message: "Slow down", retryInS: 5 }],
    ["promptSuggestions", ["Run tests"]],
    ["goalUpdate", { objective: "Ship it", status: "active" }],
    ["goalUpdate", { objective: "", status: "cleared" }],
  ]);
});

test("a switch to another account needs its CLI and the new account", () => {
  const calls = dispatch([
    ["account_switched", { provider: "claude-code", from: "first", to: "a1" }],
    ["account_switched", { from: "first", to: "a1" }],
    ["account_switched", { provider: "claude-code", from: "first" }],
    ["account_switched", { provider: "claude-code", to: "" }],
  ]);
  assert.deepEqual(calls, [["accountSwitched", { provider: "claude-code", to: "a1" }]]);
});

test("an account limit notice of an older version shows nothing, live and from the stored turn", () => {
  const old = {
    level: "warning",
    kind: "account_limit",
    message: "",
    retry_in_s: null,
    limit: { id: "limit-1", provider: "claude-code", account: { id: "first" }, others: [{ id: "a1" }] },
  };
  assert.deepEqual(dispatch([["provider_notice", old]]), []);
  assert.equal(storedNotices([{ ...old, at: 5 }], NOTICE_WORDS), undefined);
});

test("a notice keeps the sign-in of its MCP server, live and from the stored turn", () => {
  const notice = { level: "info", kind: "notice", message: "Sign in to docs" };
  const signIn = { chat_id: "c1", provider_thread_id: "pt-1", server: "docs", requested: true };
  const want = { chatId: "c1", providerThreadId: "pt-1", server: "docs", requested: true };
  assert.deepEqual(dispatch([["provider_notice", { ...notice, mcp_sign_in: signIn }]]), [
    ["providerNotice", { ...notice, retryInS: null, mcpSignIn: want }],
  ]);
  assert.deepEqual(storedNotices([{ ...notice, mcp_sign_in: signIn, at: 5 }], NOTICE_WORDS), [
    { ...notice, retryInS: null, mcpSignIn: want, at: 5 },
  ]);
  // A sign-in that cannot start is only the notice.
  assert.deepEqual(dispatch([["provider_notice", { ...notice, mcp_sign_in: { server: "docs" } }]]), [
    ["providerNotice", { ...notice, retryInS: null }],
  ]);
});

test("a CLI compaction goes to its own handler", () => {
  const calls = dispatch([
    ["compaction", { source: "cli", trigger: "auto", summary: "" }],
    ["compaction", { summary: "s" }],
  ]);
  assert.deepEqual(calls, [
    ["cliCompaction"],
    ["compaction", { summary: "s" }],
  ]);
});

const NOTICE_WORDS = { compaction: "Compacted", wakes_paused: "Paused" };

test("a reload reads the stored notices with their arrival time, as the stream gave them", () => {
  const stored = [
    { level: "warning", kind: "retry", message: "Retrying", retry_in_s: 5, at: 100 },
    { level: "odd", message: "Late" },
    { level: "info", message: "" },
    "junk",
  ];
  assert.deepEqual(storedNotices(stored, NOTICE_WORDS), [
    { level: "warning", kind: "retry", message: "Retrying", retryInS: 5, at: 100 },
    { level: "info", kind: "", message: "Late", retryInS: null },
  ]);
  assert.equal(storedNotices(null, NOTICE_WORDS), undefined);
});

test("a restarted session and an ended approval arrive with no text, and an unknown kind stays out", () => {
  const events = ["session_restarted", "approval_ended", "x_new"].map((kind) => ({
    level: "info",
    kind,
    message: "",
    at: 5,
  }));
  const live = dispatch(events.map((event) => ["provider_notice", event])) as [string, { kind: string }][];
  assert.deepEqual(live.map(([, notice]) => notice.kind), ["session_restarted", "approval_ended"]);
  const words = { session_restarted: "Restarted", approval_ended: "Ended" };
  assert.deepEqual(storedNotices(events, words)?.map((notice) => notice.message), ["Restarted", "Ended"]);
});

test("a reload words the notice that the automatic replies are paused", () => {
  const stored = [{ level: "warning", kind: "wakes_paused", message: "", at: 5 }];
  assert.deepEqual(storedNotices(stored, NOTICE_WORDS), [
    { level: "warning", kind: "wakes_paused", message: "Paused", retryInS: null, at: 5 },
  ]);
});

test("a reload words a stored CLI compaction in the viewer's language and keeps the last to-do list", () => {
  assert.deepEqual(storedNotices([{ level: "info", kind: "compaction", message: "", at: 5 }], NOTICE_WORDS), [
    { level: "info", kind: "compaction", message: "Compacted", retryInS: null, at: 5 },
  ]);
  assert.deepEqual(storedTodos({ explanation: "Done", steps: [{ step: "a", status: "completed" }, {}] }), {
    explanation: "Done",
    steps: [{ step: "a", status: "completed" }],
  });
  // The agent cleared its list, so an older turn's list must not come back.
  assert.deepEqual(storedTodos({ steps: [] }), { explanation: "", steps: [] });
  assert.equal(storedTodos(null), undefined);
  // A turn that was cut short keeps its open list in the panel.
  assert.equal(storedTodos({ steps: [], cut_short: true })?.cutShort, true);
});

test("a report that comes while the turn works says so", () => {
  const [[name, report, live]] = dispatch([["context_usage", { used_tokens: 5, max_tokens: 10, live: true }]]) as [
    [string, { usedTokens: number }, boolean],
  ];
  assert.deepEqual([name, report.usedTokens, live], ["contextUsage", 5, true]);
});

test("a subagent's wait for memory reaches its handler, one with no call never", () => {
  assert.deepEqual(
    dispatch([
      ["subagent_waiting", { id: "a1", waiting: true }],
      ["subagent_waiting", { waiting: true }],
      ["subagent_waiting", { id: "a1", waiting: false }],
    ]),
    [
      ["subagentWaiting", { id: "a1", waiting: true }],
      ["subagentWaiting", { id: "a1", waiting: false }],
    ],
  );
});

test("the agent's tool names go to the chat's handlers", () => {
  assert.deepEqual(dispatch([["tool_names", { names: ["Bash", "mcp__docs__fetch_page"] }]]), [
    ["toolNames", ["Bash", "mcp__docs__fetch_page"]],
  ]);
});

test("start steps reach their handler; an unknown step or state is left out", () => {
  const calls = dispatch([
    [
      "start_steps",
      {
        steps: [
          { id: "repository", state: "done" },
          { id: "setup", state: "active", new: true },
          { id: "sandbox", state: "odd" },
          { id: "later", state: "done" },
          null,
        ],
      },
    ],
    ["start_steps", { steps: [{ id: "setup", state: "done", saved_copy: true, new: 1 }] }],
    ["start_steps", { steps: [{ id: "setup", state: "failed", problem: "exit 3" }] }],
    ["start_steps", { steps: [{ id: "traffic", state: "failed" }] }],
    ["start_steps", { steps: [{ id: "traffic_unknown", state: "failed" }] }],
    ["start_steps", { steps: "no list" }],
    ["start_steps", {}],
  ]);
  assert.deepEqual(calls, [
    [
      "startSteps",
      [
        { id: "repository", state: "done" },
        { id: "setup", state: "active", fresh: true },
      ],
    ],
    ["startSteps", [{ id: "setup", state: "done", savedCopy: true }]],
    ["startSteps", [{ id: "setup", state: "failed", problem: "exit 3" }]],
    ["startSteps", [{ id: "traffic", state: "failed" }]],
    ["startSteps", [{ id: "traffic_unknown", state: "failed" }]],
  ]);
});

test("the first event of a detached turn names it, and only the log's own ids count", () => {
  const { calls, handlers } = recorder();
  const meta = { conversation_id: "c1", title: "T" };
  const seen: unknown[] = [];
  handlers.onConversationMeta = (ev) => seen.push(ev);
  for (const turn_id of ["7", 7, undefined]) dispatchGeneralistEvent(handlers, "conversation_meta", { ...meta, turn_id }, () => "");
  assert.deepEqual(seen, [{ ...meta, turn_id: "7" }, meta, meta]);
  assert.deepEqual(calls, []);
  const log = "0123456789abcdef";
  assert.deepEqual(parseEventId(`${log}:12`), { log, n: 12 });
  for (const id of [undefined, "", "12", `${log}:`, `${log}:x`, `x${log}:1`]) assert.equal(parseEventId(id), null);
});

test("user_input_request keeps only a real limit of picks", () => {
  const limitOf = (max_selections: unknown) => {
    const question = { id: "q1", question: "Which?", header: "", multi_select: true, max_selections };
    const [call] = dispatch([["user_input_request", { request_id: "r1", questions: [question] }]]);
    return (call![1] as { questions: Array<{ maxSelections?: number }> }).questions[0]!.maxSelections;
  };
  assert.equal(limitOf(2), 2);
  for (const wrong of [0, -1, 1.5, "2", null, undefined]) assert.equal(limitOf(wrong), undefined);
});
