import fs from "node:fs";
import path from "node:path";

/** The backend reads this file before it sends a push to a paired phone (core/local/remote/handlers/notify.py). */
export const WINDOW_USE_FILE = "window-use.json";
/** Input comes many times in a second, and the backend only asks about the last minute. */
const WRITE_EVERY_MS = 5_000;

/** The part of a BrowserWindow that tells about its use. */
export interface UsedWindow {
  isFocused(): boolean;
  on(event: "focus" | "blur" | "closed", listener: () => void): unknown;
  webContents: { on(event: "input-event", listener: () => void): unknown };
}

/**
 * Keep the focus of the window and the time of its last use in a private file
 * of the local state folder, as the control file of the agent browser does. It
 * needs no port, and a new start of the backend finds the present state.
 *
 * A crash can leave `focused` on, but `used_at` is then too old after a minute.
 */
export function watchWindowUse(win: UsedWindow, stateDir: string, log: (line: string) => void, now: () => number = Date.now): void {
  const file = path.join(stateDir, WINDOW_USE_FILE);
  let usedAt = 0;
  const write = (focused: boolean) => {
    try {
      fs.writeFileSync(`${file}.tmp`, JSON.stringify({ focused, used_at: usedAt }), { mode: 0o600 });
      fs.renameSync(`${file}.tmp`, file);
    } catch (err) {
      // An old file counts for at most a minute, so the phone still gets its push.
      log(`could not save the window use: ${(err as Error).message}`);
    }
  };
  const used = () => {
    usedAt = now();
    write(true);
  };
  win.on("focus", used);
  win.on("blur", () => write(false));
  win.on("closed", () => write(false));
  win.webContents.on("input-event", () => {
    // The pointer also sends input when it only moves over a window without the focus.
    if (win.isFocused() && Math.abs(now() - usedAt) >= WRITE_EVERY_MS) used();
  });
}
