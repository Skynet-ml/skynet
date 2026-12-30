/** The Mac may sleep this long after the last agent stops, so a short gap between two turns changes nothing. */
export const RELEASE_GRACE_MS = 60_000;
const POLL_MS = 15_000;

export interface KeepAwakeOptions {
  /** Whether an agent works now. A rejection counts as "no". */
  working: () => Promise<boolean>;
  /** Whether the user lets the app hold the sleep. A rejection counts as "yes", the default. */
  allowed: () => Promise<boolean>;
  /** Electron's powerSaveBlocker. */
  blocker: {
    start: (type: "prevent-app-suspension") => number;
    stop: (id: number) => unknown;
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
