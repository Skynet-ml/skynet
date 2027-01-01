import { execFile, spawn } from "node:child_process";
import { createHash, createHmac, pbkdf2Sync, randomBytes } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { executableName, isWindows, systemProgram } from "./platform";
import { killTree, startOptions } from "./platform/process-control";
import { canBind, findFreePort, ownRange, POSTGRES_PORT_RANGE, type PortProbe } from "./ports";

/**
 * Windows has no Apple container runtime, and the app must open without Docker.
 * Linux has none also. There the installer includes the Postgres programs, and the app runs its own
 * server on 127.0.0.1. It needs only `initdb`, `pg_ctl` and `postgres`: small
 * Postgres packages have no client programs.
 */
const PG_MAJOR = "16";
const PG_USER = "skynet";
/** `initdb` makes this database, so no client program has to create one. */
const PG_DB = "postgres";

/** Under the app's data folder. */
export const PG_DATA_DIR = "postgres";
/** `initdb` writes here first, so a first start that stops half way never looks like a finished cluster. */
const PG_NEW_DIR = "postgres.new";
const PG_PASSWORD_FILE = "postgres-init.pw";
/** The hash of the password that the cluster has now. The password is 192 random bits, so the hash does not reveal it. */
const PG_PASSWORD_MARK = "postgres-password.sha256";

/** The development folder of the Postgres programs. An installed app ignores it. */
export const PG_BIN_ENV = "SKYNET_POSTGRES_BIN_DIR";

/**
 * "Copy logs" shows the server log, so it must not hold the user's data. The
 * message, the details and the text of a failed statement can hold it. A start
 * that fails is still in the log: its messages are FATAL or LOG.
 */
const LOG_WITHOUT_DATA = "-c log_min_messages=log -c log_error_verbosity=terse -c log_min_error_statement=panic";

const START_SECONDS = 120;
const STOP_SECONDS = 30;
/** How long a quit waits for a start that still runs, before it stops the server. */
const QUIT_WAIT_MS = 5_000;
/** The server writes its start time some moments after the system makes the process. */
const START_TIME_BEFORE_MS = 2_000;
const START_TIME_AFTER_MS = 60_000;

export interface RunOptions {
  env: Record<string, string>;
  timeoutMs: number;
  /** Text for the program's standard input. */
  input?: string;
  /**
   * Connect no output pipes. The server inherits the handles of `pg_ctl start`
   * on Windows, so a pipe would stay open and the call would never end.
   */
  ignoreOutput?: boolean;
  /** Ends the program and its children early. */
  signal?: AbortSignal;
}

export interface RunResult {
  code: number;
  stdout: string;
  stderr: string;
}

export interface ProcessInfo {
  name: string;
  startedAtMs: number;
  /**
   * Only on Linux, and only for a program named `postgres`: the folder it runs in. A server changes to its
   * data folder before it writes `postmaster.pid`. Null for a program of another user.
   */
  folder?: string | null;
}

export interface NativePostgresDeps {
  /** The folder with `initdb`, `pg_ctl` and `postgres`. */
  binDir: string;
  env: Record<string, string>;
  /** The server's own log file. */
  logFile: string;
  /** Run a program to its end. It gives the exit code and does not throw. */
  run(file: string, args: string[], opts: RunOptions): Promise<RunResult>;
  /**
   * The program name and start time of a live process, or null when no process
   * has this pid. It must throw when the system gives no clear answer.
   */
  processInfo(pid: number): Promise<ProcessInfo | null>;
  log(line: string): void;
  /** The app quits: a start must not go on to its next step. */
  signal?: AbortSignal;
  probe?: PortProbe;
}

/** The folder of the Postgres programs: in the installed app, or from the environment in development. */
export function postgresBinDir(resourcesDir: string, packaged: boolean, env: Record<string, string | undefined>): string {
  const dev = packaged ? undefined : env[PG_BIN_ENV];
  return dev || path.join(resourcesDir, "postgres", "bin");
}

export function nativeDatabaseUrl(password: string, port: number): string {
  return `postgresql://${PG_USER}:${encodeURIComponent(password)}@127.0.0.1:${port}/${PG_DB}`;
}

/** The app's own server, with a stop that is also safe while the start still runs. */
export class NativePostgres {
  private readonly quit = new AbortController();
  private starting: Promise<unknown> = Promise.resolve();

  constructor(
    private readonly deps: Omit<NativePostgresDeps, "signal">,
    private readonly stateDir: string,
  ) {}

  start(password: string): Promise<string> {
    const start = startNativePostgres({ ...this.deps, signal: this.quit.signal }, this.stateDir, password);
    this.starting = start.catch(() => undefined);
    return start;
  }

  async stop(): Promise<void> {
    this.quit.abort(new Error("Skynet quits."));
    let timer: NodeJS.Timeout | undefined;
    await Promise.race([this.starting, new Promise((r) => (timer = setTimeout(r, QUIT_WAIT_MS)))]);
    clearTimeout(timer);
    // A start that did not end in time cannot delete it before the app exits.
    fs.rmSync(path.join(this.stateDir, PG_PASSWORD_FILE), { force: true });
    await stopNativePostgres(this.deps, this.stateDir);
  }
}

/**
 * Start the app's own Postgres and return its database URL. The first start
 * makes the cluster. A server that a crash left on this data folder is stopped
 * first.
 */
export async function startNativePostgres(deps: NativePostgresDeps, stateDir: string, password: string): Promise<string> {
  const dataDir = path.join(stateDir, PG_DATA_DIR);
  if (hasFiles(dataDir)) checkMajor(dataDir);
  else await createCluster(deps, stateDir, password);
  await stopNativePostgres(deps, stateDir);
  await matchPassword(deps, stateDir, password);

  const taken: number[] = [];
  const probe = deps.probe ?? canBind;
  for (;;) {
    const port = await findFreePort(ownRange(POSTGRES_PORT_RANGE), { taken, probe });
    deps.signal?.throwIfAborted();
    // The command line wins over each config file, so no file can open the server to the network.
    const options = `-p ${port} -c listen_addresses=127.0.0.1 -c unix_socket_directories= ${LOG_WITHOUT_DATA}`;
    const start = await run(deps, "pg_ctl", ["start", "-D", dataDir, "-l", deps.logFile, "-w", "-t", String(START_SECONDS), "-o", options], {
      timeoutMs: (START_SECONDS + 10) * 1000,
      ignoreOutput: true,
    });
    if (start.code === 0 || (await becomesReady(deps, dataDir))) return nativeDatabaseUrl(password, port);
    deps.signal?.throwIfAborted();
    if (await probe(port, "127.0.0.1")) throw new Error(`Postgres did not start. Its log is ${deps.logFile}.`);
    // Another program took the port after the check.
    taken.push(port);
  }
}

/**
 * Wait for a server that still starts after `pg_ctl` stopped its own wait: the
 * recovery after a crash can take longer. False when the server ended, or when
 * the app quits.
 */
async function becomesReady(deps: NativePostgresDeps, dataDir: string): Promise<boolean> {
  while (!deps.signal?.aborted) {
    const server = await runningServer(deps, dataDir);
    if (!server) return false;
    if (server.ready) return true;
    await sleep(1000);
  }
  return false;
}

/** Stop the server of this data folder. It never signals another Postgres. */
export async function stopNativePostgres(deps: NativePostgresDeps, stateDir: string): Promise<void> {
  const dataDir = path.join(stateDir, PG_DATA_DIR);
  if (!(await runningServer(deps, dataDir))) return;
  for (const mode of ["fast", "immediate"]) {
    const stop = await run(deps, "pg_ctl", ["stop", "-D", dataDir, "-m", mode, "-w", "-t", String(STOP_SECONDS)], {
      timeoutMs: (STOP_SECONDS + 10) * 1000,
    });
    if (stop.code === 0) return;
    deps.log(`pg_ctl stop -m ${mode} failed: ${lastLine(stop.stderr || stop.stdout)}`);
    // The server can end between the check and the stop, or just after the wait. A new check also keeps a reused pid safe.
    if (!(await runningServer(deps, dataDir))) return;
  }
  throw new Error("Skynet could not stop its Postgres server.");
}

/**
 * The live server of this data folder that `postmaster.pid` names, or null. A
 * crash leaves the file, and the system can give its pid to another program. So
 * the program name and the start time must match. On Linux the folder that the
 * program runs in replaces the start time. When they match, the file is never
 * deleted: a server that loses this file stops without a clean shutdown.
 */
async function runningServer(deps: NativePostgresDeps, dataDir: string): Promise<{ ready: boolean } | null> {
  const file = path.join(dataDir, "postmaster.pid");
  let text: string;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw err;
  }
  // A power loss can leave the file empty, and Postgres then refuses each start.
  if (!text.replace(/\0/g, "").trim()) {
    fs.rmSync(file, { force: true });
    return null;
  }
  const lines = text.split(/\r?\n/);
  const [pidLine, folder = "", startLine = ""] = lines;
  // The single-user mode of `matchPassword` writes its pid as a negative number.
  const singleUser = pidLine.trim().startsWith("-");
  const pid = Math.abs(Number(pidLine));
  const startedAtMs = Number(startLine) * 1000;
  if (!Number.isInteger(pid) || pid <= 1 || !folder || !(startedAtMs > 0)) throw new Error(`Skynet cannot read ${file}.`);
  const info = await deps.processInfo(pid);
  // Postgres itself removes the file of a pid that is gone.
  if (!info) return null;
  const delay = startedAtMs - info.startedAtMs;
  const { folder: cwd } = info;
  const matches =
    cwd === undefined
      ? delay >= -START_TIME_BEFORE_MS && delay <= START_TIME_AFTER_MS
      : cwd !== null && (sameFolder(cwd, dataDir) || sameFolder(folder, cwd));
  if (!/^postgres(\.exe)?$/i.test(info.name) || !matches) {
    // Postgres would take the other program for its own old server and refuse to start.
    deps.log(`postmaster.pid names pid ${pid}, which is not this app's Postgres; removing the old file`);
    fs.rmSync(file, { force: true });
    return null;
  }
  // For example, this folder is a copy of the folder that the server uses.
  if (!sameFolder(folder, dataDir)) throw new Error(`A Postgres server of another folder uses the files of ${dataDir}. Skynet did not change them.`);
  // `pg_ctl stop` cannot stop this mode. It ends by itself when its input ends.
  if (singleUser) throw new Error("The Skynet database is still busy. Wait a minute, then open Skynet again.");
  return { ready: lines[7]?.trim() === "ready" };
}

/** True when `postmaster.pid` can mean this data folder with the text `written`. */
function sameFolder(written: string, dataDir: string): boolean {
  const real = (dir: string) => {
    let full = path.resolve(dir);
    try {
      // Also gives the long form of a short Windows name (`GILADM~1`).
      full = fs.realpathSync.native(full);
    } catch {
      // The folder is gone; compare the names.
    }
    return isWindows() ? full.toLowerCase() : full;
  };
  if (real(written) === real(dataDir)) return true;
  // Postgres writes the path in the code page of the Windows system, so only its ASCII part is certain.
  const slashes = (dir: string) => dir.replaceAll("\\", "/");
  return [path.resolve(dataDir), real(dataDir)].some((dir) => {
    if (!/[^\x00-\x7f]/.test(dir)) return false;
    const pattern = slashes(dir).replace(/[.*+?^${}()|[\]]/g, "\\$&").replace(/[^\x00-\x7f]+/g, ".+");
    return new RegExp(`^${pattern}$`, "i").test(slashes(written));
  });
}

function hasFiles(dir: string): boolean {
  try {
    return fs.readdirSync(dir).length > 0;
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw err;
  }
}

function checkMajor(dataDir: string): void {
  let major: string;
  try {
    major = fs.readFileSync(path.join(dataDir, "PG_VERSION"), "utf8").trim();
  } catch {
    throw new Error(`The folder ${dataDir} is not a complete Postgres database. Skynet did not change it.`);
  }
  if (major !== PG_MAJOR) {
    throw new Error(
      `Your database in ${dataDir} is from Postgres ${major}, and this version of Skynet uses Postgres ${PG_MAJOR}. Skynet did not change it. Install the Skynet version that you used before.`,
    );
  }
}

async function createCluster(deps: NativePostgresDeps, stateDir: string, password: string): Promise<void> {
  const fresh = path.join(stateDir, PG_NEW_DIR);
  const passwordFile = path.join(stateDir, PG_PASSWORD_FILE);
  fs.mkdirSync(stateDir, { recursive: true, mode: 0o700 });
  fs.rmSync(fresh, { recursive: true, force: true, maxRetries: 5 });
  fs.rmSync(passwordFile, { force: true });
  try {
    // `initdb` reads the password from a file, so the process list never shows it.
    fs.writeFileSync(passwordFile, `${password}\n`, { flag: "wx", mode: 0o600 });
    const initdb = (...locale: string[]) =>
      run(
        deps,
        "initdb",
        ["-D", fresh, "-U", PG_USER, `--pwfile=${passwordFile}`, "--auth=scram-sha-256", "--encoding=UTF8", "--locale=C", ...locale],
        { timeoutMs: 5 * 60_000, signal: deps.signal },
        // The check below needs the message in English.
        { LC_ALL: "C" },
      );
    // ICU sorts text of every language. With only the C locale, Postgres sorts by byte.
    let init = await initdb("--locale-provider=icu", "--icu-locale=und");
    if (init.code !== 0 && /ICU is not supported in this build/.test(init.stderr)) {
      deps.log("this Postgres has no ICU; the database uses the C locale");
      fs.rmSync(fresh, { recursive: true, force: true, maxRetries: 5 });
      init = await initdb();
    }
    deps.signal?.throwIfAborted();
    if (init.code !== 0) throw new Error(`Skynet could not create its database: ${lastLine(init.stderr || init.stdout)}`);
  } finally {
    fs.rmSync(passwordFile, { force: true });
  }
  checkMajor(fresh);
  const dataDir = path.join(stateDir, PG_DATA_DIR);
  // An empty folder here blocks the rename on Windows.
  if (fs.existsSync(dataDir)) fs.rmdirSync(dataDir);
  await renameFolder(fresh, dataDir);
  fs.writeFileSync(path.join(stateDir, PG_PASSWORD_MARK), passwordMark(password), { mode: 0o600 });
}

/** A virus scanner can hold new files open for a moment, and Windows then refuses the rename. */
async function renameFolder(from: string, to: string): Promise<void> {
  for (let tries = 1; ; tries++) {
    try {
      fs.renameSync(from, to);
      return;
    } catch (err) {
      if (tries === 20 || !["EPERM", "EACCES", "EBUSY"].includes((err as NodeJS.ErrnoException).code ?? "")) throw err;
      await sleep(250);
    }
  }
}

const passwordMark = (password: string) => createHash("sha256").update(password).digest("hex");

/**
 * Give an existing cluster the current password. The secrets file can be lost
 * and made again, and the user's data must stay usable (secrets.ts). Only the
 * SCRAM verifier goes to the server, through standard input.
 */
async function matchPassword(deps: NativePostgresDeps, stateDir: string, password: string): Promise<void> {
  const markFile = path.join(stateDir, PG_PASSWORD_MARK);
  const mark = passwordMark(password);
  if (fs.existsSync(markFile) && fs.readFileSync(markFile, "utf8") === mark) return;
  deps.log("the Postgres password changed; setting the new one");
  const res = await run(deps, "postgres", ["--single", "-D", path.join(stateDir, PG_DATA_DIR), PG_DB], {
    timeoutMs: START_SECONDS * 1000,
    input: `ALTER ROLE ${PG_USER} PASSWORD '${scramVerifier(password)}'\n`,
  });
  // This mode ends with code 0 also after a failed statement.
  if (res.code !== 0 || /\b(ERROR|FATAL|PANIC):/.test(res.stderr)) {
    throw new Error("Skynet could not set the new password of its database. If you run Skynet as administrator, open it as a normal user.");
  }
  fs.writeFileSync(markFile, mark, { mode: 0o600 });
}

/** The form that Postgres stores for a SCRAM-SHA-256 password (RFC 5803). */
export function scramVerifier(password: string, salt: Buffer = randomBytes(16)): string {
  const iterations = 4096;
  const salted = pbkdf2Sync(password, salt, iterations, 32, "sha256");
  const hmac = (text: string) => createHmac("sha256", salted).update(text).digest();
  const stored = createHash("sha256").update(hmac("Client Key")).digest("base64");
  return `SCRAM-SHA-256$${iterations}:${salt.toString("base64")}$${stored}:${hmac("Server Key").toString("base64")}`;
}

function run(deps: NativePostgresDeps, program: string, args: string[], opts: Omit<RunOptions, "env">, extraEnv: Record<string, string> = {}) {
  const file = path.join(deps.binDir, executableName(program));
  // A PGPORT or PGOPTIONS of the user's own Postgres must not change this server.
  const env = Object.fromEntries(Object.entries(deps.env).filter(([name]) => !/^PG/i.test(name)));
  return deps.run(file, args, { ...opts, env: { ...env, ...extraEnv } });
}

function lastLine(text: string): string {
  return text.trim().split(/\r?\n/).filter(Boolean).pop() ?? "unknown error";
}

/** The real `NativePostgresDeps.run`. */
export function runPostgresProgram(file: string, args: string[], opts: RunOptions): Promise<RunResult> {
  return new Promise((resolve) => {
    let stdout = "";
    let stderr = "";
    const output = opts.ignoreOutput ? "ignore" : "pipe";
    const child = spawn(file, args, {
      ...startOptions(),
      env: opts.env,
      stdio: [opts.input === undefined ? "ignore" : "pipe", output, output],
    });
    const end = () => {
      if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
      // Never the tree of `pg_ctl start`: the server is its child and must live on.
      if (opts.ignoreOutput) return void child.kill("SIGKILL");
      try {
        // On Windows `initdb` does its work in a second `initdb`, which also holds the output pipes.
        killTree(child.pid, "SIGKILL");
      } catch {
        child.kill("SIGKILL");
      }
    };
    const timer = setTimeout(end, opts.timeoutMs);
    const finish = (code: number) => {
      clearTimeout(timer);
      opts.signal?.removeEventListener("abort", end);
      resolve({ code, stdout, stderr });
    };
    opts.signal?.addEventListener("abort", end);
    if (opts.signal?.aborted) end();
    child.stdout?.setEncoding("utf8").on("data", (text: string) => (stdout += text));
    child.stderr?.setEncoding("utf8").on("data", (text: string) => (stderr += text));
    child.on("error", (err) => {
      stderr += err.message;
      finish(127);
    });
    child.on(opts.ignoreOutput ? "exit" : "close", (code) => finish(code ?? 1));
    // The program can end before it reads its input; the exit code tells that.
    child.stdin?.on("error", () => undefined);
    child.stdin?.end(opts.input);
  });
}

/** `NativePostgresDeps.processInfo` on Windows. */
export async function windowsProcessInfo(pid: number): Promise<ProcessInfo | null> {
  // Get-Process cannot read the start time of another account's process, for example of a Postgres service.
  // A postgres.exe with no start time must stay an error: it can be our server.
  const script = `$ErrorActionPreference = 'Stop'
$p = Get-CimInstance Win32_Process -Filter 'ProcessId=${pid}'
if (-not $p) { 'none' } elseif (-not $p.CreationDate -and $p.Name -ne 'postgres.exe') { "0 $($p.Name)" } else { "$($p.CreationDate.ToUniversalTime().Ticks) $($p.Name)" }`;
  const answer = await new Promise<string>((resolve, reject) => {
    execFile(
      systemProgram("WindowsPowerShell", "v1.0", "powershell.exe"),
      ["-NoProfile", "-NonInteractive", "-Command", script],
      { encoding: "utf8", timeout: 30_000, windowsHide: true },
      (err, stdout) => (err ? reject(new Error(`Windows gave no information about process ${pid}.`)) : resolve(stdout)),
    );
  });
  return parseProcessInfo(answer);
}

/** `NativePostgresDeps.processInfo` on Linux. `proc` and `user` have other values only in tests. */
export async function linuxProcessInfo(pid: number, proc = "/proc", user = process.getuid?.()): Promise<ProcessInfo | null> {
  // ESRCH: the process ended between the open and the read.
  const gone = (err: unknown) => ["ENOENT", "ESRCH"].includes((err as NodeJS.ErrnoException).code ?? "");
  let stat: string;
  try {
    stat = fs.readFileSync(path.join(proc, String(pid), "stat"), "utf8");
  } catch (err) {
    if (gone(err)) return null;
    throw err;
  }
  // The name can hold spaces and brackets, so the other fields count from the last bracket.
  const end = stat.lastIndexOf(")");
  const name = stat.slice(stat.indexOf("(") + 1, end);
  const ticks = Number(stat.slice(end + 2).split(" ")[19]);
  const boot = Number(/^btime (\d+)$/m.exec(fs.readFileSync(path.join(proc, "stat"), "utf8"))?.[1]);
  if (end < 0 || !Number.isFinite(ticks) || !(boot > 0)) throw new Error("Linux gave unclear information about a process.");
  // Linux gives every program the value of 100 ticks in a second.
  const info = { startedAtMs: boot * 1000 + ticks * 10, name };
  if (name !== "postgres") return info;
  // A step of the system clock moves `btime`, so the start time cannot show whose server this is.
  try {
    const owner = /^Uid:\s+\d+\s+(\d+)/m.exec(fs.readFileSync(path.join(proc, String(pid), "status"), "utf8"))?.[1];
    if (owner === undefined || user === undefined) throw new Error("Linux gave unclear information about a process.");
    // Postgres runs only as the owner of its data folder, and Linux hides the folder of another user's program.
    return { ...info, folder: Number(owner) === user ? fs.readlinkSync(path.join(proc, String(pid), "cwd")) : null };
  } catch (err) {
    if (gone(err)) return null;
    throw err;
  }
}

/** Read "none", or the start time in .NET ticks and the program name. */
export function parseProcessInfo(answer: string): ProcessInfo | null {
  const text = answer.trim();
  if (text === "none") return null;
  const match = /^(\d+) (\S.*)$/.exec(text);
  if (!match) throw new Error("Windows gave unclear information about a process.");
  // A tick is 100 ns, and .NET counts from the year 1.
  return { startedAtMs: Number((BigInt(match[1]) - 621355968000000000n) / 10000n), name: match[2] };
}
