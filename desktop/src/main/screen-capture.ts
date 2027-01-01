import fs from "node:fs";
import path from "node:path";
import type { ScreenWindow, WindowList } from "./capture-windows";
import type { WindowText } from "./window-text";

/** The desktop can take the picture only after the user does a step in Settings. */
export class CaptureSetupNeeded extends Error {}

export type CapturePermission = "ready" | "no-permission" | "needs-restart";
export type CaptureSound = "off" | "whoosh" | "click";

export interface CaptureSettings {
  enabled: boolean;
  /** Key codes joined with "+", such as "Alt+Shift+KeyS". */
  shortcut: string;
  sound: CaptureSound;
  /** A short flash over the window that the shortcut took. */
  flash: boolean;
  /** The picture flies from the window to the message box. */
  fly: boolean;
  /** Also read what the window says, which needs the Accessibility permission. */
  text: boolean;
}

/** Which window a picture shows, for the message and for the agent. */
export interface CaptureSource {
  app: string;
  title: string;
  /** An ISO time. */
  capturedAt: string;
  text?: Omit<WindowText, "tree">;
  /** The elements of the window, with their places in the picture. */
  tree?: WindowText["tree"];
}

export interface CaptureWindow {
  id: string;
  app: string;
  title: string;
  preview: string | null;
}

/** A picture that a chat message can hold. */
export interface FittedPicture {
  bytes: Buffer;
  type: "png" | "jpg";
  width: number;
  height: number;
}

/** What a capture gives to the web app. */
export type CaptureShot =
  | { status: "taken"; name: string; type: "image/png" | "image/jpeg"; bytes: Uint8Array; source?: CaptureSource; /** The picture waits over its window until the web app says where it goes. */ flies?: boolean }
  | { status: "cancelled" }
  | { status: "failed" }
  /** Another app or macOS holds the keys, or the helper for them stopped. */
  | { status: "shortcut-failed" }
  /** The desktop needs a helper, which the user installs in Settings. */
  | { status: "needs-setup" }
  | { status: Exclude<CapturePermission, "ready"> };

export interface CaptureDeps {
  /** Where the settings file lives. */
  stateDir: string;
  /** What macOS told this process about screen recording. */
  granted: () => boolean;
  allowedAfterRestart: () => Promise<boolean>;
  listWindows: () => Promise<WindowList>;
  /** Electron's window sources: an id "window:<number>:0" and a small picture. */
  previews: () => Promise<Array<{ id: string; name: string; preview: string | null }>>;
  /** The source id of the app's own window; it is not a choice. */
  ownWindow: () => string | null;
  captureWindow: (id: number) => Promise<Buffer>;
  /** The shortcut where no app can know the window in front (Wayland): the desktop takes the picture. Null when the user cancels. */
  captureFront?: (how: { flash: boolean; fly: boolean }) => Promise<{ png: Buffer; window?: ScreenWindow } | null>;
  /** The shortcut before the user chooses one. Without it, both Shift keys. */
  defaultShortcut?: string;
  /** Let the user draw a rectangle; null when the user cancels. */
  captureArea: () => Promise<Buffer | null>;
  /** What the window says. Null without text or without the permission for it. */
  readText: (window: ScreenWindow, picture: FittedPicture) => Promise<WindowText | null>;
  /** Show the flash and hold the picture over its window. True when it can fly to the message box. */
  show: (window: ScreenWindow, picture: FittedPicture, how: { flash: boolean; fly: boolean }) => Promise<boolean>;
  /** Check a picture and make it small enough to send; null when it is not a picture. */
  fit: (png: Buffer) => FittedPicture | null;
  register: (accelerator: string, run: () => void) => boolean;
  unregister: (accelerator: string) => void;
  watchBothShifts: (run: () => void, onLost: () => void) => Promise<() => void>;
  /** Where no app can take keys (Wayland): ask the desktop for them. Its answer comes later, and the settings show it. */
  holdForDesktop?: (shortcut: string, run: () => void) => () => void;
  /** Give a shortcut capture to the web app. `show` also brings the app to the front. */
  deliver: (shot: CaptureShot) => void;
  log: (line: string) => void;
  now?: () => number;
}

export const BOTH_SHIFTS = "ShiftLeft+ShiftRight";
const DEFAULTS: CaptureSettings = { enabled: false, shortcut: BOTH_SHIFTS, sound: "whoosh", flash: true, fly: true, text: true };
const SETTINGS_FILE = "screen-capture.json";
/** A held key repeats; one press takes one picture. */
const COOLDOWN_MS = 1_000;

const NAMED_KEYS: Record<string, string> = {
  Minus: "-", Equal: "=", BracketLeft: "[", BracketRight: "]", Backslash: "\\", Semicolon: ";", Quote: "'",
  Comma: ",", Period: ".", Slash: "/", Backquote: "`", Space: "Space", Enter: "Return", Backspace: "Backspace",
  Delete: "Delete", Home: "Home", End: "End", PageUp: "PageUp", PageDown: "PageDown",
  ArrowUp: "Up", ArrowDown: "Down", ArrowLeft: "Left", ArrowRight: "Right",
};
const MODIFIERS = ["Control", "Alt", "Shift", "Meta"];

/** The Electron name of a shortcut, or null when it is not one that this app can use. */
export function acceleratorOf(shortcut: string): string | null {
  const keys = shortcut.split("+");
  const code = keys.pop() ?? "";
  if (new Set(keys).size !== keys.length || keys.some((key) => !MODIFIERS.includes(key))) return null;
  if (!keys.some((key) => key !== "Shift")) return null;
  const key = /^(?:Key([A-Z])|Digit([0-9])|(F(?:[1-9]|1[0-9]|2[0-4])))$/.exec(code);
  const name = key ? (key[1] ?? key[2] ?? key[3]) : Object.hasOwn(NAMED_KEYS, code) ? NAMED_KEYS[code] : null;
  return name ? [...keys, name].join("+") : null;
}

/** Keep only the valid fields of a change or of the file. */
export function parseSettings(raw: unknown): Partial<CaptureSettings> {
  const value = (typeof raw === "object" && raw !== null ? raw : {}) as Record<string, unknown>;
  const result: Partial<CaptureSettings> = {};
  if (typeof value.enabled === "boolean") result.enabled = value.enabled;
  if (typeof value.shortcut === "string" && (value.shortcut === BOTH_SHIFTS || acceleratorOf(value.shortcut))) result.shortcut = value.shortcut;
  if (value.sound === "off" || value.sound === "whoosh" || value.sound === "click") result.sound = value.sound;
  for (const key of ["flash", "fly", "text"] as const) if (typeof value[key] === "boolean") result[key] = value[key];
  return result;
}

/** The number in a window source id, or null for any other value. */
export function windowNumber(id: unknown): number | null {
  const match = typeof id === "string" ? /^window:([1-9]\d{0,9}):\d+$/.exec(id) : null;
  return match ? Number(match[1]) : null;
}

/** Captures the screen for the web app, and owns the global shortcut and its settings. */
export class ScreenCapture {
  private settings: CaptureSettings;
  private listening = false;
  private release: (() => void) | null = null;
  /** One shortcut change at a time: the helper for the Shift keys starts slowly. */
  private changes: Promise<unknown> = Promise.resolve();
  private busy = false;
  private lastPress = -Infinity;

  constructor(private readonly deps: CaptureDeps) {
    let saved: unknown = null;
    try {
      saved = JSON.parse(fs.readFileSync(path.join(deps.stateDir, SETTINGS_FILE), "utf8"));
    } catch {
      // No file before the first change.
    }
    this.settings = { ...DEFAULTS, ...(deps.defaultShortcut && { shortcut: deps.defaultShortcut }), ...parseSettings(saved) };
  }

  current(): CaptureSettings {
    return { ...this.settings };
  }

  async permission(): Promise<CapturePermission> {
    if (this.deps.granted()) return "ready";
    return (await this.deps.allowedAfterRestart().catch(() => false)) ? "needs-restart" : "no-permission";
  }

  /** The windows that the user can choose, front to back. */
  async windows(): Promise<CaptureWindow[]> {
    const own = windowNumber(this.deps.ownWindow());
    const [sources, list] = await Promise.all([this.deps.previews(), this.lookup()]);
    if (!list) return sources.filter(({ id, name }) => windowNumber(id) !== own && name.trim()).map(({ id, name, preview }) => ({ id, app: name, title: "", preview }));
    const byNumber = new Map(sources.map((source) => [windowNumber(source.id), source]));
    return list.windows.flatMap(({ id, app, title }) => {
      const source = byNumber.get(id);
      return !source || id === own ? [] : [{ id: source.id, app: app || source.name, title, preview: source.preview }];
    });
  }

  /** Take one picture that the user chose in the web app. */
  async take(raw: unknown): Promise<CaptureShot> {
    const target = (typeof raw === "object" && raw !== null ? raw : {}) as { kind?: unknown; id?: unknown };
    if (target.kind === "area") return this.guarded("area", () => this.deps.captureArea());
    const id = target.kind === "window" ? windowNumber(target.id) : null;
    if (id === null) return { status: "failed" };
    return this.guarded("window", () => this.deps.captureWindow(id), async () => (await this.lookup())?.windows.find((window) => window.id === id));
  }

  /**
   * Change the settings. A shortcut that does not work is not saved.
   *
   * Returns:
   *   The settings in use now, and whether the change worked.
   */
  save(raw: unknown): Promise<{ ok: boolean; settings: CaptureSettings }> {
    return this.queue(async () => {
      const before = this.settings;
      this.settings = { ...before, ...parseSettings(raw) };
      const keysChanged = this.settings.enabled !== before.enabled || this.settings.shortcut !== before.shortcut;
      // Also while the web app pauses the shortcut: this is the test of the new keys.
      if (keysChanged && !(await this.bind())) {
        this.settings = before;
        await this.bind();
        if (!this.listening) this.unbind();
        return { ok: false, settings: this.current() };
      }
      if (!this.listening) this.unbind();
      fs.writeFileSync(path.join(this.deps.stateDir, SETTINGS_FILE), JSON.stringify(this.settings), { mode: 0o600 });
      return { ok: true, settings: this.current() };
    });
  }

  /** The shortcut works only while the web app can receive the picture. */
  listen(on: boolean): Promise<void> {
    this.listening = on;
    return this.queue(async () => {
      if (!this.listening) return this.unbind();
      if (!this.release && !(await this.bind())) this.deps.deliver({ status: "shortcut-failed" });
      // The web app can leave while the helper starts.
      if (!this.listening) this.unbind();
    });
  }

  private queue<T>(run: () => Promise<T>): Promise<T> {
    const next = this.changes.then(run, run);
    this.changes = next.catch(() => {});
    return next;
  }

  private unbind(): void {
    this.release?.();
    this.release = null;
  }

  /** Hold the keys of the settings now. True when they work, or when the shortcut is off. */
  private async bind(): Promise<boolean> {
    this.unbind();
    const { enabled, shortcut } = this.settings;
    if (!enabled) return true;
    const press = () => void this.pressed();
    if (this.deps.holdForDesktop) {
      // The portal takes no pair of Shift keys.
      if (shortcut === BOTH_SHIFTS) return false;
      // The desktop can ask the user for each new session, so a change without a page to serve is no test.
      if (this.listening) this.release = this.deps.holdForDesktop(shortcut, press);
      return true;
    }
    if (shortcut === BOTH_SHIFTS) {
      this.release = await this.deps
        .watchBothShifts(press, () => {
          this.release = null;
          this.deps.log("the capture shortcut stopped");
          this.deps.deliver({ status: "shortcut-failed" });
        })
        .catch(() => null);
      return this.release !== null;
    }
    const accelerator = acceleratorOf(shortcut);
    if (!accelerator || !this.deps.register(accelerator, press)) return false;
    this.release = () => this.deps.unregister(accelerator);
    return true;
  }

  /** The shortcut: a picture of the window in front, from any app. */
  private async pressed(): Promise<void> {
    const now = (this.deps.now ?? Date.now)();
    if (!this.listening || this.busy || now - this.lastPress < COOLDOWN_MS) return;
    this.lastPress = now;
    let front: ScreenWindow | undefined;
    const { captureFront } = this.deps;
    const taken = async () => {
      if (captureFront) {
        const { flash, fly } = this.settings;
        const shot = await captureFront({ flash, fly });
        front = shot?.window;
        return shot && shot.png;
      }
      const list = await this.deps.listWindows();
      front = list.windows.find(({ pid }) => pid === list.front);
      if (!front) throw new Error("no window in front");
      return this.deps.captureWindow(front.id);
    };
    this.deps.deliver(await this.guarded("front window", taken, async () => front, true));
  }

  private async lookup(): Promise<WindowList | null> {
    try {
      return await this.deps.listWindows();
    } catch {
      this.deps.log("the window names are not available");
      return null;
    }
  }

  /** Check the permission first: a capture without it makes macOS show its own question. */
  private async guarded(
    what: string,
    capture: () => Promise<Buffer | null>,
    about?: () => Promise<ScreenWindow | undefined>,
    moves = false,
  ): Promise<CaptureShot> {
    if (this.busy) return { status: "cancelled" };
    this.busy = true;
    try {
      const permission = await this.permission();
      if (permission !== "ready") return { status: permission };
      const raw = await capture();
      if (!raw) return { status: "cancelled" };
      const picture = this.deps.fit(raw);
      if (!picture) throw new Error("not a picture");
      const capturedAt = new Date((this.deps.now ?? Date.now)()).toISOString();
      const window = await about?.();
      const { flash, fly, text } = this.settings;
      // Both are extras: the picture goes to the chat also when one of them fails.
      const [read, flies] = await Promise.all([
        window && text ? this.deps.readText(window, picture).catch(() => null) : null,
        window && moves && (flash || fly) ? this.deps.show(window, picture, { flash, fly }).catch(() => false) : false,
      ]);
      const { tree, ...said } = read ?? {};
      return {
        status: "taken",
        name: `screenshot-${capturedAt.replace(/[:.]/g, "-")}.${picture.type}`,
        type: picture.type === "png" ? "image/png" : "image/jpeg",
        bytes: new Uint8Array(picture.bytes),
        ...(window && { source: { app: window.app, title: window.title, capturedAt, ...(read && { text: said as CaptureSource["text"] }), ...(tree && { tree }) } }),
        ...(flies && { flies }),
      };
    } catch (err) {
      if (err instanceof CaptureSetupNeeded) return { status: "needs-setup" };
      // Only the kind of capture: a message can hold a window title.
      this.deps.log(`capture failed (${what}, ${(err as Error).name})`);
      return { status: "failed" };
    } finally {
      this.busy = false;
    }
  }
}
