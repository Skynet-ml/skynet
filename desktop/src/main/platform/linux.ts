import os from "node:os";
import path from "node:path";

const APPIMAGE_KEYS = ["APPIMAGE", "APPDIR", "ARGV0", "OWD"] as const;
const APPIMAGE_PATHS = ["PATH", "LD_LIBRARY_PATH", "XDG_DATA_DIRS", "GSETTINGS_SCHEMA_DIR"] as const;

/** The file that starts this app again. An AppImage runs from a mount that goes away, so there it is the AppImage itself. */
export function installedProgram(env: NodeJS.ProcessEnv = process.env, execPath: string = process.execPath): string {
  return env.APPIMAGE && path.posix.isAbsolute(env.APPIMAGE) ? env.APPIMAGE : execPath;
}

/**
 * The environment without the AppImage runtime's own values, for the programs
 * that the app starts. With them, a CLI or Python loads the libraries in the
 * mount instead of those of the computer.
 */
export function withoutAppImage(base: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const env = { ...base };
  const mount = env.APPDIR && path.posix.normalize(env.APPDIR).replace(/\/+$/, "");
  if (env.APPIMAGE === undefined && !mount) return env;
  for (const key of APPIMAGE_KEYS) delete env[key];
  if (!mount) return env;
  for (const key of APPIMAGE_PATHS) {
    const value = env[key];
    if (value === undefined) continue;
    // ld.so also splits its list on semicolons.
    const parts = value.split(key === "LD_LIBRARY_PATH" ? /[:;]/ : ":");
    const kept = parts.filter((part) => {
      const folder = path.posix.normalize(part).replace(/\/+$/, "");
      return folder !== mount && !folder.startsWith(`${mount}/`);
    });
    if (kept.length === parts.length) continue;
    if (kept.some(Boolean)) env[key] = kept.join(":");
    else delete env[key];
  }
  return env;
}

// Electron leaves the pipe of the AppImage runtime open in the programs that it starts. A relaunch
// that inherits it keeps the old mount forever. Only bash can close a file number of more than one digit.
const CLOSE_FILES_THEN_RUN =
  'for fd in /proc/self/fd/*; do fd=${fd##*/}; case $fd in *[!0-9]*|[012]) ;; *) eval "exec $fd>&-" ;; esac; done; exec "$@"';

/** How Electron starts this app again with `args`. Its default is the program in the mount, which is gone by then. */
export function relaunchCommand(args: string[], env: NodeJS.ProcessEnv = process.env): { execPath?: string; args: string[] } {
  const program = installedProgram(env, "");
  return program ? { execPath: "/bin/bash", args: ["-p", "-c", CLOSE_FILES_THEN_RUN, "bash", program, ...args] } : { args };
}

/** A folder of the XDG base directory rules. A relative value does not count. */
function xdg(name: string, fallback: string[], env: NodeJS.ProcessEnv, home: string): string {
  const own = env[name];
  return own && path.posix.isAbsolute(own) ? own : path.posix.join(home, ...fallback);
}

/** The folder where systemd reads the units of this user. */
export function userUnitFolder(env: NodeJS.ProcessEnv = process.env, home: string = os.homedir()): string {
  return path.posix.join(xdg("XDG_CONFIG_HOME", [".config"], env, home), "systemd", "user");
}

/** The folder for the files that programs of this user share. */
export function userDataFolder(env: NodeJS.ProcessEnv = process.env, home: string = os.homedir()): string {
  return xdg("XDG_DATA_HOME", [".local", "share"], env, home);
}

/**
 * The .desktop entry of the installed app. electron-builder names the entry by
 * the program, so `linux.executableName` in electron-builder.yml has the same name.
 */
export function linuxDesktopName(stamp: string | null): string {
  return stamp?.trim().toLowerCase() === "staging" ? "skynet-staging.desktop" : "skynet.desktop";
}

export const NO_SANDBOX_TEXT =
  "Skynet cannot use its sandbox on this computer, and it does not run without it. The sandbox keeps web pages away from your files. " +
  "Install the .deb package of Skynet instead of the AppImage: it sets up the sandbox. " +
  "If you have no .deb system, permit unprivileged user namespaces, then start Skynet again.";

/**
 * Whether Chromium runs without its sandbox. The start script that electron-builder puts in an AppImage adds
 * this switch, with no message, when the system blocks user namespaces. T3 Code ships the same script and runs on.
 */
export function runsWithoutSandbox(commandLine: { hasSwitch(name: string): boolean }): boolean {
  return commandLine.hasSwitch("no-sandbox");
}

/**
 * Stop a packaged app that has no sandbox, with the reason on screen. Returns
 * false, and does nothing, when the app can start.
 */
export function stopWithoutSandbox(
  app: { isPackaged: boolean; commandLine: { hasSwitch(name: string): boolean }; whenReady(): Promise<unknown>; exit(code: number): void },
  showErrorBox: (title: string, text: string) => void,
  log: (line: string) => void,
  platform: NodeJS.Platform = process.platform,
): boolean {
  if (platform !== "linux" || !app.isPackaged || !runsWithoutSandbox(app.commandLine)) return false;
  log(NO_SANDBOX_TEXT);
  // Before ready, Electron on Linux writes the message to stderr only.
  void app.whenReady().then(() => {
    showErrorBox("Skynet did not start", NO_SANDBOX_TEXT);
    // systemd starts the app again after any other exit code, and each start would show the message.
    app.exit(0);
  });
  return true;
}
