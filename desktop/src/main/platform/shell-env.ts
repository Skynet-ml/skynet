import os from "node:os";
import { isWindows, pathOf, systemProgram, type Platform } from "./index";
import { cliFolders } from "./paths";

/** The variables that Windows programs need to start and to find the user's folders. None holds a secret. */
export const WINDOWS_ENV_KEYS = [
  "SystemRoot",
  "SystemDrive",
  "windir",
  "ComSpec",
  "PATHEXT",
  "TEMP",
  "TMP",
  "USERPROFILE",
  "USERNAME",
  "HOMEDRIVE",
  "HOMEPATH",
  "APPDATA",
  "LOCALAPPDATA",
  "ProgramData",
  "ProgramFiles",
  "ProgramFiles(x86)",
  "ProgramW6432",
  "PROCESSOR_ARCHITECTURE",
  "NUMBER_OF_PROCESSORS",
  "ALLUSERSPROFILE",
  "PUBLIC",
  "CommonProgramFiles",
  "CommonProgramFiles(x86)",
  "CommonProgramW6432",
  "COMPUTERNAME",
  "USERDOMAIN",
  "OS",
] as const;

/**
 * The name under which a child inherits a variable, or null when it does not.
 * Windows ignores the case of names ("Path"), so there the listed spelling is
 * used. Two spellings of one name would leave the child with either value.
 */
export function inheritedName(
  key: string,
  allowed: readonly string[],
  prefixes: readonly string[],
  platform: Platform = process.platform,
): string | null {
  if (!isWindows(platform)) return allowed.includes(key) || prefixes.some((prefix) => key.startsWith(prefix)) ? key : null;
  const upper = key.toUpperCase();
  const listed = [...WINDOWS_ENV_KEYS, ...allowed].find((name) => name.toUpperCase() === upper);
  return listed ?? (prefixes.some((prefix) => upper.startsWith(prefix)) ? upper : null);
}

/** PATH on Windows. An app gets the user's full PATH there, so no shell runs; the CLI folders go last. */
export function windowsPath(env: NodeJS.ProcessEnv = process.env, home: string = os.homedir()): string {
  const key = Object.keys(env).find((name) => name.toUpperCase() === "PATH");
  const own = (key && env[key]) || systemProgram();
  const { delimiter } = pathOf("win32");
  return [...new Set([...own.split(delimiter), ...cliFolders(home, env, "win32")])].filter(Boolean).join(delimiter);
}
