import { type ChildProcess, spawn } from "node:child_process";
import { withoutAppImage } from "./platform/linux";

/** The Mac may sleep this long after the last agent stops, so a short gap between two turns changes nothing. */
export const RELEASE_GRACE_MS = 60_000;
const POLL_MS = 15_000;

export interface KeepAwakeOptions {
  /** Whether an agent works now. A rejection counts as "no". */
  working: () => Promise<boolean>;
  /** Whether the user lets the app hold the sleep. A rejection counts as "yes", the default. */
  allowed: () => Promise<boolean>;
  /** Electron's powerSaveBlocker, or `systemdBlocker` on Linux. */
  blocker: SleepBlocker;
}

export interface SleepBlocker {
  start: (type: "prevent-app-suspension") => number;
  stop: (id: number) => unknown;
}

/** As in T3: systemd starts the command only after it gave the lock, and the command ends with the app. */
const INHIBIT = ["--what=sleep", "--who=Skynet", "--why=Agents are working", "--mode=block", "sh", "-c", 'while kill -0 "$0" 2>/dev/null; do sleep 5; done'];
const RETRY_FIRST_MS = 5_000;
const RETRY_MAX_MS = 10 * 60_000;

/**
 * The sleep blocker of Linux, in the way of T3 Code: `systemd-inhibit` holds
 * the lock. A hold that ends by itself starts again after 5 s, and each next
 * time after double that, up to 10 minutes: a computer can have no systemd.
 */
export function systemdBlocker(log: (line: string) => void): SleepBlocker {
  const holds = new Map<number, () => void>();
  let next = 0;
  return {
    start: () => {
      const id = next++;
      let wait = RETRY_FIRST_MS;
      let child: ChildProcess | undefined;
      let timer: NodeJS.Timeout | undefined;
      const hold = (): void => {
        let ended = false;
        const end = (why: string): void => {
          // A program that cannot start can give both "error" and "exit".
          if (ended || !holds.has(id)) return;
          ended = true;
          log(`keep awake: systemd-inhibit ended (${why}); next try in ${wait / 1000} s`);
          timer = setTimeout(hold, wait);
          wait = Math.min(wait * 2, RETRY_MAX_MS);
        };
        child = spawn("systemd-inhibit", [...INHIBIT, String(process.pid)], { stdio: "ignore", env: withoutAppImage(process.env) });
        child.on("error", (err) => end(err.message));
        child.on("exit", (code, signal) => end(signal ?? `code ${code}`));
      };
      holds.set(id, () => {
        clearTimeout(timer);
        child?.kill();
      });
      hold();
      return id;
    },
    stop: (id) => {
      const end = holds.get(id);
      holds.delete(id);
      end?.();
    },
  };
}

/**
 * Keep the computer awake while an agent works, also with the window hidden.
 * The display may still sleep. As T3 Code, the hold ends 60 s after the work,
 * and at the next check when the user turns it off.
 *
 * Returns:
 *   Stops the checks and ends the hold at once.
 */
export function keepAwake({ working, allowed, blocker }: KeepAwakeOptions): () => void {
  let hold: number | null = null;
  let lastWork = 0;
  let stopped = false;
  let checking = false;
  const release = (): void => {
    if (hold !== null) blocker.stop(hold);
    hold = null;
  };
  const check = async (): Promise<void> => {
    // A slow answer must not start a second check behind it.
    if (checking) return;
    checking = true;
    const may = await allowed().catch(() => true);
    const works = may && (await working().catch(() => false));
    checking = false;
    if (stopped) return;
    if (works) {
      lastWork = Date.now();
      hold ??= blocker.start("prevent-app-suspension");
    } else if (!may || Date.now() - lastWork >= RELEASE_GRACE_MS) release();
  };
  void check();
  const timer = setInterval(() => void check(), POLL_MS);
  return () => {
    stopped = true;
    clearInterval(timer);
    release();
  };
}
