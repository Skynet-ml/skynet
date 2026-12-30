import fs from "node:fs";
import path from "node:path";
import type { BrowserWindow, IpcMain, IpcMainInvokeEvent, MenuItemConstructorOptions } from "electron";
import { type QuitMode, quitShortcut } from "./quit-shortcut";

/** The user's choices for the installed app. The web app shows them in Settings > Chat. */
export interface DesktopSettings {
  quitShortcut: QuitMode;
  askBeforeDelete: boolean;
  askBeforeTerminalClose: boolean;
  stayInMenuBar: boolean;
  badge: boolean;
}

const DEFAULTS: DesktopSettings = { quitShortcut: "hold", askBeforeDelete: true, askBeforeTerminalClose: true, stayInMenuBar: false, badge: true };
const SWITCHES = ["askBeforeDelete", "askBeforeTerminalClose", "stayInMenuBar", "badge"] as const;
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
  log: (line: string) => void;
  platform: NodeJS.Platform;
}

export interface DesktopBehaviour {
  current(): DesktopSettings;
  /** Connect the quit keys of a window that shows the web app. */
  watchKeys(window: AppWindow): void;
  /** Connect the close button of the main window. */
  watchClose(window: AppWindow): void;
  /** Show the main window again when it only stays in the menu bar. */
  reopen(): void;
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

  const open = (): void => {
    const window = appWindow();
    if (!window) return;
    hidden = false;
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
  const applyTray = (): void => {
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
      window.webContents.on("before-input-event", handler);
    },
    watchClose(window) {
      applyTray();
      window.on("close", (event) => {
        // Without the icon there is no way back, so the window then closes as usual.
        if (ending || !removeTray || !showsWebApp()) return;
        event.preventDefault();
        if (!window.isFullScreen()) return hide(window);
        // macOS leaves a black screen when a full-screen window hides.
        window.once("leave-full-screen", () => hide(window));
        window.setFullScreen(false);
      });
    },
    reopen,
    end: () => {
      ending = true;
      removeTray?.();
      removeTray = null;
    },
  };
}
