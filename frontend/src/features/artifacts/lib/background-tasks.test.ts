import assert from "node:assert/strict";
import { describe, it } from "node:test";

import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

import { elapsedMs, listBackgroundShells, runningCount, runState, stableShellLister } from "./background-tasks.ts";

const T0 = 1_700_000_000_000;

function call(
  id: string,
  tool: string,
  args: Record<string, unknown>,
  result: string,
  at: number,
  status: AgentToolCall["status"] = "done",
): AgentToolCall {
  return {
    id,
    tool,
    reason: "",
    status,
    startedAt: at,
    endedAt: at + 100,
    payload: { arguments: args, result },
  } as AgentToolCall;
}

const turn = (...calls: AgentToolCall[]): AgentMessage[] => [{ role: "assistant", content: "", toolCalls: calls }];

void describe("listBackgroundShells", () => {
  void it("lists Claude Code background commands and ends them on a read or a stop", () => {
    const shells = listBackgroundShells(
      turn(
        call("a", "Bash", { command: "npm run dev", run_in_background: true }, "Command running in background with ID: b1", T0),
        call("b", "Bash", { command: "pytest", description: "Run tests", run_in_background: true }, "Command running in background with ID: b2", T0 + 1_000),
        call("c", "Bash", { command: "sleep 99", run_in_background: true }, "Command running in background with ID: b3", T0 + 2_000),
        call("fg", "Bash", { command: "ls" }, "a.txt", T0 + 3_000),
        call("r", "BashOutput", { bash_id: "b2" }, "<status>completed</status>", T0 + 4_000),
        call("k", "KillShell", { shell_id: "b3" }, "Shell b3 killed", T0 + 5_000),
      ),
    );
    assert.deepEqual(
      shells.map((s) => [s.id, s.name, s.state, s.endedAt]),
      [
        ["c", "sleep 99", "stopped", T0 + 5_100],
        ["b", "Run tests", "done", T0 + 4_100],
        ["a", "npm run dev", "running", null],
      ],
      "newest first; a foreground command is not listed",
    );
  });

  void it("marks a failed background command and skips one that never started", () => {
    const shells = listBackgroundShells(
      turn(
        call("a", "Bash", { command: "make", run_in_background: true }, "Command running in background with ID: x", T0),
        call("bad", "Bash", { command: "nope", run_in_background: true }, "error", T0, "error"),
        call("r", "TaskOutput", { task_id: "x" }, "<status>failed</status>", T0 + 1_000),
      ),
    );
    assert.deepEqual(
      shells.map((s) => [s.id, s.state]),
      [["a", "failed"]],
    );
  });

  void it("ends a command on the CLI's own end notice, which needs no read by the agent", () => {
    const started = (id: string, end?: string) => {
      const row = call(id, "Bash", { command: id, run_in_background: true }, `Command running in background with ID: ${id}`, T0);
      return end ? { ...row, payload: { ...row.payload, backgroundEnd: end, backgroundEndedAt: T0 + 9_000 } } : row;
    };
    const shells = listBackgroundShells(
      turn(started("ok", "completed"), started("cut", "cancelled"), started("bad", "failed"), started("open")),
    );
    assert.deepEqual(
      Object.fromEntries(shells.map((s) => [s.id, [s.state, s.endedAt]])),
      {
        ok: ["done", T0 + 9_000],
        cut: ["stopped", T0 + 9_000],
        bad: ["failed", T0 + 9_000],
        open: ["running", null],
      },
    );
  });

  void it("does not list a background subagent, which has its own row", () => {
    const agent = call("a", "Agent", { prompt: "Look", run_in_background: true }, "Async agent launched successfully.", T0);
    agent.payload = { ...agent.payload, kind: "subagent", background: true };
    assert.deepEqual(listBackgroundShells(turn(agent)), []);
  });

  void it("lists exec_command sessions that still ran and ends them on write_stdin", () => {
    const shells = listBackgroundShells(
      turn(
        call("e1", "exec_command", { cmd: "npm start" }, "Process running with session ID 7", T0),
        call("e2", "exec_command", { cmd: "make build" }, "Process running with session ID 8", T0 + 1_000),
        call("e3", "exec_command", { cmd: "false" }, "Process running with session ID 9", T0 + 2_000),
        call("quick", "exec_command", { cmd: "echo hi" }, "Process exited with code 0\nhi", T0 + 3_000),
        call("w1", "write_stdin", { session_id: 8 }, "Process exited with code 0", T0 + 4_000),
        call("w2", "write_stdin", { session_id: 9 }, "Process exited with code 2", T0 + 5_000),
      ),
    );
    assert.deepEqual(
      shells.map((s) => [s.id, s.name, s.state]),
      [
        ["e3", "false", "failed"],
        ["e2", "make build", "done"],
        ["e1", "npm start", "running"],
      ],
    );
  });

  void it("ends an exec_command that the chat's runner no longer holds, and a write_stdin end wins", () => {
    const lost = (id: string, session: number, end: string) => {
      const row = call(id, "exec_command", { cmd: id }, `Process running with session ID ${session}`, T0);
      return { ...row, payload: { ...row.payload, backgroundEnd: end } };
    };
    const shells = listBackgroundShells(
      turn(
        lost("gone", 1, "cancelled"),
        lost("read", 2, "cancelled"),
        lost("ok", 3, "completed"),
        call("w", "write_stdin", { session_id: 2 }, "Process exited with code 0", T0 + 1_000),
      ),
    );
    assert.deepEqual(
      Object.fromEntries(shells.map((s) => [s.id, [s.state, s.endedAt]])),
      { gone: ["stopped", null], read: ["done", T0 + 1_100], ok: ["done", null] },
    );
  });

  void it("returns the same list while no row changed", () => {
    const lister = stableShellLister();
    const bg = call("a", "Bash", { command: "x", run_in_background: true }, "Command running in background with ID: q", T0);
    const first = lister(turn(bg));
    assert.equal(lister(turn(bg, call("fg", "Read", {}, "", T0 + 1)))[0], first[0]);
    assert.equal(lister(turn(bg)), first);
    const ended = lister(turn(bg, call("k", "KillShell", { shell_id: "q" }, "", T0 + 2)));
    assert.notEqual(ended, first);
    assert.equal(ended[0]!.state, "stopped");
  });
});

void describe("row state, time and count", () => {
  void it("maps a run's status to a row state", () => {
    assert.equal(runState("running", true), "running");
    assert.equal(runState("success", false), "done");
    assert.equal(runState("failed", false), "failed");
    assert.equal(runState("cancelled", false), "stopped");
    assert.equal(runState("paused", false), "stopped");
  });

  void it("reads a live time while running and a total time once ended", () => {
    assert.equal(elapsedMs(T0, null, true, T0 + 5_000), 5_000);
    assert.equal(elapsedMs(T0, null, true, T0 - 1_000), 0, "a clock behind the start shows zero");
    assert.equal(elapsedMs(T0, T0 + 65_000, false, T0 + 999_999), 65_000);
    assert.equal(elapsedMs(T0, null, false, T0 + 1), null, "an ended task with no end time shows no time");
    assert.equal(elapsedMs(0, null, true, T0), null, "no start, no time");
  });

  void it("counts the running rows", () => {
    assert.equal(runningCount([]), 0);
    assert.equal(runningCount([{ state: "running" }, { state: "done" }, { state: "running" }, { state: "stopped" }]), 2);
  });
});
