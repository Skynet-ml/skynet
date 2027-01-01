import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import type { IpcMain, IpcMainInvokeEvent } from "electron";
import { rememberPickedFolder, recordPickedFolder } from "./folders";
import { isWindows, systemProgram, type Platform } from "./platform";
import { startOptions } from "./platform/process-control";
import { endAtQuit } from "./supervisor";

/** The Linux engine that the Windows installer carries, and its SHA-256. */
export const WSL_RUNTIME = "wsl-runtime.tar.gz";
/** The backend writes this file in the local state folder when the engine in WSL did not start again and again. */
export const WSL_FAILED_FILE = "wsl-engine-failed.json";
const SETTINGS_FILE = "wsl-engine.json";

/** The chats of one variant of the app, in the Linux home. T3 refuses a second server on the same folder. */
const dataFolder = (variant: string | null): string => `.skynet/engine${variant ? `-${variant}` : ""}`;
/** The same folder as in `t3/engine.py`. The chats without a project work in it, so it is open without a pick. */
const scratchFolder = (variant: string | null): string => `${dataFolder(variant)}/scratch`;

const LIST_MS = 8_000;
/** The first command starts the Linux system, which can take a while. */
const PROBE_MS = 30_000;
const INSTALL_MS = 120_000;
const PRUNE_MS = 30_000;
const SERVICES = "HKLM\\SYSTEM\\CurrentControlSet\\Services";

export interface WslDistro {
  name: string;
  isDefault: boolean;
}

export interface WslSettings {
  wslOnly: boolean;
  /** Null follows the default distribution of WSL. */
  distro: string | null;
}

export interface WslRuntime {
  distro: string;
  root: string;
  home: string;
  path: string;
}

/** `keep` is false when the setting can never work as it is, so it goes off. */
export type WslStart = { ok: true; runtime: WslRuntime } | { ok: false; keep: boolean; message: string };

const DISTRO_NAME = /^(?!-)(?!\.{1,2}$)[\w.-](?:[\w .-]*[\w.-])?$/;
export const isDistroName = (name: unknown): name is string => typeof name === "string" && DISTRO_NAME.test(name);

/** `wsl.exe -l -v` writes UTF-16 or, with WSL_UTF8=1, UTF-8. The header is in the language of Windows. */
export function parseDistros(out: Buffer): WslDistro[] {
  const zeros = out.subarray(0, 80).filter((byte, index) => index % 2 === 1 && byte === 0).length;
  const wide = (out[0] === 0xff && out[1] === 0xfe) || zeros > 10;
  return out
    .toString(wide ? "utf16le" : "utf8")
    .replace(/^\uFEFF/, "")
    .split(/\r?\n/)
    .slice(1)
    .flatMap((line) => {
      const fields = line.replace(/^\s*\*?\s*/, "").trim().split(/\s{2,}/);
      const [name] = fields;
      return fields.length >= 3 && /^[12]$/.test(fields.at(-1)!) && isDistroName(name) ? [{ name, isDefault: line.trimStart().startsWith("*") }] : [];
    });
}

/** The distribution and the Linux path of a `\\wsl.localhost` folder. Null for each other folder. */
export function fromWslUnc(folder: string): { distro: string; linux: string } | null {
  const match = /^\\\\(?:wsl\.localhost|wsl\$)\\([^\\]+)(?:\\(.*))?$/i.exec(folder);
  return match ? { distro: match[1]!, linux: `/${(match[2] ?? "").split("\\").filter(Boolean).join("/")}` } : null;
}

export const toWslUnc = (distro: string, linux: string): string => `\\\\wsl.localhost\\${distro}${linux.replaceAll("/", "\\")}`;

const quoted = (text: string): string => `'${text.replaceAll("'", `'\\''`)}'`;

/** After a quit began, no new command may start: nothing would stop it. */
let isQuitting = (): boolean => false;

class WslCommandError extends Error {
  constructor(
    message: string,
    readonly code: number | null,
  ) {
    super(message);
  }
}

function run(program: string, args: string[], { input = "", ms }: { input?: string; ms: number }): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    if (isQuitting()) return reject(new Error("Skynet is quitting."));
    const child = spawn(program, args, { ...startOptions(), timeout: ms });
    endAtQuit(child);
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
      const detail = Buffer.concat(err).toString("utf8").replaceAll("\0", "").trim().slice(-500);
      reject(new WslCommandError(code === null ? "WSL did not answer in time." : detail || `WSL ended with code ${code}.`, code));
    });
    child.stdin.end(input);
  });
}

/** The value after a prefix. A login shell can print other lines around it. */
function answer(out: Buffer, prefix: string): string | null {
  const line = out.toString("utf8").split("\n").findLast((text) => text.startsWith(prefix));
  return line === undefined ? null : line.slice(prefix.length).replace(/\r$/, "");
}

const SHARED = `set -eu
parent="$HOME/.skynet/wsl-runtime"
mkdir -p "$parent"
exec 9>"$parent/install.lock"
flock -x 9
digest() { (cd "$1" && cat node engine.mjs t3/dist/bin.mjs | sha256sum | cut -d' ' -f1); }
ready() { [ -s "$1/.ready" ] && "$1/node" --version >/dev/null 2>&1 && [ "$(cat "$1/.ready")" = "$(digest "$1")" ]; }
# The pattern goes over stdin: as an argument, grep would find its own command line.
in_use() { [ ! -d /proc/self ] || printf '%s/' "$1" | grep -qF -f - /proc/[0-9]*/cmdline 2>/dev/null; }
`;

const loginScript = (variant: string | null): string => `mkdir -p "$HOME/${scratchFolder(variant)}"
s="$(command -v bash || command -v sh)"
exec "$s" -l -c 'printf "\\nresolvedHome:%s\\nresolvedPath:%s\\n" "$HOME" "$PATH"' </dev/null
`;

/** Installs the engine in the home folder of the Linux user, once for each version. */
const installScript = (archive: string, windowsArchive: string, sha256: string): string => `${SHARED}
archive=${quoted(archive)}
hash=${quoted(sha256)}
root="$parent/sha256-$hash"
finish() { touch "$root/.selected"; printf '\\nruntimeRoot:%s\\n' "$root"; exit 0; }
if ready "$root"; then finish; fi
[ -n "$archive" ] || archive="$(wslpath -a -u ${quoted(windowsArchive)} 2>/dev/null || true)"
if [ ! -r "$archive" ]; then
  printf '\\narchiveStage:%s\\n' "$(mktemp -d "$parent/archive.tmp.XXXXXX")"
  exit 0
fi
got="$(sha256sum <"$archive" | cut -d' ' -f1)"
if [ "$got" != "$hash" ]; then
  printf 'WSL runtime archive does not match its recorded SHA-256 (expected %s, got %s)\\n' "$hash" "$got" >&2
  exit 1
fi
if [ -e "$root" ]; then
  old="$(mktemp -d "$root.stale.XXXXXX")"
  mv "$root" "$old/"
  in_use "$root" || rm -rf "$old"
fi
new="$(mktemp -d "$root.tmp.XXXXXX")"
trap 'rm -rf "$new"' EXIT
tar -xzf "$archive" -C "$new" --strip-components=1
"$new/node" --version >/dev/null
digest "$new" >"$new/.ready"
mv "$new" "$root"
finish
`;

/** Keeps this version and the newest one before it. Another copy of the app can still use an older one. */
const pruneScript = (root: string): string => `${SHARED}
current=${quoted(root)}
kept=
# A home folder can have a space in its name.
IFS='
'
for dir in $(ls -dt "$parent"/sha256-*/.selected 2>/dev/null); do
  dir="\${dir%/.selected}"
  case "$dir" in "$current") continue ;; "$parent"/sha256-*) ;; *) continue ;; esac
  if [ -z "$kept" ]; then kept="$dir"; continue; fi
  in_use "$dir" || rm -rf "$dir"
done
find "$parent" -mindepth 1 -maxdepth 1 -type d \\( -name '*.tmp.*' -o -name '*.stale.*' \\) -mmin +120 -exec rm -rf {} +
`;

const folderScript = (folder: string): string => `set -eu
p=${quoted(folder)}
case "$p" in /*) ;; *) p="$(wslpath -a -u "$p")" ;; esac
p="$(realpath -e -- "$p")"
[ -d "$p" ]
printf '\\nfolder:%s\\n' "$p"
`;

/** A link stays a link: a CLI in a folder of links must not become the path of its current version. */
const nameScript = (name: string): string => `set -eu
p=${quoted(name)}
case "$p" in /*) ;; *) p="$(wslpath -a -u "$p")" ;; esac
[ -e "$p" ]
printf '\\npath:%s\\n' "$p"
`;

/** Who reads a path that the user picked. The engine can run in Linux, and then it has other names for the files. */
export type PathReader = "engine" | "computer";

export interface Wsl {
  program: string;
  distros(): Promise<WslDistro[]>;
  /** Makes the data folder of this variant of the app too. */
  login(distro: string, variant: string | null): Promise<{ home: string; path: string }>;
  install(distro: string, archive: string, sha256: string): Promise<string>;
  prune(distro: string, root: string): Promise<void>;
  /** The real Linux path of a folder, from its Linux or its Windows path. Null when Linux has no such folder. */
  folder(distro: string, folder: string): Promise<string | null>;
  /** The Linux name of a file or folder, as `folder` but with its links. */
  name(distro: string, name: string): Promise<string | null>;
}

export function openWsl(program: string, copyIn: (from: string, distro: string, to: string) => Promise<void> = (from, distro, to) => fs.promises.copyFile(from, toWslUnc(distro, to))): Wsl {
  // The script goes over stdin: `wsl.exe` changes the quotes in its arguments.
  const shell = (distro: string, input: string, ms: number) => run(program, ["-d", distro, "--exec", "sh", "-s"], { input, ms });
  const find = async (distro: string, name: string, script: (name: string) => string, prefix: string) => {
    if (/[\0\r\n]/.test(name)) return null;
    try {
      return answer(await shell(distro, script(name), PROBE_MS), prefix);
    } catch (err) {
      // The script ended by itself, so nothing is there. WSL itself ends with 4294967295 (-1).
      if (err instanceof WslCommandError && err.code !== null && err.code > 0 && err.code < 126) return null;
      throw err;
    }
  };
  return {
    program,
    distros: async () => parseDistros(await run(program, ["-l", "-v"], { ms: LIST_MS })),
    async login(distro, variant) {
      const out = await shell(distro, loginScript(variant), PROBE_MS);
      const home = answer(out, "resolvedHome:");
      const found = answer(out, "resolvedPath:");
      if (!home?.startsWith("/") || !found) throw new Error("The Linux system did not name its home folder.");
      return { home, path: found };
    },
    async install(distro, archive, sha256) {
      let out = await shell(distro, installScript("", archive, sha256), INSTALL_MS);
      const stage = answer(out, "archiveStage:");
      if (stage?.startsWith("/")) {
        // This Linux system does not see the drives of Windows, but Windows sees its folders.
        const inside = `${stage}/${WSL_RUNTIME}`;
        try {
          await copyIn(archive, distro, inside);
          out = await shell(distro, installScript(inside, archive, sha256), INSTALL_MS);
        } finally {
          await shell(distro, `rm -rf -- ${quoted(stage)}\n`, PRUNE_MS).catch(() => {});
        }
      }
      const root = answer(out, "runtimeRoot:");
      if (!root?.startsWith("/")) throw new Error("The Linux system did not take the engine.");
      return root;
    },
    async prune(distro, root) {
      await shell(distro, pruneScript(root), PRUNE_MS);
    },
    folder: (distro, folder) => find(distro, folder, folderScript, "folder:"),
    name: (distro, name) => find(distro, name, nameScript, "path:"),
  };
}

/** Null when this computer has no WSL. */
export async function findWsl(platform?: Platform, program = systemProgram("wsl.exe"), registry = systemProgram("reg.exe")): Promise<Wsl | null> {
  if (!isWindows(platform) || !fs.existsSync(program)) return null;
  // Windows without WSL has a `wsl.exe` too, which only offers the install. Its service shows the difference.
  const has = (key: string) => run(registry, ["query", key], { ms: LIST_MS }).then(() => true, () => false);
  const [readable, ...services] = await Promise.all([has(SERVICES), has(`${SERVICES}\\WSLService`), has(`${SERVICES}\\LxssManager`)]);
  return readable && !services.includes(true) ? null : openWsl(program);
}

/** Where T3 looks for the policy file of Windows (`managedPolicyPath`). The name is fixed there too. */
const WINDOWS_POLICY_FILE = "C:\\Program Files\\T3Code\\policy.json";
const WINDOWS_POLICIES = "HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies";

/**
 * Whether an administrator manages this Windows computer. As in T3 (`DesktopWslEnvironment.makeIsAvailable`): a server
 * in WSL reads the policy of Linux and never this one, so any policy here keeps the engine out of WSL.
 * It throws when the answer is not sure.
 */
export async function isManagedWindows(registry = systemProgram("reg.exe"), file = WINDOWS_POLICY_FILE): Promise<boolean> {
  try {
    await fs.promises.lstat(file);
    return true;
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== "ENOENT") throw err;
  }
  const query = async (...args: string[]) =>
    (await run(registry, ["query", ...args, "/reg:64"], { ms: LIST_MS }))
      .toString("latin1")
      .split(/\r?\n/)
      .map((line) => line.trim().toLowerCase())
      .filter(Boolean);
  // `reg.exe` gives the same code for a missing key and for one that it cannot read, so only the list of its parent shows that a key is missing.
  let key = WINDOWS_POLICIES;
  for (const name of ["T3Tools", "T3Code"]) {
    const children = await query(key);
    key = `${key}\\${name}`;
    if (!children.includes(key.toLowerCase())) return false;
  }
  // Group Policy can leave these keys empty when a policy goes away. Each other line is a value or an unknown key.
  const empty = [key, `${key}\\Clients`, `${key}\\AllowedDrivers`].map((name) => name.toLowerCase());
  return (await query(key, "/s")).some((line) => !empty.includes(line));
}

/** Puts the engine in the distribution and finds what its start needs. */
export async function prepareWslEngine(wsl: Wsl | null, wanted: string | null, resourcesDir: string, variant: string | null, log: (line: string) => void): Promise<WslStart> {
  const later = (message: string): WslStart => ({ ok: false, keep: true, message });
  const never = (message: string): WslStart => ({ ok: false, keep: false, message });
  if (!wsl) return later("WSL is not available on this computer.");
  try {
    const distros = await wsl.distros();
    if (!distros.length) return never("WSL has no installed distributions.");
    if (wanted !== null && !distros.some(({ name }) => name === wanted)) return never(`WSL distro is not installed: ${wanted}`);
    const distro = wanted ?? distros.find(({ isDefault }) => isDefault)?.name;
    if (!distro) return never("WSL has no default distribution.");
    const archive = path.join(resourcesDir, "wsl", WSL_RUNTIME);
    if (!fs.existsSync(archive)) return later("This installation has no Linux engine.");
    const sha256 = fs.readFileSync(`${archive}.sha256`, "utf8").trim();
    if (!/^[0-9a-f]{64}$/.test(sha256)) return later("The SHA-256 of the Linux engine is not valid.");
    const login = await wsl.login(distro, variant);
    const root = await wsl.install(distro, archive, sha256);
    wsl.prune(distro, root).catch((err: Error) => log(`wsl engine: old versions stay: ${err.message}`));
    return { ok: true, runtime: { distro, root, ...login } };
  } catch (err) {
    return later(err instanceof Error ? err.message : String(err));
  }
}

export interface WslEngineOptions {
  ipcMain: Pick<IpcMain, "handle">;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  stateDir: string;
  resourcesDir: string;
  /** The name of a variant that runs next to Skynet, such as `staging`. It becomes a part of a folder name. */
  variant: string | null;
  quitting: () => boolean;
  find: () => Promise<Wsl | null>;
  /** Whether an administrator manages this computer. An error counts as yes. */
  managed: () => Promise<boolean>;
  /** Shows a message and waits until the user closes it. */
  tell: (title: string, detail: string) => Promise<void>;
  restart: () => void;
  log: (line: string) => void;
}

export interface WslEngine {
  /** What the backend needs to start the engine in WSL. Empty when the engine runs on Windows. */
  env(): Promise<Record<string, string | undefined>>;
  runtime(): WslRuntime | null;
  /** The Windows name of a Linux path in the running distribution. Each other path stays. */
  windowsName(name: string): string;
  /** Opens a folder that the user picked to the chats, and gives the name that its reader has for it. */
  remember(folder: string | null, reader?: PathReader): Promise<string | null>;
  /** The name that its reader has for a file or folder of this computer. It opens nothing to the chats. */
  nameFor(name: string | null, reader: PathReader): Promise<string | null>;
  close(): void;
}

export function setupWslEngine({ ipcMain, fromAppPage, stateDir, resourcesDir, variant, quitting, find, managed, tell, restart, log }: WslEngineOptions): WslEngine {
  isQuitting = quitting;
  const file = path.join(stateDir, SETTINGS_FILE);
  const failedFile = path.join(stateDir, WSL_FAILED_FILE);
  let wsl: Wsl | null = null;
  let running: WslRuntime | null = null;
  /** The engine in WSL did not start in this launch, so Windows runs it until the next one. */
  let gaveUp = false;
  /** The policy can take seconds to answer, so each change waits for the one before it. */
  let changes: Promise<unknown> = Promise.resolve();

  const isManaged = async (): Promise<boolean> => {
    try {
      return await managed();
    } catch (err) {
      log(`wsl engine: the policy of this computer cannot be read: ${err instanceof Error ? err.message : String(err)}`);
      return true;
    }
  };
  const read = (): WslSettings => {
    try {
      const saved = JSON.parse(fs.readFileSync(file, "utf8")) as Partial<WslSettings> | null;
      return { wslOnly: saved?.wslOnly === true, distro: isDistroName(saved?.distro) ? saved.distro : null };
    } catch {
      return { wslOnly: false, distro: null };
    }
  };
  const write = (settings: WslSettings): void => {
    fs.mkdirSync(stateDir, { recursive: true });
    const part = `${file}.${process.pid}.tmp`;
    fs.writeFileSync(part, JSON.stringify(settings), { mode: 0o600 });
    fs.renameSync(part, file);
  };
  const state = async () => {
    const [found, policy] = await Promise.all([find(), isManaged()]);
    return {
      ...read(),
      managed: policy,
      // Without the Linux engine in this app there is nothing to run there.
      available: !policy && found !== null && fs.existsSync(path.join(resourcesDir, "wsl", WSL_RUNTIME)),
      distros: found ? await found.distros().catch(() => []) : [],
      running: running?.distro ?? null,
    };
  };

  const onFailed = (now: fs.Stats): void => {
    if (!now.mtimeMs || !running || gaveUp) return;
    gaveUp = true;
    log("wsl engine: it did not start, so Windows runs the engine for this launch");
    void tell(
      "The WSL engine is still unavailable",
      "Skynet uses the Windows engine for this launch. It tries WSL again the next time the app starts.",
    );
    restart();
  };
  fs.watchFile(failedFile, { interval: 2_000, persistent: false }, onFailed);

  ipcMain.handle("wsl-engine:state", (event) => (fromAppPage(event) ? state() : null));
  const set = async ({ wslOnly, distro }: Partial<WslSettings>) => {
    const before = read();
    const next = { ...before };
    if (typeof wslOnly === "boolean") next.wslOnly = wslOnly;
    if (distro === null || isDistroName(distro)) next.distro = distro;
    // The way back to Windows needs no policy, so it always works.
    if (next.wslOnly && (await isManaged())) return null;
    write(next);
    if (next.wslOnly !== before.wslOnly || (next.wslOnly && next.distro !== before.distro)) {
      gaveUp = false;
      restart();
    }
    return state();
  };
  ipcMain.handle("wsl-engine:set", (event, change: unknown) => {
    if (!fromAppPage(event) || typeof change !== "object" || change === null) return null;
    const done = changes.then(() => set(change));
    changes = done.catch(() => {});
    return done;
  });

  return {
    async env() {
      running = null;
      try {
        fs.rmSync(failedFile, { force: true });
      } catch (err) {
        // Another program can hold the file. Its age did not change, so it gives no second failure.
        log(`wsl engine: the marker of a failed start stays: ${err instanceof Error ? err.message : String(err)}`);
      }
      const settings = read();
      if (!settings.wslOnly || gaveUp) return {};
      // The policy can be newer than the setting.
      const policy = await isManaged();
      wsl = policy ? null : await find();
      const start: WslStart = policy
        ? { ok: false, keep: true, message: "An organization manages this computer, or Skynet cannot read its policy. WSL does not follow that policy." }
        : await prepareWslEngine(wsl, settings.distro, resourcesDir, variant, log);
      if (quitting()) return {};
      if (!start.ok) {
        log(`wsl engine: ${start.message}`);
        if (!start.keep) write({ wslOnly: false, distro: null });
        void tell(
          start.keep ? "The WSL engine is unavailable" : "The WSL engine did not start",
          start.keep
            ? `${start.message}\n\nSkynet uses the Windows engine for this launch. It tries WSL again the next time the app starts.`
            : `${start.message}\n\nSkynet uses the Windows engine. Turn on WSL again in Settings when the distribution is there.`,
        );
        return {};
      }
      running = start.runtime;
      const scratch = `${running.home}/${scratchFolder(variant)}`;
      // A link could open any other folder.
      if ((await wsl!.folder(running.distro, scratch).catch(() => null)) === scratch) recordPickedFolder(stateDir, scratch, toWslUnc(running.distro, scratch));
      log(`wsl engine: ${running.distro} ${running.root}`);
      return {
        SKYNET_ENGINE_WSL_EXE: wsl!.program,
        SKYNET_ENGINE_WSL_DISTRO: running.distro,
        SKYNET_ENGINE_WSL_ROOT: running.root,
        SKYNET_ENGINE_WSL_HOME: running.home,
        SKYNET_ENGINE_WSL_PATH: running.path,
        SKYNET_ENGINE_WSL_DATA: `${running.home}/${dataFolder(variant)}`,
      };
    },
    runtime: () => running,
    windowsName(name) {
      if (!running) return name;
      if (name.startsWith("~/")) return toWslUnc(running.distro, `${running.home}${name.slice(1)}`);
      return name.startsWith("/") ? toWslUnc(running.distro, name) : name;
    },
    async nameFor(name, reader) {
      if (!name || !wsl || !running || reader === "computer") return name;
      const inside = fromWslUnc(name);
      const other = inside && inside.distro.toLowerCase() !== running.distro.toLowerCase();
      const linux = other ? null : await wsl.name(running.distro, inside?.linux ?? name);
      if (linux === null) throw new Error(`${running.distro} does not see this path.`);
      return linux;
    },
    async remember(folder, reader = "engine") {
      const inside = folder === null ? null : fromWslUnc(folder);
      // A folder of another distribution goes to the engine of that one.
      if (!folder || reader === "computer" || !wsl || !running || (inside && inside.distro.toLowerCase() !== running.distro.toLowerCase())) return rememberPickedFolder(stateDir, folder);
      const linux = await wsl.folder(running.distro, inside?.linux ?? folder);
      if (linux === null) throw new Error(`${running.distro} does not see this folder.`);
      // The list holds where the folder really is, so the backend needs no look at a link.
      recordPickedFolder(stateDir, linux, toWslUnc(running.distro, linux));
      return linux;
    },
    close: () => fs.unwatchFile(failedFile, onFailed),
  };
}
