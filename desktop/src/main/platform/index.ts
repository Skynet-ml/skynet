import path from "node:path";

/** Each function in this folder takes the platform as an argument, so a test on a Mac can check the Windows result. */
export type Platform = NodeJS.Platform;

export function isWindows(platform: Platform = process.platform): boolean {
  return platform === "win32";
}

export function isLinux(platform: Platform = process.platform): boolean {
  return platform === "linux";
}

export function isMac(platform: Platform = process.platform): boolean {
  return platform === "darwin";
}

/** The path rules (separator, delimiter) of a platform. */
export function pathOf(platform: Platform = process.platform): path.PlatformPath {
  return isWindows(platform) ? path.win32 : path.posix;
}

/** The file name of a program that the app starts itself: `uv`, or `uv.exe`. */
export function executableName(name: string, platform: Platform = process.platform): string {
  return isWindows(platform) ? `${name}.exe` : name;
}

/** The file names under which a CLI can be installed. npm installs a `.cmd` file on Windows, which Node cannot start without a shell. */
export function installedNames(name: string, platform: Platform = process.platform): string[] {
  return isWindows(platform) ? [`${name}.exe`, `${name}.cmd`] : [name];
}

/** A program of Windows by its full path, so no other file with that name on PATH or in the current folder can run. */
export function systemProgram(...parts: string[]): string {
  return path.win32.join(process.env.SystemRoot || "C:\\Windows", "System32", ...parts);
}
