import { execFile } from "node:child_process";
import { isMac } from "./platform";

/** A window asks each minute and at each change of focus. */
const FRESH_MS = 30_000;
const SCRIPT = 'ObjC.import("Foundation"); Boolean($.NSProcessInfo.processInfo.isLowPowerModeEnabled)';

const askMac = (): Promise<string> =>
  new Promise((resolve, reject) => {
    execFile("/usr/bin/osascript", ["-l", "JavaScript", "-e", SCRIPT], { timeout: 1_500 }, (err, out) => (err ? reject(err) : resolve(out)));
  });

/**
 * Read whether this computer is in Low Power Mode. Electron's powerMonitor
 * knows only the battery, and work on battery is not this mode.
 *
 * Returns:
 *   Reads the mode, at most once in 30 seconds. Null when it is not known: an error, or not a Mac.
 */
export function lowPowerReader(platform?: NodeJS.Platform, ask: () => Promise<string> = askMac): () => Promise<boolean | null> {
  let last: { at: number; mode: Promise<boolean | null> } | null = null;
  return () => {
    if (!isMac(platform)) return Promise.resolve(null);
    if (last === null || Date.now() - last.at >= FRESH_MS) {
      last = {
        at: Date.now(),
        mode: ask().then(
          (text) => ({ true: true, false: false })[text.trim()] ?? null,
          () => null,
        ),
      };
    }
    return last.mode;
  };
}
