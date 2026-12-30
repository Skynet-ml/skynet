import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { createDiagnostics, family, parsePs, problems, processName, type Machine, type PsRow } from "../src/diagnostics.ts";
import { openLocalChat } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { DateTime, WS_METHODS, type T3TraceDiagnostics } from "../src/t3.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

const at = (iso: string) => DateTime.makeUnsafe(iso);
const NONE = { _tag: "None" };
const trace = (parts: object = {}) =>
  ({ commonFailures: [], latestFailures: [], latestWarningAndErrorLogs: [], error: NONE, ...parts }) as unknown as T3TraceDiagnostics;
const row = (pid: number, parent: number, program = "/bin/tool", line = program): PsRow =>
  ({ pid, parent, startedAt: pid * 1000, cpu: pid, memoryBytes: 10, program, line });

function setup(rows: PsRow[], answer: () => T3TraceDiagnostics = trace) {
  const calls: Array<[string, unknown]> = [];
  const signals: Array<[number, string]> = [];
  const state = { rows, now: 1_000_000, onSignal: (_signal: string) => {} };
  const connection = {
    call: async (tag: string, input: unknown) => {
      calls.push([tag, input]);
      if (tag === WS_METHODS.serverGetProcessDiagnostics) return { serverPid: 10 };
      if (tag === WS_METHODS.serverGetTraceDiagnostics) return answer();
      if (tag === WS_METHODS.serverGetConfig) return { environment: { serverVersion: "1.2.3" }, observability: { logsDirectoryPath: "/data/logs" } };
      return undefined;
    },
  };
  const machine: Machine = {
    list: async () => state.rows,
    signal: (pid, signal) => { signals.push([pid, signal]); state.onSignal(signal); },
    now: () => (state.now += 10),
    system: () => "test",
    graceMs: 30,
  };
  return { api: createDiagnostics({ connection } as unknown as Context, machine), calls, signals, state };
}
const started = (pid: number) => new Date(pid * 1000).toISOString();

test("ps lines become rows, also with spaces in the program", () => {
  const rows = parsePs(
    "  12     1 Tue Dec  1 09:08:07 2026   3.5  2048 /Applications/My App/bin/x --token abc\n  13    12 Tue Dec  1 09:08:08 2026   0.0  1 gone\n",
    "  12 /Applications/My App/bin/x\n",
  );
  assert.deepEqual(rows, [{ pid: 12, parent: 1, startedAt: Date.UTC(2026, 11, 1, 9, 8, 7), cpu: 3.5, memoryBytes: 2048 * 1024, program: "/Applications/My App/bin/x", line: "/Applications/My App/bin/x --token abc" }]);
});

test("a name comes from the CLI, never from an argument", () => {
  assert.equal(processName({ program: "/usr/bin/codex", line: "/usr/bin/codex exec secret" }), "Codex");
  assert.equal(processName({ program: "/n/node", line: "/n/node /m/@anthropic-ai/claude-code/cli.js -p secret" }), "Claude Code");
  assert.equal(processName({ program: "/bin/zsh", line: "/bin/zsh -c /secret/path" }), "zsh");
  assert.equal(processName({ program: "/n/node", line: "node /srv/tool.mjs" }), "tool");
});

test("read shows the server and what it started, and no arguments", async () => {
  const { api, state, calls } = setup([row(10, 1), row(11, 10, "/bin/codex", "/bin/codex secret"), row(12, 11), row(99, 1)]);
  const report = await api.read();
  assert.deepEqual(report.processes.map(({ pid, name, canStop }) => [pid, name, canStop]), [[10, "Skynet", false], [11, "Codex", true], [12, "tool", true]]);
  assert.ok(!JSON.stringify(report).includes("secret"));
  assert.deepEqual(report.samples.map(({ cpu, memoryBytes }) => [cpu, memoryBytes]), [[33, 30]]);
  assert.equal((await api.read()).samples.length, 1);
  state.now += 5_000;
  assert.equal((await api.read()).samples.length, 2);
  state.now += 61 * 60_000;
  assert.equal((await api.read()).samples.length, 1);
  const traces = () => calls.filter(([tag]) => tag === WS_METHODS.serverGetTraceDiagnostics).length;
  const before = traces();
  await api.read();
  assert.equal(traces(), before);
  await api.read(true);
  assert.equal(traces(), before + 1);
  assert.equal(family([row(10, 1)], 7).length, 0);
});

test("stop takes only the server's own children with the same start time", async () => {
  const { api, signals, state } = setup([row(10, 1), row(11, 10), row(99, 1)]);
  for (const [pid, time] of [[10, started(10)], [99, started(99)], [11, started(12)], [50, started(50)]] as const)
    await assert.rejects(api.stopProcess(pid, time), { code: "not_found" });
  assert.deepEqual(signals, []);
  state.onSignal = () => { state.rows = [row(10, 1)]; };
  await api.stopProcess(11, started(11));
  assert.deepEqual(signals, [[11, "SIGINT"]]);
});

test("a process that ignores the first signal is ended, and a refusal is a clear error", async () => {
  const { api, signals, state } = setup([row(10, 1), row(11, 10)]);
  await api.stopProcess(11, started(11));
  assert.deepEqual(signals, [[11, "SIGINT"], [11, "SIGKILL"]]);
  state.onSignal = () => { throw Object.assign(new Error("x"), { code: "EPERM" }); };
  await assert.rejects(api.stopProcess(11, started(11)), { code: "refused" });
  state.onSignal = () => { throw Object.assign(new Error("x"), { code: "ESRCH" }); };
  await api.stopProcess(11, started(11));
});

test("the two failure lists are one, and an unreadable file is not an empty list", () => {
  const failure = { name: "git.status", cause: "Bad\nstack", traceId: "t", spanId: "s" };
  const result = problems(trace({
    commonFailures: [{ ...failure, count: 4, lastSeenAt: at("2026-01-01T00:00:00Z") }],
    latestFailures: [{ ...failure, endedAt: at("2026-01-02T00:00:00Z") }, { ...failure, name: "GET /secret/path", endedAt: at("2026-01-03T00:00:00Z") }],
    latestWarningAndErrorLogs: [{ level: "Warn", message: "m\nn", seenAt: at("2026-01-01T00:00:00Z"), traceId: "t", spanId: "s" }],
  }));
  assert.deepEqual(result.errors?.map(({ code, message, count, lastAt }) => [code, message, count, lastAt]), [
    [null, "Bad", 1, "2026-01-03T00:00:00.000Z"],
    ["git.status", "Bad", 4, "2026-01-02T00:00:00.000Z"],
  ]);
  assert.deepEqual(result.logs?.map(({ level, message }) => [level, message]), [["warning", "m"]]);
  const failed = (kind: string) => problems(trace({ error: { _tag: "Some", value: { kind, message: "x" } } }));
  assert.deepEqual(failed("trace-file-read-failed"), { errors: null, logs: null });
  assert.deepEqual(failed("trace-file-not-found"), { errors: [], logs: [] });
});

test("the logs folder is the server's own", async () => {
  const { api, calls } = setup([]);
  await api.openLogs();
  assert.deepEqual(calls.at(-1), [WS_METHODS.shellOpenInEditor, { cwd: "/data/logs", editor: "file-manager" }]);
});

test("a real T3 answers both features, and a process outside it is safe", { timeout: 90_000 }, async () => {
  const sidecar = await startSidecar(sidecarOptions(makeBaseDir()));
  const stranger = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" });
  try {
    const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    try {
      const report = await chat.diagnostics.read();
      assert.equal(report.processes[0]!.pid, report.service.pid);
      assert.ok(report.processes[0]!.memoryBytes > 1_000_000 && report.service.version);
      assert.ok(Date.now() - Date.parse(report.service.startedAt) < 90_000);
      assert.ok(Array.isArray(report.errors) && Array.isArray(report.logs));
      assert.ok(!report.processes.some(({ pid }) => pid === stranger.pid));
      await assert.rejects(chat.diagnostics.stopProcess(stranger.pid!, new Date().toISOString()), { code: "not_found" });
      assert.equal(stranger.exitCode, null);
      const wrapped = await chat.wrapped.read("Asia/Jerusalem");
      assert.deepEqual([wrapped.prompts, wrapped.chatsDone, wrapped.title, wrapped.spend], [0, 0, "regular", undefined]);
    } finally {
      chat.close();
    }
  } finally {
    stranger.kill();
    await sidecar.stop();
  }
});
