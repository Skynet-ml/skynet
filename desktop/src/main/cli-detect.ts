import { execFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { buildChildEnv } from "./shell-env";

export type CliId = "codex" | "claude";
export const CLI_IDS: readonly CliId[] = ["claude", "codex"];

/**
 * Version floors. These duplicate `backend/core/local/cli_catalog.MIN_VERSIONS`
 * (SKY-111); a change there must change this table too.
 */
export const MIN_VERSIONS: Record<CliId, string> = {
  claude: "2.1.226",
  codex: "0.160.0",
};

/** When set, every binary (container, docker and the CLIs) is looked up only in this directory. */
export const FAKE_CLI_DIR_ENV = "SKYNET_DESKTOP_FAKE_CLI_DIR";

const PROBE_TIMEOUT_MS = 15_000;

export interface CliStatus {
  id: CliId;
  path: string | null;
  version: string | null;
  minVersion: string;
  versionOk: boolean;
}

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
      { env, timeout: PROBE_TIMEOUT_MS, maxBuffer: 2 * 1024 * 1024, encoding: "utf8" },
      (err, stdout, stderr) => {
        const code = err ? (typeof err.code === "number" ? err.code : 1) : 0;
        resolve({ code, stdout: String(stdout ?? ""), stderr: String(stderr ?? "") });
      },
    );
  });

/** Extract the first `major.minor.patch` from a `--version` output. */
export function parseVersion(text: string): string | null {
  const match = /(\d+)\.(\d+)\.(\d+)/.exec(text);
  return match ? `${match[1]}.${match[2]}.${match[3]}` : null;
}

/** Compare two `major.minor.patch` strings numerically. */
export function compareVersions(a: string, b: string): number {
  const pa = a.split(".").map((n) => Number.parseInt(n, 10) || 0);
  const pb = b.split(".").map((n) => Number.parseInt(n, 10) || 0);
  for (let i = 0; i < 3; i++) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (diff !== 0) return diff < 0 ? -1 : 1;
  }
  return 0;
}

export function meetsFloor(version: string | null, floor: string): boolean {
  return version !== null && compareVersions(version, floor) >= 0;
}

/** The directories searched for docker and the CLIs. */
export function searchDirs(loginPath: string, env: NodeJS.ProcessEnv = process.env): string[] {
  const fake = env[FAKE_CLI_DIR_ENV];
  if (fake) return [fake];
  const home = env.HOME ?? "";
  // Docker Desktop links its CLI into ~/.docker/bin when it lacks admin rights for /usr/local/bin.
  const extras = ["/opt/homebrew/bin", "/usr/local/bin", `${home}/.docker/bin`, `${home}/.local/bin`];
  const dirs = [...loginPath.split(":"), ...extras].filter(Boolean);
  return [...new Set(dirs)];
}

/** Find an executable by name in the given directories. */
export function findExecutable(name: string, dirs: string[]): string | null {
  for (const dir of dirs) {
    const candidate = path.join(dir, name);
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
export function childPath(loginPath: string, env: NodeJS.ProcessEnv = process.env): string {
  const fake = env[FAKE_CLI_DIR_ENV];
  return fake ? `${fake}:${loginPath}` : loginPath;
}

/** Probe one CLI: location and version against its floor. */
export async function probeCli(
  id: CliId,
  dirs: string[],
  env: Record<string, string>,
  run: Runner = defaultRunner,
): Promise<CliStatus> {
  const base = { id, minVersion: MIN_VERSIONS[id] };
  const bin = findExecutable(id, dirs);
  if (!bin) return { ...base, path: null, version: null, versionOk: false };
  const res = await run(bin, ["--version"], buildChildEnv(env));
  const version = parseVersion(`${res.stdout}\n${res.stderr}`);
  const versionOk = meetsFloor(version, MIN_VERSIONS[id]);
  return { ...base, path: bin, version, versionOk };
}

export async function probeClis(dirs: string[], env: Record<string, string>, run: Runner = defaultRunner): Promise<CliStatus[]> {
  return Promise.all(CLI_IDS.map((id) => probeCli(id, dirs, env, run)));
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
