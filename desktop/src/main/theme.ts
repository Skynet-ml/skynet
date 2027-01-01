import type { BrowserWindowConstructorOptions } from "electron";
import { appScheme } from "./app-url";
import { isLinux, isWindows, type Platform } from "./platform";

export type Theme = "light" | "dark";

/** The theme in an IPC message from the web app, or null for any other value. */
export function parseTheme(value: unknown): Theme | null {
  return value === "light" || value === "dark" ? value : null;
}

/** A theme the web app reported wins over the system appearance. */
export function pickTheme(reported: Theme | null, systemDark: boolean): Theme {
  return reported ?? (systemDark ? "dark" : "light");
}

/** The height of the Windows window buttons. */
export const WINDOWS_TITLEBAR_HEIGHT = 40;

/** The Windows window buttons, in the text color of the theme on the page's own background. */
export function titleBarOverlay(theme: Theme): { color: string; symbolColor: string; height: number } {
  // #00000000 does not work correctly on every system, so the color keeps a trace of alpha, as in T3 Code.
  return { color: "#01000000", symbolColor: theme === "dark" ? "#f5ecea" : "#1d1b1b", height: WINDOWS_TITLEBAR_HEIGHT };
}

/** The window options for a page that draws its own title bar. */
export function titleBarOptions(theme: Theme, platform?: Platform): Pick<BrowserWindowConstructorOptions, "titleBarStyle" | "titleBarOverlay"> {
  if (isWindows(platform) || isLinux(platform)) return { titleBarStyle: "hidden", titleBarOverlay: titleBarOverlay(theme) };
  return { titleBarStyle: "hiddenInset" };
}

/** True for <scheme>://open (skynet://open in the release app), which only asks to show the app window. */
export function isOpenAppUrl(raw: string): boolean {
  try {
    const url = new URL(raw);
    return url.protocol === `${appScheme()}:` && url.host === "open" && (url.pathname === "" || url.pathname === "/");
  } catch {
    return false;
  }
}
