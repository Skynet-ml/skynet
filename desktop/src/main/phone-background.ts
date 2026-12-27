import type { BrowserWindow, Menu, MenuItemConstructorOptions, NativeImage, nativeImage, Tray } from "electron";
import messages from "./generated/messages.json";
import { isWindows, type Platform } from "./platform";

/*
 * With phone control on, a closed window hides, and the app stays in the menu bar or the tray (SKY-1710). The phone
 * then still reaches the computer after the person closed the window and left. With phone control off, a closed
 * window quits the app.
 */

const POLL_MS = 15_000;

type Texts = Record<"open" | "quit" | "status", string>;

/** The texts of the tray in the language of the web app, as the catalogs have them. English for an unknown language. */
export function trayTexts(language: string, appName: string): Texts {
  const catalogs = messages as Record<string, Record<string, string>>;
  const tag = language.toLowerCase();
  const find = (wanted: string) => Object.keys(catalogs).find((name) => name.toLowerCase() === wanted);
  // The system names Chinese by country, and the web app has one catalog for it.
  const texts = catalogs[find(tag) ?? find(tag.split("-")[0]) ?? (tag.startsWith("zh") ? "zh-Hans" : "en")];
  const text = (key: keyof Texts) => texts[`desktop.tray.${key}`].replaceAll("{term.appName}", appName);
  return { open: text("open"), quit: text("quit"), status: text("status") };
}

/** Cut the app icon out of its Dock picture, sharp also on a screen with two pixels for each point. */
export function trayIcon(images: Pick<typeof nativeImage, "createEmpty" | "createFromPath">, dockIcon: string, platform?: Platform): NativeImage {
  // The Dock picture is 1024 px wide with an empty margin of 100 px.
  const source = images.createFromPath(dockIcon).crop({ x: 100, y: 100, width: 824, height: 824 });
  const size = isWindows(platform) ? 16 : 18;
  const icon = images.createEmpty();
  for (const scaleFactor of [1, 2]) {
    const side = size * scaleFactor;
    icon.addRepresentation({ scaleFactor, width: side, height: side, buffer: source.resize({ width: side, height: side, quality: "best" }).toPNG() });
  }
  return icon;
}

/** Put the app in the menu bar or the tray. A click opens the window on Windows, and the menu on a Mac. */
export function createTray(
  electron: { Tray: new (image: NativeImage) => Tray; Menu: Pick<typeof Menu, "buildFromTemplate"> },
  icon: NativeImage,
  texts: Texts,
  actions: { open: () => void; quit: () => void },
  platform?: Platform,
): Pick<Tray, "destroy"> {
  const tray = new electron.Tray(icon);
  const items: MenuItemConstructorOptions[] = [
    { label: texts.status, enabled: false },
    { type: "separator" },
    { label: texts.open, click: actions.open },
    { label: texts.quit, click: actions.quit },
  ];
  tray.setToolTip(texts.status);
  tray.setContextMenu(electron.Menu.buildFromTemplate(items));
  // A Mac opens the menu with the same click, so there the window must not open too.
  if (isWindows(platform)) tray.on("click", actions.open);
  return tray;
}

export type AppWindow = Pick<BrowserWindow, "close" | "focus" | "hide" | "isFullScreen" | "isMinimized" | "once" | "restore" | "setFullScreen" | "show">;

export interface BackgroundDeps {
  window: () => AppWindow | null;
  /** Read the state of phone control. Null while the backend does not run. It throws when the backend does not answer. */
  read: () => Promise<{ enabled?: unknown; connection?: unknown } | null>;
  showTray: (actions: { open: () => void; quit: () => void }) => Promise<Pick<Tray, "destroy">>;
  /** Runs when the window hides, for what must go with it. */
  onHide: () => void;
  quit: () => void;
  log: (line: string) => void;
}

/** Keep the app running with no window while phone control is on. */
export class PhoneBackground {
  // Phone control goes on only with a dialog of this process, so "off" is sure. "On" can be old: the page turns it off.
  private on = false;
  private state: "open" | "hiding" | "hidden" | "ended" = "open";
  private tray: Pick<Tray, "destroy"> | null = null;
  private next: NodeJS.Timeout | undefined;
  private run = 0;

  constructor(private readonly deps: BackgroundDeps) {}

  /** Read the state again: after a start of the backend, after a dialog and after a wake. */
  async refresh(): Promise<void> {
    if (this.state === "ended") return;
    clearTimeout(this.next);
    const run = ++this.run;
    const state = await this.deps.read().catch(() => undefined);
    // A later question, or a quit, makes this answer old.
    if (run !== this.run) return;
    // No answer changes nothing: the phone control of a busy backend is still on.
    // Without the approval no phone reaches this computer, so the tray must not say that phone control is on.
    const isUnapproved = state?.enabled === true && state.connection === "unapproved";
    if (state !== undefined) this.on = state?.enabled === true && !isUnapproved;
    if (this.state === "open") return;
    if (isUnapproved) return this.open();
    if (state && !this.on) {
      // Nothing holds the app now, and an app with no window quits.
      this.deps.log("phone control is off and no window is open: quitting");
      return this.deps.quit();
    }
    this.next = setTimeout(() => void this.refresh(), POLL_MS);
  }

  /** The window wants to close. */
  onClose(event: { preventDefault(): void }): void {
    if (this.state === "ended" || !this.on) return;
    event.preventDefault();
    if (this.state === "open") void this.hide();
  }

  private async hide(): Promise<void> {
    this.state = "hiding";
    try {
      const tray = await this.deps.showTray({ open: () => this.open(), quit: this.deps.quit });
      // The app quits, or a link opened the window again, while the tray was on its way.
      if (this.state !== "hiding") return tray.destroy();
      this.tray = tray;
    } catch (err) {
      this.deps.log(`no tray, so the closed window quits the app: ${err instanceof Error ? err.message : String(err)}`);
      // Without a tray nobody could see that the app runs.
      this.state = "ended";
      return this.deps.window()?.close();
    }
    this.state = "hidden";
    const win = this.deps.window();
    // A hidden full screen window leaves a black screen on a Mac.
    if (win?.isFullScreen()) {
      win.once("leave-full-screen", () => {
        if (this.state === "hidden") win.hide();
      });
      win.setFullScreen(false);
    } else win?.hide();
    this.deps.onHide();
    await this.refresh();
  }

  /** Show the window again. It changes nothing while the window is open. */
  open(): void {
    if (this.state !== "hidden" && this.state !== "hiding") return;
    this.state = "open";
    this.dropTray();
    const win = this.deps.window();
    if (win?.isMinimized()) win.restore();
    win?.show();
    win?.focus();
  }

  /** The backend or the web server failed, so the person must see it, and phone control is not on any more. */
  stackFailed(): void {
    this.on = false;
    // An answer from before the failure must not turn it on again.
    this.run += 1;
    this.open();
  }

  /** The app quits, or the system ends the session: from now on each window closes. */
  end(): void {
    this.state = "ended";
    this.dropTray();
  }

  private dropTray(): void {
    this.run += 1;
    clearTimeout(this.next);
    this.tray?.destroy();
    this.tray = null;
  }
}
