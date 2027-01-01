/**
 * The Linux systems inside this Windows computer (WSL). T3's own launcher installs or reuses its server in one, as over
 * SSH, but `wsl.exe` takes the place of `ssh`. WSL forwards its loopback ports to Windows, so there is no tunnel.
 */
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { createServer } from "node:net";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { buildRemoteLaunchScript, isValidDistroName, parseWslDistroList } from "./t3.ts";
import type { WslDistro } from "./types.ts";

const LIST_MS = 10_000;
/** T3's own limit for a launch that can download its runtime. */
const LAUNCH_MS = 900_000;
const SHORT_MS = 30_000;
const FORWARD_MS = 20_000;
/** The folder of T3's launcher in `~/.t3/ssh-launch`. Each Linux system has its own home, so one name fits all. */
const KEY = "skynet-wsl";
const FOLDER = `"$HOME/.t3/ssh-launch/${KEY}"`;
const SERVICES = "HKLM\\SYSTEM\\CurrentControlSet\\Services";

const PAIR = `set -eu\n${FOLDER}/run-t3.sh auth pairing create --base-dir "$HOME/.t3" --json\n`;
/** Only the server that this launcher started, and only while its number still belongs to it. */
const STOP = `set -eu
D=${FOLDER}
[ "$(cat "$D/managed" 2>/dev/null || true)" = managed ] || exit 0
P="$(cat "$D/pid")"
case "$(ps -ww -o args= -p "$P" 2>/dev/null || tr '\\0' ' ' <"/proc/$P/cmdline" 2>/dev/null || true)" in
  *" serve --host 127.0.0.1 --port "*) kill "$P" ;;
esac
rm -f "$D/pid" "$D/port" "$D/managed"
`;

const HOME_FOLDER = `printf '\\n%s\\n' "$(getent passwd "$(id -un)" | cut -d: -f6)"\n`;
/** A Linux path stays, and `wslpath` knows where Linux has the drives of Windows. Only a folder gives an answer. */
const findFolder = (path: string) => `set -eu
P='${path.replaceAll("'", `'\\''`)}'
case "$P" in /*) ;; *) P="$(wslpath -a -u "$P")" ;; esac
[ -d "$P" ]
printf '\\n%s\\n' "$P"
`;

/** How Windows names a folder of the Linux system. */
const toWindows = (distro: string, path: string) => `\\\\wsl.localhost\\${distro}${path.replaceAll("/", "\\")}`;

/** T3 takes a leading hyphen, which `wsl.exe` could read as an option. */
export const isDistro = (name: unknown): name is string => typeof name === "string" && !name.startsWith("-") && isValidDistroName(name);

export class WslError extends Error {
  readonly _tag = "WslError";
  readonly stderr: string;
  readonly code: number | null;
  constructor(message: string, stderr = "", code: number | null = null) {
    super(message);
    this.stderr = stderr;
    this.code = code;
  }
}

export interface Wsl {
  distros(): Promise<readonly WslDistro[]>;
  /** Starts or reuses the server in the Linux system, and keeps that system awake. */
  ensure(distro: string, version: string, options: { readonly issuePairingToken: boolean }, signal: AbortSignal): Promise<{ readonly httpBaseUrl: string; readonly pairingToken: string | null }>;
  /** The home folder of the Linux user, as Windows names it. */
  home(distro: string): Promise<string>;
  /** Both names of a folder, from its Linux or its Windows path. Null when the Linux system has no such folder. */
  folder(distro: string, path: string): Promise<{ readonly linux: string; readonly windows: string } | null>;
  /** Windows may put the Linux system to sleep again. */
  release(distro: string): void;
  stop(distro: string): Promise<void>;
  close(): void;
}

function run(program: string, args: readonly string[], options: { readonly input?: string; readonly ms: number; readonly signal?: AbortSignal }): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const child = spawn(program, args, { windowsHide: true, timeout: options.ms, ...(options.signal && { signal: options.signal }) });
    const out: Buffer[] = [];
    const err: Buffer[] = [];
    child.stdout.on("data", (part: Buffer) => out.push(part));
    child.stderr.on("data", (part: Buffer) => err.push(part));
    // The program can end before it reads everything. Its exit code tells the rest.
    child.stdin.on("error", () => {});
    child.on("error", reject);
    child.on("close", (code) => {
      if (code === 0) return resolve(Buffer.concat(out));
      // `wsl.exe` itself writes UTF-16, the programs in it write UTF-8.
      reject(new WslError(code === null ? "WSL did not answer in time." : `WSL ended with code ${code}.`, Buffer.concat([...err, ...out]).toString("utf8").replaceAll("\0", ""), code));
    });
    child.stdin.end(options.input ?? "");
  });
}

function lastLine<T>(out: Buffer): T {
  try {
    return JSON.parse(out.toString("utf8").trim().split("\n").at(-1)!) as T;
  } catch {
    // The output can hold a code, so none of it goes on.
    throw new WslError("The engine in WSL gave no answer that can be read.");
  }
}

/** A login shell can print a greeting before the answer. */
const lastText = (out: Buffer) => out.toString("utf8").replace(/\n$/, "").split("\n").at(-1)!;

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address() as { readonly port: number };
      server.close(() => resolve(port));
    });
  });
}

async function answers(url: string, signal: AbortSignal): Promise<boolean> {
  for (const end = Date.now() + FORWARD_MS; Date.now() < end; await sleep(250, undefined, { signal })) {
    const found = await fetch(new URL("/.well-known/t3/environment", url), { redirect: "error", signal: AbortSignal.any([signal, AbortSignal.timeout(5_000)]) }).catch(() => null);
    if (found?.ok) return true;
  }
  return false;
}

/** Null when this computer has no WSL. */
export async function findWsl(platform: NodeJS.Platform = process.platform, windows = process.env["windir"] ?? "C:\\Windows"): Promise<Wsl | null> {
  const program = join(windows, "System32", "wsl.exe");
  if (platform !== "win32" || !existsSync(program)) return null;
  // Windows without WSL has a `wsl.exe` too, which only offers the install. Its service shows the difference.
  const registry = join(windows, "System32", "reg.exe");
  const has = (key: string) => run(registry, ["query", key], { ms: SHORT_MS }).then(() => true, () => false);
  const [readable, ...services] = await Promise.all([has(SERVICES), has(`${SERVICES}\\WSLService`), has(`${SERVICES}\\LxssManager`)]);
  return readable && !services.includes(true) ? null : openWsl(program);
}

export function openWsl(program: string): Wsl {
  const awake = new Map<string, ChildProcess>();
  const shell = (distro: string, script: string, ms: number, signal?: AbortSignal, ...args: string[]) => {
    if (!isDistro(distro)) throw new WslError("This is not the name of a Linux system.");
    // The script goes over stdin: `wsl.exe` changes the quotes in its arguments.
    return run(program, ["-d", distro, "--exec", "sh", "-l", "-s", "--", ...args], { input: script, ms, ...(signal && { signal }) });
  };
  const release = (distro: string) => {
    awake.get(distro)?.stdin?.end();
    awake.delete(distro);
  };
  /** Windows stops a Linux system without an open session, and the server in it. `cat` ends with this process. */
  const keepAwake = (distro: string) => {
    if (awake.has(distro)) return;
    const child = spawn(program, ["-d", distro, "--exec", "cat"], { windowsHide: true, stdio: ["pipe", "ignore", "ignore"] });
    const gone = () => {
      if (awake.get(distro) === child) awake.delete(distro);
    };
    child.stdin.on("error", () => {});
    child.on("error", gone);
    child.on("exit", gone);
    awake.set(distro, child);
  };
  return {
    distros: async () => parseWslDistroList(await run(program, ["-l", "-v"], { ms: LIST_MS })).filter(({ name }) => isDistro(name)).map(({ name, isDefault }) => ({ name, isDefault })),
    async ensure(distro, version, { issuePairingToken }, signal) {
      if (!isDistro(distro)) throw new WslError("This is not the name of a Linux system.");
      keepAwake(distro);
      const releaseBaseUrl = process.env["T3CODE_RELEASE_BASE_URL"]?.trim();
      // T3 looks for a free port only inside Linux. Windows must have it free too, so the first start gets one from here.
      const seed = `mkdir -p ${FOLDER}\n[ -s ${FOLDER}/port ] || echo ${await freePort()} >${FOLDER}/port\n`;
      const launch = buildRemoteLaunchScript({ archiveVersion: version, ...(releaseBaseUrl && { releaseBaseUrl }) });
      const { remotePort, remoteHost } = lastLine<{ readonly remotePort?: number; readonly remoteHost?: string }>(await shell(distro, seed + launch, LAUNCH_MS, signal, KEY));
      if (!Number.isInteger(remotePort)) throw new WslError("The engine in WSL named no port.");
      const httpBaseUrl = `http://${remoteHost === "::1" ? "[::1]" : "127.0.0.1"}:${remotePort}/`;
      if (!(await answers(httpBaseUrl, signal))) throw new WslError("The engine runs in WSL, but Windows does not reach it. Check localhostForwarding in .wslconfig.");
      if (!issuePairingToken) return { httpBaseUrl, pairingToken: null };
      const { credential } = lastLine<{ readonly credential?: string }>(await shell(distro, PAIR, SHORT_MS, signal));
      if (!credential) throw new WslError("The engine in WSL gave no code.");
      return { httpBaseUrl, pairingToken: credential };
    },
    async home(distro) {
      const home = lastText(await shell(distro, HOME_FOLDER, SHORT_MS));
      return toWindows(distro, home.startsWith("/") ? home : "/home");
    },
    async folder(distro, path) {
      if (/[\0\r\n]/.test(path)) return null;
      try {
        const linux = lastText(await shell(distro, findFolder(path), SHORT_MS));
        return linux.startsWith("/") ? { linux, windows: toWindows(distro, linux) } : null;
      } catch (error) {
        // The script ended by itself, so the folder is missing. WSL itself ends with 4294967295 (-1).
        if (error instanceof WslError && error.code !== null && error.code > 0 && error.code < 126) return null;
        throw error;
      }
    },
    release,
    async stop(distro) {
      try {
        await shell(distro, STOP, SHORT_MS);
      } finally {
        release(distro);
      }
    },
    close() {
      for (const distro of [...awake.keys()]) release(distro);
    },
  };
}
