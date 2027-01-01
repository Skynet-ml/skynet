import os from "node:os";
import { isLinux, isWindows, pathOf, type Platform } from "./index";

export const DATA_DIR_ENV = "SKYNET_DESKTOP_DATA_DIR";

/** The folder for settings, secrets and local state. */
export function dataFolder(userData: string, env: NodeJS.ProcessEnv = process.env): string {
  return env[DATA_DIR_ENV] || userData;
}

function localAppData(home: string, env: NodeJS.ProcessEnv): string {
  return env.LOCALAPPDATA || pathOf("win32").join(home, "AppData", "Local");
}

/**
 * The folder for the staged runtime and the Python environment. On Windows the
 * data folder is in the roaming profile, which a company network can copy at
 * each sign-in, so these large files go to the local profile.
 */
export function runtimeFolder(
  dataDir: string,
  env: NodeJS.ProcessEnv = process.env,
  platform: Platform = process.platform,
  home: string = os.homedir(),
): string {
  if (!isWindows(platform) || env[DATA_DIR_ENV]) return dataDir;
  const p = pathOf(platform);
  return p.join(localAppData(home, env), p.basename(dataDir));
}

/** The folders where the installers of the coding CLIs put them. */
export function cliFolders(
  home: string = os.homedir(),
  env: NodeJS.ProcessEnv = process.env,
  platform: Platform = process.platform,
): string[] {
  if (isLinux(platform)) return [`${home}/.local/bin`, "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin"];
  if (!isWindows(platform)) return [`${home}/.local/bin`, "/opt/homebrew/bin", "/usr/local/bin"];
  const { join } = pathOf(platform);
  return [
    join(home, ".local", "bin"),
    join(env.APPDATA || join(home, "AppData", "Roaming"), "npm"),
    join(localAppData(home, env), "Microsoft", "WinGet", "Links"),
  ];
}

// Windows opens a device for these names, also with an extension ("con.txt").
const WINDOWS_DEVICE = /^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])\s*(\.|$)/i;

export const WINDOWS_FORBIDDEN_CHARS = /[<>:"/\\|?*\u0000-\u001f]/g;

/** True for a name that is a device on Windows. Always false on other systems. */
export function isReservedName(name: string, platform: Platform = process.platform): boolean {
  return isWindows(platform) && WINDOWS_DEVICE.test(name);
}

/** True when the platform can store a file or folder with exactly this name. Other systems have no extra rule here. */
export function isStorableName(name: string, platform: Platform = process.platform): boolean {
  if (!isWindows(platform)) return true;
  return !isReservedName(name, platform) && name.search(WINDOWS_FORBIDDEN_CHARS) === -1 && !/[. ]$/.test(name);
}

/** True for a path that names another computer or a device. To look at such a path can send the user's sign-in to that computer. */
export function isNetworkPath(file: string, platform: Platform = process.platform): boolean {
  return isWindows(platform) && /^[\\/]{2}/.test(file);
}
