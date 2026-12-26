import type { App, BrowserWindow } from "electron";
import { APP_SCHEMES, appScheme, appUrlFromArgv, parseConnectorsCallback, parseLinkCallback, type ConnectorsCallback, type LinkCallback } from "./app-url";
import { isWindows, type Platform } from "./platform";
import { isOpenAppUrl } from "./theme";

/** A valid link of this app's scheme. */
export type AppLink = ConnectorsCallback | LinkCallback | { kind: "open" };

const ERROR_KEY = /^[a-z0-9_.-]{1,64}$/i;

/**
 * Read a link that came from outside the app, or null for any link the app does
 * not know. The caller logs the error of a sign-in, so an error that is not a
 * plain key becomes "unknown": the log never gets text from the link.
 */
export function parseAppLink(raw: string): AppLink | null {
  const link = parseConnectorsCallback(raw) ?? parseLinkCallback(raw);
  if (link?.kind === "error" && !ERROR_KEY.test(link.error)) return { ...link, error: "unknown" };
  return link ?? (isOpenAppUrl(raw) ? { kind: "open" } : null);
}

/**
 * The Windows app user model id. It must equal the appId of the build, which the
 * installer writes in the shortcut, or Windows shows a second taskbar button.
 */
export function appUserModelId(): string {
  return appScheme() === APP_SCHEMES.staging ? "com.skynetml.desktop.staging" : "com.skynetml.desktop";
}

/**
 * The arguments for a relaunch on Windows. A cold start reads the link of its
 * command line, so the used link of this launch must not come back. The latest
 * valid link of the later launches goes to the new app instead, last.
 */
export function relaunchArgs(argv: readonly string[], launches: readonly (readonly string[])[]): string[] {
  const args = argv.slice(1).filter((arg) => !arg.startsWith(`${appScheme()}://`));
  const link = launches.map((launch) => appUrlFromArgv(launch)).findLast((url) => url && parseAppLink(url));
  return link ? [...args, link] : args;
}

type LinkWindow = Pick<BrowserWindow, "isMinimized" | "restore" | "focus">;

/**
 * Take the links of this app's scheme from every place the system puts them:
 * `open-url` on macOS, the command line of a second launch, and on Windows also
 * the command line of the first launch. Call it before the app is ready: macOS
 * sends the URL of a cold launch early.
 *
 * Args:
 *   app: the Electron app.
 *   appWindow: the app window, or null when there is none.
 *   onLink: gets each valid link, after the window comes to the front. On a cold start there is no window yet.
 *   onSecondLaunch: runs first on a second launch, with its command line. True means that the app quits, so the launch ends there.
 */
export function receiveAppLinks(opts: {
  app: Pick<App, "on" | "focus">;
  appWindow: () => LinkWindow | null;
  onLink: (link: AppLink) => void;
  onSecondLaunch: (argv: readonly string[]) => boolean;
  log: (line: string) => void;
  platform?: Platform;
  argv?: readonly string[];
}): void {
  const { app, appWindow, onLink, onSecondLaunch, log, platform, argv = process.argv } = opts;
  const bringToFront = (steal: boolean): void => {
    const win = appWindow();
    if (win?.isMinimized()) win.restore();
    // After a sign-in the browser is in front; macOS keeps a plain focus() behind it.
    if (steal) app.focus({ steal: true });
    win?.focus();
  };
  const receive = (raw: string): void => {
    const link = parseAppLink(raw);
    if (!link) return log(`ignored an unknown ${appScheme()}:// URL`);
    bringToFront(link.kind === "code" || link.kind === "denied" || link.kind === "error");
    onLink(link);
  };
  app.on("open-url", (event, url) => {
    event.preventDefault();
    receive(url);
  });
  app.on("second-instance", (_event, secondArgv) => {
    if (onSecondLaunch(secondArgv)) return;
    bringToFront(false);
    const url = appUrlFromArgv(secondArgv);
    if (url) receive(url);
  });
  const firstUrl = isWindows(platform) ? appUrlFromArgv(argv) : null;
  if (firstUrl) receive(firstUrl);
}
