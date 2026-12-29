import fs from "node:fs";
import type { App, IpcMain, IpcMainInvokeEvent, PowerSaveBlocker, WebContents } from "electron";
import { isWindows, type Platform } from "./platform";

/** "Keep this computer awake while an agent works" and "Start at login" (SKY-1710). */

const GRACE_MS = 60_000;

/** The file in the data folder that keeps the wish. It is not a limit of the phone, so it needs no dialog. */
export const REMOTE_POWER_FILE = "remote-power.json";

/**
 * Keep the computer awake while a turn runs. The web app reports the start and the end of each turn, also of a
 * turn that fails or that the user stops. When its page goes away, nobody reports the end, so `endAll` ends them all.
 * `RemoteTurns` reports the turns that no window follows. A turn that waits for the person does not count, for both.
 * The lock ends a minute after neither one says that a turn works, because a queued message can start next.
 */
export class KeepAwake {
  private readonly turns = new Set<string>();
  private remote = false;
  private lock: number | null = null;
  private grace: NodeJS.Timeout | undefined;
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
    // Off holds at once, also when the disk refuses the file. On holds only after the write.
    if (!on) this.apply(false);
    fs.writeFileSync(this.file, JSON.stringify({ keepAwake: on }), { mode: 0o600 });
    this.apply(on);
  }

  turn(chat: string, running: boolean): void {
    if (running) this.turns.add(chat);
    else this.turns.delete(chat);
    this.update();
  }

  /** Whether the backend says that a turn runs. */
  setRemote(running: boolean): void {
    this.remote = running;
    this.update();
  }

  /** End the turns that the page reported. */
  endAll(): void {
    this.turns.clear();
    this.update();
  }

  /** Let the computer sleep now. */
  release(): void {
    this.turns.clear();
    this.remote = false;
    this.unlock();
  }

  private apply(on: boolean): void {
    this.on = on;
    this.update();
  }

  private update(): void {
    const needed = this.on && (this.turns.size > 0 || this.remote);
    // The screen can still turn off. A closed laptop sleeps in any case.
    if (needed) {
      clearTimeout(this.grace);
      this.grace = undefined;
      this.lock ??= this.blocker.start("prevent-app-suspension");
    } else if (!this.on) this.unlock();
    else if (this.lock !== null) this.grace ??= setTimeout(() => this.unlock(), GRACE_MS);
  }

  private unlock(): void {
    clearTimeout(this.grace);
    this.grace = undefined;
    if (this.lock !== null) this.blocker.stop(this.lock);
    this.lock = null;
  }
}

const POLL_MS = 15_000;
const SILENCE_MS = 60_000;

/**
 * Ask the backend for turns that no window follows, such as a turn that a phone started. It asks only while "keep
 * awake" and phone control are on. Phone control goes on only with a dialog of this process, so `poke` after a
 * dialog is enough to start again. `poke` also after a wake, a start of the backend and a change of the setting.
 */
export class RemoteTurns {
  private run = 0;
  private next: NodeJS.Timeout | undefined;
  private silence: NodeJS.Timeout | undefined;

  constructor(
    /** Null while the backend does not run. It throws when the backend does not answer. */
    private readonly read: () => Promise<{ enabled?: unknown; turn_running?: unknown } | null>,
    private readonly awake: KeepAwake,
  ) {}

  poke(): void {
    if (!this.awake.enabled) return this.stop();
    clearTimeout(this.next);
    this.listen();
    void this.ask(++this.run);
  }

  private async ask(run: number): Promise<void> {
    const state = await this.read().catch(() => undefined);
    // A later poke or a stop makes this answer old.
    if (run !== this.run) return;
    if (state !== undefined) {
      // A backend that does not know the field changes nothing.
      if (state?.enabled !== true || typeof state.turn_running !== "boolean") return this.stop();
      this.listen();
      this.awake.setRemote(state.turn_running);
    }
    this.next = setTimeout(() => void this.ask(run), POLL_MS);
  }

  /** Give the backend a new minute. After it, no turn of a silent backend holds the lock. */
  private listen(): void {
    clearTimeout(this.silence);
    this.silence = setTimeout(() => this.awake.release(), SILENCE_MS);
  }

  private stop(): void {
    this.run += 1;
    clearTimeout(this.next);
    clearTimeout(this.silence);
    this.awake.setRemote(false);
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
  remoteTurns: Pick<RemoteTurns, "poke">,
  app: Pick<App, "isPackaged" | "getLoginItemSettings" | "setLoginItemSettings">,
  platform?: Platform,
): void {
  const state = () => ({ keepAwake: awake.enabled, login: loginStart(app, platform) });
  ipc.handle("remote:power", (event) => (trusted(event) ? state() : null));
  ipc.handle("remote:keep-awake", (event, on: unknown) => {
    if (!trusted(event) || typeof on !== "boolean") return null;
    try {
      awake.setEnabled(on);
    } finally {
      remoteTurns.poke();
    }
    return state();
  });
  ipc.handle("remote:start-at-login", (event, on: unknown) => {
    if (!trusted(event) || typeof on !== "boolean") return null;
    if (app.isPackaged) app.setLoginItemSettings({ openAtLogin: on });
    return state();
  });
  ipc.handle("remote:turn", (event, chat: unknown, running: unknown) => {
    if (!trusted(event) || typeof chat !== "string" || typeof running !== "boolean") return;
    // The key of a cloud chat (frontend/src/shared/lib/api-route.ts). Its agent works on the server, not here.
    if (!chat.startsWith("hosted:")) awake.turn(chat, running);
  });
}
