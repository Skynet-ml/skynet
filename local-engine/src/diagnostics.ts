/**
 * What the T3 server and its processes do now, and what went wrong.
 *
 * T3 gets its process list from a native monitor that Skynet does not ship, so its own list is
 * empty and its `signalProcess` refuses. T3 still tells its process id. This file reads the rest
 * from `ps`, with T3's limits: only the server's own children, and never the server itself.
 */
import { execFile } from "node:child_process";
import { release } from "node:os";
import { basename } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import type { Context } from "./context.ts";
import { DateTime, WS_METHODS, type T3TraceDiagnostics } from "./t3.ts";
import { LocalChatError, type DiagnosticsApi, type DiagnosticsError, type DiagnosticsReport } from "./types.ts";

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
  list(): Promise<ReadonlyArray<PsRow>>;
  signal(pid: number, signal: "SIGINT" | "SIGKILL"): void;
  now(): number;
  system(): string;
  /** How long a process may take to stop by itself. */
  readonly graceMs: number;
}

const HISTORY_MS = 60 * 60_000;
/** Two open screens must not add two samples for the same moment. */
const SAMPLE_GAP_MS = 2_000;
/** T3 reads its complete trace files for each answer. */
const TRACE_AGE_MS = 30_000;
const TEXT_LIMIT = 500;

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

function ps(columns: string): Promise<string> {
  return new Promise((resolve, reject) =>
    execFile(
      "/bin/ps",
      ["-axo", columns],
      // One language and time zone, so that the start time has one form.
      { env: { LC_ALL: "C", TZ: "UTC" }, maxBuffer: 32 * 1024 ** 2, timeout: 5_000 },
      (error, output) => (error ? reject(new LocalChatError("unsupported", "The process list did not load.", { cause: error })) : resolve(output)),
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

const thisMachine: Machine = {
  async list() {
    if (process.platform === "win32") throw new LocalChatError("unsupported", "Windows has no ps.");
    const [lines, programs] = await Promise.all([ps("pid=,ppid=,lstart=,%cpu=,rss=,command="), ps("pid=,comm=")]);
    return parsePs(lines, programs);
  },
  signal: (pid, signal) => void process.kill(pid, signal),
  now: Date.now,
  system: () => `${process.platform === "darwin" ? "macOS (Darwin)" : process.platform} ${release()} ${process.arch}`,
  graceMs: 3_000,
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

/** The server and all processes below it. */
export function family(rows: ReadonlyArray<PsRow>, serverPid: number): PsRow[] {
  const found = rows.filter((row) => row.pid === serverPid);
  // `found` grows while the loop runs, so it reaches each level of the tree.
  for (const { pid } of found) found.push(...rows.filter((row) => row.parent === pid && !found.includes(row)));
  return found;
}

export function createDiagnostics({ connection }: Pick<Context, "connection">, machine: Machine = thisMachine): DiagnosticsApi {
  let samples: Array<DiagnosticsReport["samples"][number]> = [];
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
  const readFamily = async () => {
    const [{ serverPid }, rows] = await Promise.all([connection.call(WS_METHODS.serverGetProcessDiagnostics, {}), machine.list()]);
    const [server, ...children] = family(rows, serverPid);
    if (!server) throw new LocalChatError("unsupported", "The server is not in the process list.");
    return { server, children };
  };

  return {
    async read(fresh = false) {
      const [{ server, children }, found, config] = await Promise.all([
        readFamily(),
        readTrace(fresh),
        connection.call(WS_METHODS.serverGetConfig, {}),
      ]);
      const now = machine.now();
      const all = [server, ...children];
      samples = samples.filter((sample) => now - Date.parse(sample.at) <= HISTORY_MS);
      if (now - Date.parse(samples.at(-1)?.at ?? "1970-01-01") >= SAMPLE_GAP_MS)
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
          pid: server.pid,
          startedAt: new Date(server.startedAt).toISOString(),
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
      };
    },

    async stopProcess(pid, startedAt) {
      // The number of an ended process can belong to another program now, so the start time must fit too.
      const find = async () =>
        (await readFamily()).children.find((row) => row.pid === pid && row.startedAt === Date.parse(startedAt));
      if (!(await find())) throw new LocalChatError("not_found", "This process ended, or it is not a child of the server.");
      try {
        machine.signal(pid, "SIGINT");
        for (const end = machine.now() + machine.graceMs; machine.now() < end; ) {
          await sleep(Math.min(250, machine.graceMs));
          if (!(await find())) return;
        }
        machine.signal(pid, "SIGKILL");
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

/** One list of T3's latest and most common failures. Null when T3 could not read its files: that is not "no errors". */
export function problems(trace: T3TraceDiagnostics): Pick<DiagnosticsReport, "errors" | "logs"> {
  if (trace.error._tag === "Some" && trace.error.value.kind === "trace-file-read-failed") return { errors: null, logs: null };
  const errors = new Map<string, DiagnosticsError>();
  const add = (name: string, cause: string, count: number, at: DateTime.Utc) => {
    const id = `${name}\n${cause}`;
    const lastAt = DateTime.formatIso(at);
    const seen = errors.get(id);
    errors.set(id, {
      id,
      code: PLAIN_NAME.test(name) ? name : null,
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
