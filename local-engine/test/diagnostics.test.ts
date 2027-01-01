import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import type { Context } from "../src/context.ts";
import { createDiagnostics, family, parsePower, parsePs, problems, processName, type Machine, type PsRow } from "../src/diagnostics.ts";
import { openLocalChat } from "../src/index.ts";
import { startSidecar } from "../src/sidecar.ts";
import { DateTime, WS_METHODS, type T3TraceDiagnostics } from "../src/t3.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

const at = (iso: string) => DateTime.makeUnsafe(iso);
const NONE = { _tag: "None" };
const trace = (parts: object = {}) =>
  ({ commonFailures: [], latestFailures: [], latestWarningAndErrorLogs: [], slowestSpans: [], topSpansByCount: [], slowSpanThresholdMs: 1000, slowSpanCount: 0, error: NONE, ...parts }) as unknown as T3TraceDiagnostics;
const row = (pid: number, parent: number, program = "/bin/tool", line = program): PsRow =>
  ({ pid, parent, startedAt: pid * 1000, cpu: pid, memoryBytes: 10, program, line });

function setup(rows: PsRow[], answer: () => T3TraceDiagnostics = trace) {
  const calls: Array<[string, unknown]> = [];
  const signals: Array<[number, string]> = [];
  const state = { resources: { sampledAt: 1, cpuUtilization: 0.25, cpuCount: 8, availableMemoryBytes: 2, totalMemoryBytes: 8, disks: [{ mount: "/", freeBytes: 3, totalBytes: 9, isT3Storage: true }, { mount: "/Volumes/X", label: "Backup", freeBytes: 1, totalBytes: 4 }] } as object | null, rows, windows: false, monitored: [] as object[], now: 1_000_000, onSignal: (_signal: string) => {}, sent: [] as object[], refusal: null as string | null };
  const connection = {
    call: async (tag: string, input: unknown) => {
      calls.push([tag, input]);
      if (tag === WS_METHODS.serverGetProcessDiagnostics) return { serverPid: 10, processes: state.monitored };
      if (tag === WS_METHODS.serverSignalProcess) {
        const sent = input as { pid: number; startTimeMs: number; signal: string };
        state.sent.push(sent);
        const message = state.refusal;
        if (message === null) state.onSignal(sent.signal);
        return { ...sent, signaled: message === null, message: message === null ? NONE : { _tag: "Some", value: message } };
      }
      if (tag === WS_METHODS.serverGetTraceDiagnostics) return answer();
      if (tag === WS_METHODS.serverGetConfig) return { environment: { serverVersion: "1.2.3" }, observability: { logsDirectoryPath: "/data/logs" }, hostPressure: { memory: "severe", cpu: "elevated", io: "none", disk: "none" } };
      if (tag === WS_METHODS.serverGetHostResources) {
        if (state.resources === null) throw new Error("no answer");
        return state.resources;
      }
      return undefined;
    },
  };
  const machine: Machine = {
    list: async () => (state.windows ? null : state.rows),
    signal: (pid, signal) => { signals.push([pid, signal]); state.onSignal(signal); },
    now: () => (state.now += 10),
    system: () => "test",
    power: async () => ({ onBattery: true, charge: 40, lowPowerMode: false }),
    heat: async () => "serious",
    graceMs: 30,
    watchMs: 40,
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

test("the slow steps keep only plain names, and the load of the computer is part of the report", async () => {
  const span = (name: string) => ({ name, durationMs: 2500, endedAt: at("2026-01-01T00:00:00Z"), traceId: "t", spanId: "s" });
  const answer = trace({
    slowSpanCount: 2,
    slowestSpans: [span("git.status"), span("GET /secret/path")],
    topSpansByCount: [{ name: "sql.execute", count: 9, failureCount: 1, totalDurationMs: 90, averageDurationMs: 10, maxDurationMs: 30 }],
  });
  const { api, state } = setup([row(10, 1)], () => answer);
  const report = await api.read();
  assert.ok(!JSON.stringify(report).includes("secret"));
  assert.deepEqual(report.slowSteps?.slowest.map(({ name, milliseconds }) => [name, milliseconds]), [["git.status", 2500], [null, 2500]]);
  assert.deepEqual(report.slowSteps?.frequent, [{ name: "sql.execute", count: 9, failures: 1, averageMs: 10, longestMs: 30 }]);
  assert.deepEqual(report.computer, {
    cpu: 25, cores: 8, memoryFreeBytes: 2, memoryTotalBytes: 8, diskFreeBytes: null, diskTotalBytes: null, diskLow: false, shortOf: ["memory"], heat: "serious",
    disks: [{ mount: "/", label: null, freeBytes: 3, totalBytes: 9, storage: true }, { mount: "/Volumes/X", label: "Backup", freeBytes: 1, totalBytes: 4, storage: false }],
    power: { onBattery: true, charge: 40, lowPowerMode: false },
  });
  state.resources = {
    ...state.resources, diskFreeBytes: 5, diskTotalBytes: 20,
    disks: [{ mount: "/", freeBytes: 5, totalBytes: 20, isT3Storage: true }, { mount: "/Volumes/Work", label: "Work", freeBytes: 30, totalBytes: 40 }],
  };
  assert.deepEqual((await api.read()).computer?.disks, [
    { mount: "/", label: null, freeBytes: 5, totalBytes: 20, storage: true },
    { mount: "/Volumes/Work", label: "Work", freeBytes: 30, totalBytes: 40, storage: false },
  ]);
  state.resources = null;
  assert.equal((await api.read()).computer, null);
  assert.equal((await setup([row(10, 1)], () => trace({ error: { _tag: "Some", value: { kind: "trace-file-read-failed", message: "x" } } })).api.read()).slowSteps, null);
});

test("the power of a Mac comes from pmset, and a Mac without a battery has none", () => {
  const battery = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t87%; discharging; 3:10 remaining present: true\n";
  assert.deepEqual(parsePower(battery, " standby 1\n lowpowermode         1\n"), { onBattery: true, charge: 87, lowPowerMode: true });
  assert.deepEqual(parsePower(battery.replace("Battery Power", "AC Power"), " lowpowermode 0\n"), { onBattery: false, charge: 87, lowPowerMode: false });
  assert.equal(parsePower("Now drawing from 'AC Power'\n", ""), null);
});

test("the history is the monitor's own, without its error text, and a build without a monitor refuses a retry", async () => {
  const answers: Record<string, unknown> = {
    [WS_METHODS.serverGetResourceTelemetryHistory]: {
      buckets: [{ startedAt: at("2026-01-01T00:00:00Z"), endedAt: at("2026-01-01T00:01:00Z"), avgCpuPercent: 12, maxCpuPercent: 90, maxRssBytes: 7, ioReadBytes: 5, ioWriteBytes: 6, maxProcessCount: 2 }],
      health: { native: { status: "degraded", lastSampleAt: { _tag: "Some", value: at("2026-01-01T00:00:30Z") }, lastError: { _tag: "Some", value: "/secret/path" } }, restartCount: 3 },
    },
    [WS_METHODS.serverRetryResourceTelemetry]: { accepted: false },
    [WS_METHODS.serverGetProcessResourceHistory]: {
      topProcesses: [
        { processKey: "10:1", pid: 10, command: "node", isServerRoot: true, cpuSecondsApprox: 3, currentCpuPercent: 1, avgCpuPercent: 2, maxCpuPercent: 4, maxRssBytes: 8 },
        { processKey: "11:1", pid: 11, command: "codex.exe", isServerRoot: false, cpuSecondsApprox: 5, currentCpuPercent: 6, avgCpuPercent: 7, maxCpuPercent: 9, maxRssBytes: 10 },
      ],
      error: { _tag: "Some", value: { message: "/secret/path" } },
    },
  };
  const calls: unknown[] = [];
  const api = createDiagnostics({ connection: { subscribe: () => () => {}, call: async (tag: string, input: unknown) => { calls.push(input); return answers[tag]; } } } as unknown as Context);
  const history = await api.history(30);
  assert.deepEqual(calls, [{ windowMs: 1_800_000, bucketMs: 60_000 }, { windowMs: 1_800_000, bucketMs: 60_000 }]);
  assert.deepEqual(history, {
    monitor: { state: "degraded", restarts: 3, sampledAt: "2026-01-01T00:00:30.000Z" },
    points: [{ at: "2026-01-01T00:00:00.000Z", cpu: 12, memoryBytes: 7, readBytes: 5, writtenBytes: 6 }],
    processes: [
      { id: "10:1", pid: 10, name: "Skynet", cpuSeconds: 3, cpu: 1, averageCpu: 2, peakCpu: 4, peakMemoryBytes: 8 },
      { id: "11:1", pid: 11, name: "Codex", cpuSeconds: 5, cpu: 6, averageCpu: 7, peakCpu: 9, peakMemoryBytes: 10 },
    ],
  });
  await assert.rejects(api.retryMonitor(), { code: "unsupported" });
  answers[WS_METHODS.serverRetryResourceTelemetry] = { accepted: true };
  await api.retryMonitor();
});

test("the monitor measures while a screen asks, one time for all questions, and stops after the last one", async () => {
  const { state } = setup([]);
  let started = 0;
  let ended = 0;
  let refuse = (_error: Error) => {};
  const connection = {
    subscribe: (tag: string, _input: unknown, _onItem: unknown, onError: typeof refuse) => {
      assert.equal(tag, WS_METHODS.subscribeResourceTelemetry);
      started += 1;
      refuse = onError;
      return () => { ended += 1; };
    },
    call: async (tag: string) =>
      tag === WS_METHODS.serverGetProcessResourceHistory
        ? { topProcesses: [] }
        : { buckets: [], health: { native: { status: "healthy", lastSampleAt: NONE }, restartCount: 0 } },
  };
  const api = createDiagnostics({ connection } as unknown as Context, { watchMs: 200, now: () => state.now } as Machine);
  assert.equal(started, 0);
  await Promise.all([api.history(5), api.history(60)]);
  for (let turn = 0; turn < 4; turn++) {
    await sleep(80);
    await api.history(5);
  }
  assert.deepEqual([started, ended], [1, 0]);
  await sleep(300);
  assert.deepEqual([started, ended], [1, 1]);
  await api.history(5);
  assert.deepEqual([started, ended], [2, 1]);
  // The server ended it, so the next question starts a new one.
  refuse(new Error("gone"));
  await api.history(5);
  assert.equal(started, 3);
  await sleep(300);
  assert.equal(ended, 2);
});

test("Windows shows the processes of T3's monitor, and the rest of the report without a monitor", async () => {
  const { api, state, signals } = setup([]);
  state.windows = true;
  const empty = await api.read();
  assert.deepEqual([empty.processes, empty.samples, empty.service.pid, empty.service.startedAt], [[], [], 10, null]);
  state.monitored = [{ pid: 11, ppid: 10, startTimeMs: 11_000, cpuPercent: 5, rssBytes: 7, command: "claude.exe" }];
  const { processes, samples } = await api.read();
  assert.deepEqual(processes, [{ pid: 11, startedAt: started(11), name: "Claude Code", command: "Claude Code", cpu: 5, memoryBytes: 7, canStop: true }]);
  assert.deepEqual(samples.map(({ cpu, memoryBytes }) => [cpu, memoryBytes]), [[5, 7]]);
  await assert.rejects(api.stopProcess(11, started(12)), { code: "not_found" });
  state.onSignal = () => { state.monitored = []; };
  await api.stopProcess(11, started(11));
  assert.deepEqual([signals, state.sent], [[], [{ pid: 11, startTimeMs: 11_000, signal: "SIGINT" }]]);
});

test("with T3's monitor, its list and its signal count, and ps adds only the server and the program", async () => {
  const { api, state, signals } = setup([row(10, 1), row(11, 10, "/n/node", "/n/node /m/@anthropic-ai/claude-code/cli.js -p secret"), row(12, 10)]);
  const entry = { pid: 11, ppid: 10, startTimeMs: 11_500, cpuPercent: 5, rssBytes: 7, command: "node" };
  state.monitored = [entry];
  const { processes } = await api.read();
  assert.deepEqual(processes.map(({ pid, name, cpu, memoryBytes, canStop }) => [pid, name, cpu, memoryBytes, canStop]), [[10, "Skynet", 10, 10, false], [11, "Claude Code", 5, 7, true]]);

  // It does not stop by itself, so the second signal ends it.
  await api.stopProcess(11, new Date(11_500).toISOString());
  assert.deepEqual(state.sent, [{ pid: 11, startTimeMs: 11_500, signal: "SIGINT" }, { pid: 11, startTimeMs: 11_500, signal: "SIGKILL" }]);
  assert.deepEqual(signals, [], "the adapter itself sends nothing");

  state.refusal = "Process 11 is not a signalable T3 backend descendant.";
  await assert.rejects(api.stopProcess(11, new Date(11_500).toISOString()), { code: "refused", message: state.refusal });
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
      assert.ok(Date.now() - Date.parse(report.service.startedAt!) < 90_000);
      assert.ok(Array.isArray(report.errors) && Array.isArray(report.logs));
      assert.ok(!report.processes.some(({ pid }) => pid === stranger.pid));
      await assert.rejects(chat.diagnostics.stopProcess(stranger.pid!, new Date().toISOString()), { code: "not_found" });
      assert.equal(stranger.exitCode, null);
      const history = await chat.diagnostics.history(5);
      assert.ok(["starting", "healthy", "degraded", "unavailable", "stopped"].includes(history.monitor.state));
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

test("a monitor that the server refuses at once does not stop the answer, and the next question asks again", async () => {
  let asked = 0;
  const connection = {
    subscribe: (_tag: string, _input: unknown, _onItem: unknown, onError: (error: Error) => void) => {
      asked += 1;
      onError(new Error("refused"));
      return () => {};
    },
    call: async (tag: string) =>
      tag === WS_METHODS.serverGetProcessResourceHistory
        ? { topProcesses: [] }
        : { buckets: [], health: { native: { status: "healthy", lastSampleAt: NONE }, restartCount: 0 } },
  };
  const api = createDiagnostics({ connection } as unknown as Context, { watchMs: 200, now: () => 0 } as Machine);
  await api.history(5);
  await api.history(5);
  assert.equal(asked, 2);
});
