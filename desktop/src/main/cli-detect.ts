import { execFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { executableName, isWindows, pathOf, type Platform } from "./platform";
import { cliFolders } from "./platform/paths";
import { buildChildEnv } from "./shell-env";

/** When set, every binary (container and docker) is looked up only in this directory. */
export const FAKE_CLI_DIR_ENV = "SKYNET_DESKTOP_FAKE_CLI_DIR";

const PROBE_TIMEOUT_MS = 15_000;

/** Docker is optional now: the app uses it only for the one-time copy of the old database. */
export interface DockerStatus {
  path: string | null;
  running: boolean;
  error: string | null;
}

export type RunResult = { code: number; stdout: string; stderr: string };
export type Runner = (file: string, args: string[], env: Record<string, string>) => Promise<RunResult>;

const defaultRunner: Runner = (file, args, env) =>
  new Promise((resolve) => {
    execFile(
      file,
      args,
      { env, timeout: PROBE_TIMEOUT_MS, windowsHide: true, maxBuffer: 2 * 1024 * 1024, encoding: "utf8" },
      (err, stdout, stderr) => {
        const code = err ? (typeof err.code === "number" ? err.code : 1) : 0;
        resolve({ code, stdout: String(stdout ?? ""), stderr: String(stderr ?? "") });
      },
    );
  });

/** The directories searched for docker. */
export function searchDirs(loginPath: string, env: NodeJS.ProcessEnv = process.env, platform?: Platform): string[] {
  const fake = env[FAKE_CLI_DIR_ENV];
  if (fake) return [fake];
  if (isWindows(platform)) {
    const own = loginPath.split(pathOf(platform).delimiter).filter(Boolean);
    return [...new Set([...own, ...cliFolders(env.USERPROFILE, env, platform)])];
  }
  const home = env.HOME ?? "";
  // Docker Desktop links its CLI into ~/.docker/bin when it lacks admin rights for /usr/local/bin.
  const extras = ["/opt/homebrew/bin", "/usr/local/bin", `${home}/.docker/bin`, `${home}/.local/bin`];
  const dirs = [...loginPath.split(":"), ...extras].filter(Boolean);
  return [...new Set(dirs)];
}

/** Find an executable by name in the given directories. On Windows only an .exe, which Node can start without a shell. */
export function findExecutable(name: string, dirs: string[], platform?: Platform): string | null {
  for (const dir of dirs) {
    const candidate = path.join(dir, executableName(name, platform));
    try {
      const stat = fs.statSync(candidate);
      if (!stat.isFile()) continue;
      fs.accessSync(candidate, fs.constants.X_OK);
      return candidate;
    } catch {
      continue;
    }
  }
  return null;
}

/** The `container` CLI: the bundled one, or a fake from the fake directory. */
export function containerBin(bundled: string, env: NodeJS.ProcessEnv = process.env): string {
  const fake = env[FAKE_CLI_DIR_ENV];
  return fake ? path.join(fake, "container") : bundled;
}

/** The PATH children see: the fake dir first when it is set, so fakes win over real installs. */
export function childPath(loginPath: string, env: NodeJS.ProcessEnv = process.env, platform?: Platform): string {
  const fake = env[FAKE_CLI_DIR_ENV];
  return fake ? `${fake}${pathOf(platform).delimiter}${loginPath}` : loginPath;
}

/** Find docker and check that its daemon answers. */
export async function probeDocker(dirs: string[], env: Record<string, string>, run: Runner = defaultRunner): Promise<DockerStatus> {
  const bin = findExecutable("docker", dirs);
  if (!bin) return { path: null, running: false, error: null };
  const res = await run(bin, ["info", "--format", "{{.ServerVersion}}"], buildChildEnv(env));
  if (res.code === 0 && res.stdout.trim()) return { path: bin, running: true, error: null };
  const error = (res.stderr || res.stdout).trim().split("\n").pop() ?? null;
  return { path: bin, running: false, error: error || null };
}
