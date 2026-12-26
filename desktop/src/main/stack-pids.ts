import fs from "node:fs";
import path from "node:path";
import { isWindows, type Platform } from "./platform";
import { STOP_GRACE_MS } from "./supervisor";

/**
 * A crash or force quit skips the before-quit cleanup, and the API and web
 * server keep running under launchd. Each service start records its process
 * group here; the next launch stops the recorded groups before it picks ports.
 */
export const PIDS_FILE = "stack.pids";

export interface PidEntry {
  role: string;
  /** Process group id; the group leader has this pid. */
  pgid: number;
  /**
   * The leader's start time as `ps -o lstart=` prints it. A pid plus its start
   * time names one process; the command line does not, because next-server
   * renames its process title after it starts.
   */
  started: string;
}

export interface SweepDeps {
  /** The start time of a pid, or null when no such process exists. */
  startOf(pid: number): Promise<string | null>;
  /** Signal the group of this leader. */
  kill(pgid: number, signal: NodeJS.Signals): void;
  sleep(ms: number): Promise<void>;
  log(line: string): void;
  graceMs?: number;
  platform?: Platform;
}

export function readPids(dataDir: string): PidEntry[] {
  try {
    const raw = JSON.parse(fs.readFileSync(path.join(dataDir, PIDS_FILE), "utf8")) as unknown;
    if (!Array.isArray(raw)) return [];
    return raw.filter(
      (e): e is PidEntry =>
        typeof e === "object" &&
        e !== null &&
        typeof e.role === "string" &&
        Number.isInteger(e.pgid) &&
        e.pgid > 1 &&
        typeof e.started === "string" &&
        e.started.length > 0,
    );
  } catch {
    return [];
  }
}

export function recordPid(dataDir: string, entry: PidEntry): void {
  const entries = readPids(dataDir).filter((e) => e.role !== entry.role);
  entries.push(entry);
  fs.writeFileSync(path.join(dataDir, PIDS_FILE), JSON.stringify(entries));
}

export function clearPids(dataDir: string): void {
  fs.rmSync(path.join(dataDir, PIDS_FILE), { force: true });
}

export { startTimeOf as psStartOf } from "./platform/process-control";

/**
 * Stop each recorded group whose leader still has the recorded start time,
 * then delete the file. A pid that is gone, or that now belongs to another program,
 * is left alone: only processes this app started are signalled.
 */
export async function sweepOrphans(dataDir: string, deps: SweepDeps): Promise<number> {
  const running = async (entries: PidEntry[]): Promise<PidEntry[]> => {
    const starts = await Promise.all(entries.map((e) => deps.startOf(e.pgid)));
    return entries.filter((e, i) => starts[i] === e.started);
  };
  const live = await running(readPids(dataDir));
  for (const e of live) {
    deps.log(`stopping leftover ${e.role} (pgid ${e.pgid}) from an earlier session`);
    signalGroup(e.pgid, isWindows(deps.platform) ? "SIGKILL" : "SIGTERM", deps);
  }
  // On Windows the crash of the app already asked the API to stop (pythonCommand), and a second
  // kill of a number that Windows gave to another program would end that program.
  if (isWindows(deps.platform)) {
    clearPids(dataDir);
    return live.length;
  }
  const deadline = Date.now() + (deps.graceMs ?? STOP_GRACE_MS);
  let remaining = live;
  while (remaining.length && Date.now() < deadline) {
    await deps.sleep(250);
    remaining = await running(remaining);
  }
  for (const e of remaining) signalGroup(e.pgid, "SIGKILL", deps);
  // The leader can exit before its children (uv before python); sweep each group once more.
  for (const e of live) signalGroup(e.pgid, "SIGKILL", deps);
  clearPids(dataDir);
  return live.length;
}

function signalGroup(pgid: number, signal: NodeJS.Signals, deps: SweepDeps): void {
  try {
    deps.kill(pgid, signal);
  } catch {
    // The group is already gone.
  }
}
