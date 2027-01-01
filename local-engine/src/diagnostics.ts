/**
 * What the T3 server and its processes do now, and what went wrong.
 *
 * The process list and the stop of a process are T3's own. `ps` adds what T3's list does not have:
 * the server itself, and the program behind a name such as `node`. T3 gets its list from a native
 * monitor. An engine without one gives an empty list, and its `signalProcess` refuses. Only then
 * `ps` gives the list and this file stops the process, with T3's limits: only the server's own
 * children, and never the server itself. Windows has no `ps`.
 */
import { execFile } from "node:child_process";
import { release } from "node:os";
import { basename } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import type { Context } from "./context.ts";
import { DateTime, WS_METHODS, type RpcSuccess, type T3TraceDiagnostics } from "./t3.ts";
import { LocalChatError, type ComputerLoad, type DiagnosticsApi, type DiagnosticsError, type DiagnosticsReport, type HistoryMinutes } from "./types.ts";

export interface PsRow {
  readonly pid: number;
  readonly parent: number;
  readonly startedAt: number;
  readonly cpu: number;
  readonly memoryBytes: number;
  readonly program: string;
  readonly line: string;
}

/** The parts of the computer that a test replaces. */
export interface Machine {
  /** Null on a computer without `ps`. */
  list(): Promise<ReadonlyArray<PsRow> | null>;
  signal(pid: number, signal: "SIGINT" | "SIGKILL"): void;
  now(): number;
  system(): string;
  power(): Promise<ComputerLoad["power"]>;
  heat(): Promise<ComputerLoad["heat"]>;
  /** How long a process may take to stop by itself. */
  readonly graceMs: number;
  /** How long the monitor goes on after the last question for the history. */
  readonly watchMs: number;
}

const HISTORY_MS = 60 * 60_000;
/** Two open screens must not add two samples for the same moment. */
const SAMPLE_GAP_MS = 2_000;
/** T3 reads its complete trace files for each answer. */
const TRACE_AGE_MS = 30_000;
const TEXT_LIMIT = 500;
/** T3's own steps: how many seconds one point of the history covers, for each length in minutes. */
const HISTORY_STEPS: Readonly<Record<HistoryMinutes, number>> = { 5: 15, 15: 30, 30: 60, 60: 120 };
/** `ProcessInfo.ThermalState` of macOS, in its order. */
const HEAT = ["normal", "fair", "serious", "critical"] as const;
const HEAT_SCRIPT = 'ObjC.import("Foundation"); $.NSProcessInfo.processInfo.thermalState';

const NAMES: Readonly<Record<string, string>> = {
  claude: "Claude Code",
  "claude-code": "Claude Code",
  codex: "Codex",
  "cursor-agent": "Cursor",
  opencode: "OpenCode",
  grok: "Grok",
  agy: "Antigravity",
};
const INTERPRETER = /^(node|bun|deno|python[\d.]*|sh|bash|zsh)$/i;

const ps = (columns: string) => ask("/bin/ps", ["-axo", columns]);

export function ask(program: string, args: string[]): Promise<string> {
  return new Promise((resolve, reject) =>
    execFile(
      program,
      args,
      // One language and time zone, so that the start time has one form.
      { env: { LC_ALL: "C", TZ: "UTC" }, maxBuffer: 32 * 1024 ** 2, timeout: 5_000 },
      (error, output) => (error ? reject(new LocalChatError("unsupported", "The computer did not answer.", { cause: error })) : resolve(output)),
    ),
  );
}

const ROW = /^\s*(\d+)\s+(\d+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})\s+([\d.]+)\s+(\d+)\s+(.*)$/;

/** `programs` has only the program of each process: a program and its arguments can both have spaces. */
export function parsePs(lines: string, programs: string): PsRow[] {
  const programOf = new Map(
    programs.split("\n").flatMap((line) => {
      const [, pid, program] = /^\s*(\d+)\s+(.+?)\s*$/.exec(line) ?? [];
      return pid && program ? [[Number(pid), program] as const] : [];
    }),
  );
  return lines.split("\n").flatMap((text) => {
    const [, pid, parent, started, cpu, kilobytes, line] = ROW.exec(text) ?? [];
    const program = programOf.get(Number(pid));
    // The process started or ended between the two lists.
    if (!pid || !program) return [];
    return [
      {
        pid: Number(pid),
        parent: Number(parent),
        startedAt: Date.parse(`${started} UTC`),
        cpu: Number(cpu),
        memoryBytes: Number(kilobytes) * 1024,
        program,
        line: line!,
      },
    ];
  });
}

/** `batteries` and `settings` are the texts of `pmset -g batt` and `pmset -g`. Null for a computer without a battery. */
export function parsePower(batteries: string, settings: string): ComputerLoad["power"] {
  const charge = /\t(\d+)%/.exec(batteries)?.[1];
  if (charge === undefined) return null;
  return {
    onBattery: batteries.includes("'Battery Power'"),
    charge: Number(charge),
    lowPowerMode: /^\s*lowpowermode\s+1\s*$/m.test(settings),
  };
}

const thisMachine: Machine = {
  async power() {
    if (process.platform !== "darwin") return null;
    return parsePower(...(await Promise.all([ask("/usr/bin/pmset", ["-g", "batt"]), ask("/usr/bin/pmset", ["-g"])])));
  },
  async heat() {
    if (process.platform !== "darwin") return null;
    return HEAT[Number.parseInt(await ask("/usr/bin/osascript", ["-l", "JavaScript", "-e", HEAT_SCRIPT]), 10)] ?? null;
  },
  async list() {
    if (process.platform === "win32") return null;
    const [lines, programs] = await Promise.all([ps("pid=,ppid=,lstart=,%cpu=,rss=,command="), ps("pid=,comm=")]);
    return parsePs(lines, programs);
  },
  signal: (pid, signal) => void process.kill(pid, signal),
  now: Date.now,
  system: () => `${process.platform === "darwin" ? "macOS (Darwin)" : process.platform} ${release()} ${process.arch}`,
  graceMs: 3_000,
  // Three times the pause between two questions of the screen.
  watchMs: 15_000,
};

/** The CLI or tool as the user knows it. The arguments themselves never leave this file: they can hold a prompt. */
export function processName({ program, line }: Pick<PsRow, "program" | "line">): string {
  const own = basename(program).replace(/^-/, "");
  if (!INTERPRETER.test(own)) return NAMES[own] ?? own;
  const rest = line.startsWith(program) ? line.slice(program.length) : line.slice(line.indexOf(" "));
  const script = rest.trim().split(/\s+/)[0] ?? "";
  if (!script.includes("/") || script.startsWith("-")) return own;
  const known = script.split("/").findLast((part) => NAMES[part]);
  return known ? NAMES[known]! : basename(script).replace(/\.[cm]?[jt]s$|\.py$/, "");
}

/** T3's monitor gives only a name, and on Windows the name of the file. */
function monitorName(command: string): string {
  const own = command.replace(/\.exe$/i, "");
  return NAMES[own.toLowerCase()] ?? own;
}

/** The server and all processes below it. */
export function family(rows: ReadonlyArray<PsRow>, serverPid: number): PsRow[] {
  const found = rows.filter((row) => row.pid === serverPid);
  // `found` grows while the loop runs, so it reaches each level of the tree.
  for (const { pid } of found) found.push(...rows.filter((row) => row.parent === pid && !found.includes(row)));
  return found;
}

/** A process below the server. `t3Start` is T3's own start time of it, which its signal needs. */
type Child = PsRow & { readonly t3Start?: number };

export function createDiagnostics({ connection }: Pick<Context, "connection">, machine: Machine = thisMachine): DiagnosticsApi {
  let samples: Array<DiagnosticsReport["samples"][number]> = [];
  let watch = null as { end: () => void; timer?: NodeJS.Timeout } | null;
  let trace: { readonly at: number; readonly answer: Promise<T3TraceDiagnostics> } | null = null;

  const readTrace = (fresh: boolean) => {
    if (!trace || fresh || machine.now() - trace.at > TRACE_AGE_MS) {
      const entry = { at: machine.now(), answer: connection.call(WS_METHODS.serverGetTraceDiagnostics, {}) };
      trace = entry;
      entry.answer.catch(() => {
        if (trace === entry) trace = null;
      });
    }
    return trace.answer;
  };
  /** T3's monitor measures only while a client follows it. So this follows it while a screen asks, and no longer. */
  const keepWatching = () => {
    let current = watch;
    if (!current) {
      const entry: NonNullable<typeof watch> = { end: () => {} };
      watch = current = entry;
      // The refusal can come before `subscribe` returns.
      entry.end = connection.subscribe(
        WS_METHODS.subscribeResourceTelemetry,
        () => ({}),
        () => {},
        () => {
          clearTimeout(entry.timer);
          if (watch === entry) watch = null;
        },
      );
      if (watch !== entry) return;
    }
    const { end } = current;
    clearTimeout(current.timer);
    current.timer = setTimeout(() => {
      end();
      watch = null;
    }, machine.watchMs);
    current.timer.unref();
  };
  const readFamily = async (): Promise<{ serverPid: number; server: PsRow | null; children: Child[] }> => {
    const [{ serverPid, processes }, rows] = await Promise.all([connection.call(WS_METHODS.serverGetProcessDiagnostics, {}), machine.list()]);
    if (processes.length || !rows) {
      const local = new Map((rows ?? []).map((row) => [row.pid, row]));
      return {
        serverPid,
        server: local.get(serverPid) ?? null,
        children: processes.map((entry) => {
          const row = local.get(entry.pid);
          return {
            pid: entry.pid,
            parent: entry.ppid,
            startedAt: entry.startTimeMs,
            t3Start: entry.startTimeMs,
            cpu: entry.cpuPercent,
            memoryBytes: entry.rssBytes,
            program: row?.program ?? monitorName(entry.command),
            line: row?.line ?? "",
          };
        }),
      };
    }
    const [server, ...children] = family(rows, serverPid);
    if (!server) throw new LocalChatError("unsupported", "The server is not in the process list.");
    return { serverPid, server, children };
  };

  return {
    async read(fresh = false) {
      const [{ serverPid, server, children }, found, config, resources, power, heat] = await Promise.all([
        readFamily(),
        readTrace(fresh),
        connection.call(WS_METHODS.serverGetConfig, {}),
        // The rest of the report is still useful without these three.
        connection.call(WS_METHODS.serverGetHostResources, {}).catch(() => null),
        machine.power().catch(() => null),
        machine.heat().catch(() => null),
      ]);
      const now = machine.now();
      const all = server ? [server, ...children] : children;
      samples = samples.filter((sample) => now - Date.parse(sample.at) <= HISTORY_MS);
      if (all.length && now - Date.parse(samples.at(-1)?.at ?? "1970-01-01") >= SAMPLE_GAP_MS)
        samples.push({
          at: new Date(now).toISOString(),
          cpu: all.reduce((sum, row) => sum + row.cpu, 0),
          memoryBytes: all.reduce((sum, row) => sum + row.memoryBytes, 0),
        });
      return {
        checkedAt: new Date(now).toISOString(),
        service: {
          version: config.environment.serverVersion,
          system: machine.system(),
          pid: serverPid,
          startedAt: server && new Date(server.startedAt).toISOString(),
        },
        processes: all.map((row) => ({
          pid: row.pid,
          startedAt: new Date(row.startedAt).toISOString(),
          name: row === server ? "Skynet" : processName(row),
          command: row.program,
          cpu: row.cpu,
          memoryBytes: row.memoryBytes,
          canStop: row !== server,
        })),
        samples: [...samples],
        ...problems(found),
        slowSteps: slowSteps(found),
        computer: resources && computerLoad(resources, config.hostPressure, power, heat),
      };
    },

    async history(minutes) {
      keepWatching();
      const input = { windowMs: minutes * 60_000, bucketMs: HISTORY_STEPS[minutes] * 1000 };
      const [{ buckets, health }, { topProcesses }] = await Promise.all([
        connection.call(WS_METHODS.serverGetResourceTelemetryHistory, input),
        connection.call(WS_METHODS.serverGetProcessResourceHistory, input),
      ]);
      const { status, lastSampleAt } = health.native;
      return {
        // The monitor's own error text can hold paths, so only its state goes on.
        monitor: { state: status, restarts: health.restartCount, sampledAt: lastSampleAt._tag === "Some" ? DateTime.formatIso(lastSampleAt.value) : null },
        points: buckets.map((bucket) => ({
          at: DateTime.formatIso(bucket.startedAt),
          cpu: bucket.avgCpuPercent,
          memoryBytes: bucket.maxRssBytes,
          readBytes: bucket.ioReadBytes,
          writtenBytes: bucket.ioWriteBytes,
        })),
        processes: topProcesses.map((entry) => ({
          id: entry.processKey,
          pid: entry.pid,
          name: entry.isServerRoot ? "Skynet" : monitorName(entry.command),
          cpuSeconds: entry.cpuSecondsApprox,
          cpu: entry.currentCpuPercent,
          averageCpu: entry.avgCpuPercent,
          peakCpu: entry.maxCpuPercent,
          peakMemoryBytes: entry.maxRssBytes,
        })),
      };
    },

    async retryMonitor() {
      const { accepted } = await connection.call(WS_METHODS.serverRetryResourceTelemetry, {});
      if (!accepted) throw new LocalChatError("unsupported", "This T3 build has no resource monitor.");
    },

    async stopProcess(pid, startedAt) {
      // The number of an ended process can belong to another program now, so the start time must fit too.
      const find = async () =>
        (await readFamily()).children.find((row) => row.pid === pid && row.startedAt === Date.parse(startedAt));
      const send = async ({ t3Start }: Child, signal: "SIGINT" | "SIGKILL") => {
        if (t3Start === undefined) return machine.signal(pid, signal);
        const { signaled, message } = await connection.call(WS_METHODS.serverSignalProcess, { pid, startTimeMs: t3Start, signal });
        // T3 also refuses a process that ended a moment ago.
        if (!signaled && (await find())) throw new LocalChatError("refused", message._tag === "Some" ? message.value : "The process did not stop.");
      };
      let child = await find();
      if (!child) throw new LocalChatError("not_found", "This process ended, or it is not a child of the server.");
      try {
        await send(child, "SIGINT");
        for (const end = machine.now() + machine.graceMs; machine.now() < end; ) {
          await sleep(Math.min(250, machine.graceMs));
          child = await find();
          if (!child) return;
        }
        await send(child, "SIGKILL");
      } catch (error) {
        // It ended between the check and the signal.
        if ((error as NodeJS.ErrnoException).code === "ESRCH") return;
        if (error instanceof LocalChatError) throw error;
        throw new LocalChatError("refused", "The process did not stop.", { cause: error });
      }
    },

    async openLogs() {
      const { observability } = await connection.call(WS_METHODS.serverGetConfig, {});
      await connection.call(WS_METHODS.shellOpenInEditor, { cwd: observability.logsDirectoryPath, editor: "file-manager" });
    },
  };
}

/** A span name can be a request with its path. Only a plain name is safe in a report that people send. */
const PLAIN_NAME = /^[\w.:-]{1,100}$/;
const oneLine = (text: string) => text.split("\n", 1)[0]!.slice(0, TEXT_LIMIT);

function levelOf(level: string): "info" | "warning" | "error" {
  if (/^(error|fatal)/i.test(level)) return "error";
  return /^warn/i.test(level) ? "warning" : "info";
}

const unread = (trace: T3TraceDiagnostics) => trace.error._tag === "Some" && trace.error.value.kind === "trace-file-read-failed";
const plainName = (name: string) => (PLAIN_NAME.test(name) ? name : null);

/** The steps that took longest, and the steps that ran most. */
export function slowSteps(trace: T3TraceDiagnostics): DiagnosticsReport["slowSteps"] {
  if (unread(trace)) return null;
  return {
    thresholdMs: trace.slowSpanThresholdMs,
    count: trace.slowSpanCount,
    slowest: trace.slowestSpans.map((span) => ({
      name: plainName(span.name),
      milliseconds: span.durationMs,
      at: DateTime.formatIso(span.endedAt),
    })),
    frequent: trace.topSpansByCount.map((span) => ({
      name: plainName(span.name),
      count: span.count,
      failures: span.failureCount,
      averageMs: span.averageDurationMs,
      longestMs: span.maxDurationMs,
    })),
  };
}

function computerLoad(
  now: RpcSuccess<typeof WS_METHODS.serverGetHostResources>,
  pressure: RpcSuccess<typeof WS_METHODS.serverGetConfig>["hostPressure"],
  power: ComputerLoad["power"],
  heat: ComputerLoad["heat"],
): ComputerLoad {
  return {
    cpu: now.cpuUtilization === null ? null : now.cpuUtilization * 100,
    cores: now.cpuCount,
    memoryFreeBytes: now.availableMemoryBytes,
    memoryTotalBytes: now.totalMemoryBytes,
    diskFreeBytes: now.diskFreeBytes ?? null,
    diskTotalBytes: now.diskTotalBytes ?? null,
    disks: (now.disks ?? [])
      .filter((disk) => disk.totalBytes > 0)
      .map((disk) => ({
        mount: disk.mount,
        label: disk.label ?? null,
        freeBytes: Math.min(disk.totalBytes, Math.max(0, disk.freeBytes)),
        totalBytes: disk.totalBytes,
        storage: disk.isT3Storage === true,
      })),
    diskLow: pressure?.disk === "elevated",
    shortOf: (["memory", "cpu", "io", "disk"] as const).filter((kind) => pressure?.[kind] === "severe"),
    power,
    heat,
  };
}

/** One list of T3's latest and most common failures. Null when T3 could not read its files: that is not "no errors". */
export function problems(trace: T3TraceDiagnostics): Pick<DiagnosticsReport, "errors" | "logs"> {
  if (unread(trace)) return { errors: null, logs: null };
  const errors = new Map<string, DiagnosticsError>();
  const add = (name: string, cause: string, count: number, at: DateTime.Utc) => {
    const id = `${name}\n${cause}`;
    const lastAt = DateTime.formatIso(at);
    const seen = errors.get(id);
    errors.set(id, {
      id,
      code: plainName(name),
      message: oneLine(cause),
      count: Math.max(count, seen?.count ?? 0),
      lastAt: seen && seen.lastAt > lastAt ? seen.lastAt : lastAt,
    });
  };
  for (const item of trace.commonFailures) add(item.name, item.cause, item.count, item.lastSeenAt);
  // T3 counts only its most common failures. A failure that is only in this list happened at least once for each entry.
  const latest = Map.groupBy(trace.latestFailures, (item) => `${item.name}\n${item.cause}`);
  for (const items of latest.values()) for (const item of items) add(item.name, item.cause, items.length, item.endedAt);
  return {
    errors: [...errors.values()].sort((a, b) => b.lastAt.localeCompare(a.lastAt)),
    logs: trace.latestWarningAndErrorLogs.map((item, index) => ({
      id: `${item.traceId}-${item.spanId}-${index}`,
      at: DateTime.formatIso(item.seenAt),
      level: levelOf(item.level),
      message: oneLine(item.message),
    })),
  };
}
