import fs from "node:fs";
import type { App, IpcMain, IpcMainInvokeEvent, PowerSaveBlocker, WebContents } from "electron";
import { isWindows, type Platform } from "./platform";

/** "Keep this computer awake while an agent works" and "Start at login" (SKY-1710). */

/** The file in the data folder that keeps the wish. It is not a limit of the phone, so it needs no dialog. */
export const REMOTE_POWER_FILE = "remote-power.json";

/**
 * Keep the computer awake while a turn runs. The web app reports the start and the end of each turn, also of a
 * turn that fails or that the user stops. When its page goes away, nobody reports the end, so `endAll` ends them all.
 */
export class KeepAwake {
  private readonly turns = new Set<string>();
  private lock: number | null = null;
  private on: boolean;

  constructor(
    private readonly blocker: Pick<PowerSaveBlocker, "start" | "stop">,
    private readonly file: string,
  ) {
    this.on = false;
    try {
      this.on = (JSON.parse(fs.readFileSync(file, "utf8")) as { keepAwake?: unknown } | null)?.keepAwake === true;
    } catch {
      // No file, or a damaged one: off is the default.
    }
  }

  get enabled(): boolean {
    return this.on;
  }

  setEnabled(on: boolean): void {
    // Off holds at once, also when the disk refuses the file.
    this.on = on;
    this.update();
    fs.writeFileSync(this.file, JSON.stringify({ keepAwake: on }), { mode: 0o600 });
  }

  turn(chat: string, running: boolean): void {
    if (running) this.turns.add(chat);
    else this.turns.delete(chat);
    this.update();
  }

  endAll(): void {
    this.turns.clear();
    this.update();
  }

  private update(): void {
    const needed = this.on && this.turns.size > 0;
    // The screen can still turn off. A closed laptop sleeps in any case.
    if (needed && this.lock === null) this.lock = this.blocker.start("prevent-app-suspension");
    else if (!needed && this.lock !== null) {
      this.blocker.stop(this.lock);
      this.lock = null;
    }
  }
}

/** End all turns when the page of the window reloads, crashes or closes. */
export function endTurnsWithPage(page: Pick<WebContents, "on">, awake: KeepAwake): void {
  const end = () => awake.endAll();
  page.on("render-process-gone", end);
  page.on("destroyed", end);
  // Only a new page that really loaded: the app cancels the navigation of a link that opens outside it.
  page.on("did-navigate", end);
  // A reload that fails shows an error page. Code -3 is a load that something cancelled, so the page stays.
  page.on("did-fail-load", (_event, code, _text, _url, isMainFrame) => {
    if (isMainFrame && code !== -3) end();
  });
}

export interface LoginStart {
  /** False in a development run, which would register the plain Electron program. */
  supported: boolean;
  on: boolean;
  /** The app asked for it, but the person must still allow it in the settings of the system. */
  blocked: boolean;
}

/** Read from the system if the app starts at login. The person can change it there at any time. */
export function loginStart(app: Pick<App, "isPackaged" | "getLoginItemSettings">, platform?: Platform): LoginStart {
  if (!app.isPackaged) return { supported: false, on: false, blocked: false };
  const item = app.getLoginItemSettings();
  if (isWindows(platform)) {
    // The Task Manager turns the entry off and leaves it in place.
    const on = item.executableWillLaunchAtLogin;
    return { supported: true, on, blocked: item.openAtLogin && !on };
  }
  return { supported: true, on: item.status === "enabled", blocked: item.status === "requires-approval" };
}

/** Register the calls of the settings section and of the turns. Only the app page may use them. */
export function handlePowerIpc(
  ipc: Pick<IpcMain, "handle">,
  trusted: (event: IpcMainInvokeEvent) => boolean,
  awake: KeepAwake,
  app: Pick<App, "isPackaged" | "getLoginItemSettings" | "setLoginItemSettings">,
  platform?: Platform,
): void {
  const state = () => ({ keepAwake: awake.enabled, login: loginStart(app, platform) });
  ipc.handle("remote:power", (event) => (trusted(event) ? state() : null));
  ipc.handle("remote:keep-awake", (event, on: unknown) => {
    if (!trusted(event) || typeof on !== "boolean") return null;
    awake.setEnabled(on);
    return state();
  });
  ipc.handle("remote:start-at-login", (event, on: unknown) => {
    if (!trusted(event) || typeof on !== "boolean") return null;
    if (app.isPackaged) app.setLoginItemSettings({ openAtLogin: on });
    return state();
  });
  ipc.handle("remote:turn", (event, chat: unknown, running: unknown) => {
    if (trusted(event) && typeof chat === "string" && typeof running === "boolean") awake.turn(chat, running);
  });
}
