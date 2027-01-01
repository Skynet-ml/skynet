import fs from "node:fs";
import path from "node:path";
import type { BrowserWindow, IpcMain, IpcMainInvokeEvent, MenuItemConstructorOptions } from "electron";
import { type QuitMode, quitShortcut } from "./quit-shortcut";

/** The user's choices for the installed app. The web app shows them in Settings > Chat. */
export interface DesktopSettings {
  quitShortcut: QuitMode;
  askBeforeDelete: boolean;
  askBeforeArchive: boolean;
  askBeforeUnpin: boolean;
  askBeforeTerminalClose: boolean;
  stayInMenuBar: boolean;
  badge: boolean;
}

const DEFAULTS: DesktopSettings = { quitShortcut: "hold", askBeforeDelete: true, askBeforeArchive: false, askBeforeUnpin: false, askBeforeTerminalClose: true, stayInMenuBar: false, badge: true };
const SWITCHES = ["askBeforeDelete", "askBeforeArchive", "askBeforeUnpin", "askBeforeTerminalClose", "stayInMenuBar", "badge"] as const;
const SETTINGS_FILE = "desktop-behaviour.json";

/** Keep only the valid fields of a saved file or of a change from the page. */
function parseSettings(raw: unknown): Partial<DesktopSettings> {
  if (typeof raw !== "object" || raw === null) return {};
  const from = raw as Record<string, unknown>;
  const out: Partial<DesktopSettings> = {};
  const mode = from.quitShortcut;
  if (mode === "hold" || mode === "double-click" || mode === "direct") out.quitShortcut = mode;
  for (const key of SWITCHES) if (typeof from[key] === "boolean") out[key] = from[key];
  return out;
}

type AppWindow = Pick<
  BrowserWindow,
  "hide" | "show" | "focus" | "restore" | "isMinimized" | "isFullScreen" | "setFullScreen" | "setOpacity" | "isDestroyed" | "once" | "on"
> & { webContents: Pick<BrowserWindow["webContents"], "on" | "send"> };

export interface DesktopBehaviourOptions {
  ipcMain: Pick<IpcMain, "handle">;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  stateDir: string;
  appWindow: () => AppWindow | null;
  /** Whether the window shows the web app. The setup pages show no hint, and their window closes. */
  showsWebApp: () => boolean;
  quit: () => void;
  /** Put the icon in the menu bar. Returns the function that removes it. */
  addTray: (menu: MenuItemConstructorOptions[], open: () => void) => () => void;
  clearBadge: () => void;
  /** Whether a quit keeps the chats at work without a window. */
  staysInBackground: () => boolean;
  /** Take the rest of the app off the screen with the main window, or bring it back. */
  showApp: (visible: boolean) => void;
  log: (line: string) => void;
  platform: NodeJS.Platform;
}

export interface DesktopBehaviour {
  current(): DesktopSettings;
  /** Connect the quit keys of a window that shows the web app. */
  watchKeys(window: AppWindow): void;
  /**
   * Connect the quit keys of a page that shows inside the main window, such as a browser tab.
   * One press can start in the page and end in the window, so both share one state.
   * `ignore` is true while an agent sends the keys: an agent must never quit the app.
   */
  watchPageKeys(contents: Pick<BrowserWindow["webContents"], "on">, ignore: () => boolean): void;
  /** Connect the close button of the main window. */
  watchClose(window: AppWindow): void;
  /** Show the main window again when it only stays in the menu bar. */
  reopen(): void;
  /** The app starts without a window. Call it before the window exists. */
  startInBackground(): void;
  /** Whether the app works without a window and without an icon. */
  inBackground(): boolean;
  /** Answer a quit: true when the app only leaves the screen, false when it must stop. */
  quitToBackground(): boolean;
  /** A quit or an update closes the window for real, and the menu bar icon goes away. */
  end(): void;
}

/** Keep the settings, and apply them to the window, the menu bar and the Dock badge. */
export function setupDesktopBehaviour(options: DesktopBehaviourOptions): DesktopBehaviour {
  const { ipcMain, fromAppPage, appWindow, showsWebApp, log, platform } = options;
  const file = path.join(options.stateDir, SETTINGS_FILE);
  let saved: unknown = null;
  try {
    saved = JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    // No file yet, or a damaged one: the defaults apply.
  }
  let settings: DesktopSettings = { ...DEFAULTS, ...parseSettings(saved) };
  let removeTray: (() => void) | null = null;
  let ending = false;
  let hidden = false;
  let background = false;
  const keysOf = new WeakMap<AppWindow, ReturnType<typeof quitShortcut>>();

  /** The window is back on the screen, so the rest of the app comes back too. */
  const comeBack = (window: AppWindow): void => {
    hidden = false;
    if (!background) return;
    background = false;
    options.showApp(true);
    applyTray();
    // The quit keys left the window transparent.
    window.setOpacity(1);
  };
  const open = (): void => {
    const window = appWindow();
    if (!window) return;
    comeBack(window);
    if (window.isMinimized()) window.restore();
    window.show();
    window.focus();
  };
  const reopen = (): void => {
    if (hidden) open();
  };
  const hide = (window: AppWindow): void => {
    hidden = true;
    window.hide();
  };
  /** Hide the window, also from full screen: macOS leaves a black screen when a full-screen window hides. */
  const leave = (window: AppWindow): void => {
    if (!window.isFullScreen()) return hide(window);
    window.once("leave-full-screen", () => hide(window));
    window.setFullScreen(false);
  };
  const quitToBackground = (): boolean => {
    const window = appWindow();
    if (ending || !window || !options.staysInBackground()) return false;
    if (background) return true;
    background = true;
    removeTray?.();
    removeTray = null;
    options.showApp(false);
    leave(window);
    log("the app works in the background");
    return true;
  };
  const applyTray = (): void => {
    // The icon comes back with the window.
    if (background) return;
    if (settings.stayInMenuBar === (removeTray !== null)) return;
    if (removeTray) {
      removeTray();
      removeTray = null;
      // Without the icon a hidden window has no visible way back.
      reopen();
      return;
    }
    try {
      removeTray = options.addTray([{ label: "Open Skynet", click: open }, { type: "separator" }, { label: "Quit Skynet", click: options.quit }], open);
    } catch (err) {
      log(`menu bar icon failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  };
  ipcMain.handle("behaviour:get", (event) => (fromAppPage(event) ? settings : null));
  ipcMain.handle("behaviour:save", (event, change: unknown) => {
    if (!fromAppPage(event)) return null;
    const next = { ...settings, ...parseSettings(change) };
    fs.writeFileSync(file, JSON.stringify(next), { mode: 0o600 });
    settings = next;
    applyTray();
    if (!settings.badge) options.clearBadge();
    return settings;
  });

  return {
    current: () => settings,
    watchKeys(window) {
      const handler = quitShortcut({
        platform,
        mode: () => (showsWebApp() ? settings.quitShortcut : "direct"),
        notify: (hint) => {
          if (!window.isDestroyed()) window.webContents.send("behaviour:quit-hint", hint);
        },
        conceal: () => {
          if (window.isDestroyed()) return;
          if (window.isFullScreen()) window.setFullScreen(false);
          // A hidden window would lose the keyboard, and the next app would get the held keys.
          window.setOpacity(0);
        },
        quit: options.quit,
      });
      keysOf.set(window, handler);
      window.webContents.on("before-input-event", handler);
    },
    watchPageKeys(contents, ignore) {
      contents.on("before-input-event", (event, input) => {
        const window = appWindow();
        if (window && !ignore()) keysOf.get(window)?.(event, input);
      });
    },
    watchClose(window) {
      applyTray();
      // A clicked notification or a screen capture also shows the window.
      window.on("show", () => comeBack(window));
      window.on("close", (event) => {
        // Without the icon there is no way back, so the window then closes as usual.
        if (ending) return;
        if (removeTray && showsWebApp()) {
          event.preventDefault();
          leave(window);
        } else if (quitToBackground()) event.preventDefault();
      });
    },
    reopen,
    startInBackground: () => {
      background = true;
      hidden = true;
      options.showApp(false);
    },
    inBackground: () => background,
    quitToBackground,
    end: () => {
      ending = true;
      removeTray?.();
      removeTray = null;
    },
  };
}
