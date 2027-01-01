import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import { isWindows, type Platform } from "./platform";
import { killTree, startOptions } from "./platform/process-control";
import type { RuntimeStatus } from "./container-runtime";
import type { Timeline } from "./step-timing";

export const STOP_GRACE_MS = 15_000;

// ---------------------------------------------------------------------------
// Onboarding state machine (pure: tested in test/onboarding-state.test.ts)
// ---------------------------------------------------------------------------

export type OnboardingKind =
  | "checking"
  | "macos_too_old"
  | "runtime_stopped"
  | "image_missing"
  | "copy_docker_stopped"
  | "copy_docker_missing"
  | "copy_ask"
  | "copy_failed"
  | "starting"
  | "sign_in"
  | "ready"
  | "error";

/** Where the hosted-account sign-in is, while kind is "sign_in". */
export type SignInPhase = "waiting" | "signed_out" | "unavailable" | "unreachable" | "failed" | "declined";

export interface OnboardingState {
  kind: OnboardingKind;
  runtime: RuntimeStatus | null;
  /** Short progress step while starting, e.g. "postgres". */
  step?: string;
  /** Step timings while starting. */
  timeline?: Timeline;
  error?: string;
  /** Where a replace on the copy_ask screen saves the current database first. */
  backupDir?: string;
  url?: string;
  signIn?: SignInPhase;
}

export interface Inputs {
  /** Null on Windows: the app opens there with no container runtime. */
  runtime: RuntimeStatus | null;
}

/**
 * Decide which onboarding screen to show. On a Mac only the container runtime
 * gates startup (Postgres and every sandbox run in its VMs).
 */
export function computeOnboardingState(input: Inputs): OnboardingState {
  const { runtime } = input;
  const base = { runtime };
  if (!runtime) return { ...base, kind: "starting" };
  if (!runtime.macosOk) return { ...base, kind: "macos_too_old" };
  if (!runtime.path || !runtime.running) return { ...base, kind: "runtime_stopped" };
  return { ...base, kind: "starting" };
}

// ---------------------------------------------------------------------------
// Child processes
// ---------------------------------------------------------------------------

export interface RunOutput {
  code: number;
  stdout: string;
  stderr: string;
}

const activeCommands = new Set<ChildProcess>();
const quitCommands = new Set<ChildProcess>();

/** Kill every command started by runCommand that is still running. At a quit, those of endAtQuit too. */
export function killActiveCommands(quitting: boolean): void {
  for (const commands of quitting ? [activeCommands, quitCommands] : [activeCommands]) {
    for (const child of commands) killGroup(child);
    commands.clear();
  }
}

/** Kill a command of another module when the app quits before its end. A new start of the servers leaves it alone. */
export function endAtQuit(child: ChildProcess): void {
  quitCommands.add(child);
  child.once("close", () => quitCommands.delete(child));
}

function killGroup(child: ChildProcess): void {
  // pid is undefined when spawn failed; process.kill(-0) would signal our own group.
  if (!child.pid) return;
  if (isWindows() && (child.exitCode !== null || child.signalCode !== null)) {
    // The number can belong to another program now. A child that still holds the output must not keep the command open.
    child.stdout?.destroy();
    child.stderr?.destroy();
    return;
  }
  try {
    killTree(child.pid, "SIGKILL");
  } catch {
    child.kill("SIGKILL");
  }
}

const OUTPUT_CAP = 256 * 1024;

// Long builds stream megabytes; callers only need the end for error messages.
function tail(text: string): string {
  return text.length > OUTPUT_CAP ? text.slice(-OUTPUT_CAP) : text;
}

/** Run a command to completion and capture its output. Never throws. */
export function runCommand(
  file: string,
  args: string[],
  opts: { env: Record<string, string>; cwd?: string; timeoutMs?: number; log?: fs.WriteStream },
): Promise<RunOutput> {
  return new Promise((resolve) => {
    let stdout = "";
    let stderr = "";
    let child: ChildProcess;
    try {
      child = spawn(file, args, { env: opts.env, cwd: opts.cwd, ...startOptions(), stdio: ["ignore", "pipe", "pipe"] });
    } catch (err) {
      resolve({ code: 127, stdout: "", stderr: String(err) });
      return;
    }
    activeCommands.add(child);
    const timer = opts.timeoutMs
      ? setTimeout(() => {
          stderr += `\n[timeout after ${opts.timeoutMs} ms]`;
          killGroup(child);
        }, opts.timeoutMs)
      : null;
    child.stdout?.on("data", (d: Buffer) => {
      stdout = tail(stdout + d.toString());
      opts.log?.write(d);
    });
    child.stderr?.on("data", (d: Buffer) => {
      stderr = tail(stderr + d.toString());
      opts.log?.write(d);
    });
    child.on("error", (err) => {
      stderr += String(err);
    });
    child.on("close", (code) => {
      activeCommands.delete(child);
      if (timer) clearTimeout(timer);
      resolve({ code: code ?? 1, stdout, stderr });
    });
  });
}

/**
 * A long-running service (API or frontend). It runs in its own process group
 * so that stopping it also stops grandchildren: `uv run` starts Python as a
 * child, and SIGTERM to uv alone would orphan the server.
 *
 * Windows has no SIGTERM, so there a closed stdin asks the service to stop (see
 * pythonCommand), and only the end of the grace period kills the tree.
 */
export class ManagedProcess {
  private child: ChildProcess | null = null;
  private exitPromise: Promise<void> | null = null;
  exited = false;
  exitCode: number | null = null;

  constructor(
    readonly name: string,
    private readonly file: string,
    private readonly args: string[],
    private readonly opts: { env: Record<string, string>; cwd: string; logFile: string; platform?: Platform },
  ) {}

  start(): void {
    const log = fs.openSync(this.opts.logFile, "a");
    this.child = spawn(this.file, this.args, {
      env: this.opts.env,
      cwd: this.opts.cwd,
      ...startOptions(this.opts.platform),
      stdio: [isWindows(this.opts.platform) ? "pipe" : "ignore", log, log],
    });
    // A service that exits first breaks the pipe; its exit is handled below.
    this.child.stdin?.on("error", () => {});
    fs.closeSync(log);
    this.exitPromise = new Promise((resolve) => {
      this.child!.on("exit", (code) => {
        this.exited = true;
        this.exitCode = code;
        // The leader can exit before its children. Sweep the group now: later the
        // pid may belong to an unrelated process. On Windows it already may, and
        // the job object of pythonCommand ends the children.
        if (!isWindows(this.opts.platform)) this.signal("SIGKILL");
        resolve();
      });
      this.child!.on("error", () => {
        this.exited = true;
        resolve();
      });
    });
  }

  get pid(): number | undefined {
    return this.child?.pid;
  }

  private signal(sig: NodeJS.Signals): void {
    const pid = this.child?.pid;
    if (!pid) return;
    try {
      killTree(pid, sig, this.opts.platform);
    } catch {
      // After the leader exits, its bare pid is free for reuse.
      if (this.exited) return;
      try {
        process.kill(pid, sig);
      } catch {
        // Already gone.
      }
    }
  }

  /** SIGTERM the process group (on Windows: close stdin), then SIGKILL after the grace period. */
  async stop(graceMs = STOP_GRACE_MS): Promise<void> {
    if (!this.child || !this.exitPromise || this.exited) return;
    if (isWindows(this.opts.platform)) this.child.stdin?.end();
    else this.signal("SIGTERM");
    const timedOut = await Promise.race([
      this.exitPromise.then(() => false),
      new Promise<boolean>((r) => setTimeout(() => r(true), graceMs)),
    ]);
    if (timedOut) this.signal("SIGKILL");
    await this.exitPromise;
  }
}

/** GET a URL and return its status code, or 0 when the request fails. */
export function httpStatus(url: string, timeoutMs = 3_000): Promise<number> {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout: timeoutMs }, (res) => {
      res.resume();
      resolve(res.statusCode ?? 0);
    });
    req.on("timeout", () => req.destroy());
    req.on("error", () => resolve(0));
  });
}

/** Poll until `check` returns true. Fails early when `alive` returns false. */
export async function waitFor(
  what: string,
  check: () => Promise<boolean>,
  opts: { timeoutMs: number; intervalMs?: number; alive?: () => boolean },
): Promise<void> {
  const deadline = Date.now() + opts.timeoutMs;
  while (Date.now() < deadline) {
    if (await check()) return;
    if (opts.alive && !opts.alive()) throw new Error(`${what} exited before it was ready`);
    await new Promise((r) => setTimeout(r, opts.intervalMs ?? 500));
  }
  throw new Error(`${what} was not ready after ${Math.round(opts.timeoutMs / 1000)} s`);
}
