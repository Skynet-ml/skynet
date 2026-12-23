import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { describe, it } from "node:test";

import type { AgentMessage, AgentToolCall } from "@/shared/ui/agent/types";

import {
  elapsedMs,
  listBackgroundShells,
  runningCount,
  runState,
  stableShellLister,
  worksInBackground,
} from "./background-tasks.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { backgroundReasonLabel } from "../../../shared/lib/subagent-transcript.ts";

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

  void it("lists a background command only once its launch is done", () => {
    const launch = (status: AgentToolCall["status"]) =>
      listBackgroundShells(turn(call("a", "Bash", { command: "x", run_in_background: true }, "", T0, status)));
    assert.equal(launch("running").length, 0, "it can still wait for an approval");
    assert.equal(launch("done").length, 1);
  });

  void it("lists a command that another CLI left open, and says when no stop reaches it alone", () => {
    const left = (id: string, extra: Record<string, unknown>) => {
      const row = call(id, "bash", { command: id }, "", T0);
      return { ...row, payload: { ...row.payload, kind: "command", background: true, ...extra } };
    };
    const lost = { backgroundEnd: "lost", backgroundReason: "ends_with_reply" };
    assert.deepEqual(
      listBackgroundShells(turn(left("codex", {}), left("opencode", { stoppable: false }), left("over", lost))).map((s) => [
        s.id,
        s.state,
        s.canStop,
        s.reason,
      ]),
      [
        ["over", "lost", true, "ends_with_reply"],
        ["opencode", "running", false, null],
        ["codex", "running", true, null],
      ],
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

  void it("ends an exec_command on its saved end, and an agent's read fills in only a lost one", () => {
    const saved = (id: string, session: number, end: string) => {
      const row = call(id, "exec_command", { cmd: id }, `Process running with session ID ${session}`, T0);
      return { ...row, payload: { ...row.payload, backgroundEnd: end } };
    };
    const shells = listBackgroundShells(
      turn(
        saved("gone", 1, "lost"),
        saved("read", 2, "lost"),
        saved("cut", 3, "cancelled"),
        call("w", "write_stdin", { session_id: 2 }, "Process exited with code 0", T0 + 1_000),
        call("w3", "write_stdin", { session_id: 3 }, "Process exited with code -15", T0 + 2_000),
      ),
    );
    assert.deepEqual(
      Object.fromEntries(shells.map((s) => [s.id, [s.state, s.endedAt]])),
      { gone: ["lost", null], read: ["done", T0 + 1_100], cut: ["stopped", null] },
    );
  });

  void it("never shows a command that its runner forgot as done, and ends one that the agent stopped", () => {
    const shells = listBackgroundShells(
      turn(
        call("a", "exec_command", { cmd: "a" }, "Process running with session ID 1", T0),
        call("b", "exec_command", { cmd: "b" }, "Process running with session ID 2", T0),
        call("c", "exec_command", { cmd: "c" }, "Process running with session ID 3", T0),
        call("r", "write_stdin", { session_id: 1 }, "Unknown session 1", T0 + 1_000),
        call("s", "stop_command", { session_id: 2 }, "Stopped the command with session ID 2 and every process it started.", T0 + 2_000),
        call("t", "stop_command", { session_id: 3 }, "The command with session ID 3 got the stop, but its end is not confirmed yet.", T0 + 3_000),
      ),
    );
    assert.deepEqual(Object.fromEntries(shells.map((s) => [s.id, s.state])), { a: "lost", b: "stopped", c: "running" });
  });

  void it("gives a command's text, last output, exit code and reason", () => {
    const start = call("a", "exec_command", { cmd: "make all" }, "Process running with session ID 1\nOutput:\none", T0);
    const read = call("r", "write_stdin", { session_id: 1 }, "Process exited with code 2\nOutput:\ntwo", T0 + 1_000);
    const facts = (...calls: AgentToolCall[]) => {
      const { command, output, exitCode, reason } = listBackgroundShells(turn(...calls))[0]!;
      return { command, output, exitCode, reason };
    };
    assert.deepEqual(facts(start), { command: "make all", output: "one", exitCode: null, reason: null });
    assert.deepEqual(facts(start, read), { command: "make all", output: "two", exitCode: 2, reason: null });
    const end = { backgroundEnd: "cancelled", backgroundReason: "time_limit", backgroundExitCode: -9, backgroundOutput: "last" };
    assert.deepEqual(facts({ ...start, payload: { ...start.payload, ...end } }), {
      command: "make all",
      output: "last",
      exitCode: -9,
      reason: "time_limit",
    });
    assert.equal(backgroundReasonLabel("time_limit"), "agent.background.reason.time_limit");
    assert.equal(backgroundReasonLabel("ends_with_reply"), "agent.background.reason.ends_with_reply");
    assert.equal(backgroundReasonLabel("next_message"), "agent.background.reason.next_message");
    assert.equal(backgroundReasonLabel("user"), null, "the state says it");
  });

  void it("names every reason for lost work that the backend knows, in every base language", () => {
    const core = new URL("../../../../../backend/core/", import.meta.url);
    const reasons = new Set<string>();
    for (const path of readdirSync(core, { recursive: true, encoding: "utf8" })) {
      if (!path.endsWith(".py") || path.split("/").includes("tests")) continue;
      const source = readFileSync(new URL(path, core), "utf8");
      for (const [, reason] of source.matchAll(/^LOST_[A-Z_]+ = "([a-z_]+)"$/gm)) reasons.add(reason!);
    }
    assert.ok(reasons.has("chat_closed") && reasons.has("turn_ended"), "both files with reasons are read");
    const missing = [...reasons].filter((reason) => backgroundReasonLabel(reason) === null);
    assert.deepEqual(missing, [], "reasons without a label");

    const catalogs = new URL("../../../../../i18n/locales/ui/", import.meta.url);
    // A regional catalog holds only what differs from its base.
    const base = readdirSync(catalogs).filter((name) => /^([a-z]+|zh-Hans)\.json$/.test(name));
    assert.equal(base.length, 17);
    for (const name of base) {
      const texts = JSON.parse(readFileSync(new URL(name, catalogs), "utf8")) as Record<string, string>;
      const untold = [...reasons].filter((reason) => !texts[backgroundReasonLabel(reason)!]);
      assert.deepEqual(untold, [], name);
    }
  });

  void it("keeps saved output and a saved end over an older read, and takes a newer read", () => {
    const start = call("a", "exec_command", { cmd: "make" }, "Process running with session ID 1\nOutput:\nFIRST", T0);
    const read = (id: string, text: string, at: number) => call(id, "write_stdin", { session_id: 1 }, text, at);
    const running = "Process running with session ID 1\nOutput:\n";
    const old = read("r1", `${running}MID`, T0 + 1_000);
    const facts = (payload: Record<string, unknown>, ...reads: AgentToolCall[]) => {
      const { state, output, endedAt, reason } = listBackgroundShells(
        turn({ ...start, payload: { ...start.payload, ...payload } }, ...reads),
      )[0]!;
      return [state, output, endedAt, reason];
    };

    const live = { backgroundOutput: "SAVED", backgroundOutputAt: T0 + 5_000 };
    assert.deepEqual(facts(live, old), ["running", "SAVED", null, null]);
    assert.deepEqual(facts(live, old, read("r2", `${running}LATER`, T0 + 6_000)), ["running", "LATER", null, null]);
    // A read that saw the end is the last one, also when the browser's clock is behind.
    const last = read("r3", "Process exited with code 0\nOutput:\nFINAL", T0 + 2_000);
    assert.deepEqual(facts(live, last), ["done", "FINAL", T0 + 2_100, null]);

    const lost = { backgroundEnd: "lost", backgroundReason: "app_closed" };
    const saved = { ...lost, backgroundOutput: "LAST", backgroundEndedAt: T0 + 9_000 };
    const unknown = read("r4", "Unknown session 1", T0 + 9_500);
    assert.deepEqual(facts(saved, old, unknown), ["lost", "LAST", T0 + 9_000, "app_closed"]);
    assert.deepEqual(facts(lost, old, unknown), ["lost", "MID", T0 + 9_600, "app_closed"], "no saved time or output");
  });

  void it("tells a subagent that works on after its launch from one that ended", () => {
    const agent = call("a", "Agent", {}, "launched", T0);
    const works = (payload: Record<string, unknown>) => worksInBackground({ ...agent, payload });
    assert.equal(works({ kind: "subagent", background: true }), true);
    assert.equal(works({ kind: "subagent", background: true, backgroundEnd: "lost" }), false);
    assert.equal(works({ kind: "subagent" }), false);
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
