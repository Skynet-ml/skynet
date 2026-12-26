import { createHash, createHmac, pbkdf2Sync, randomBytes } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { canBind, findFreePort, POSTGRES_PORT_RANGE, type PortProbe } from "./ports";

/**
 * Windows has no Apple container runtime, and the app must open without Docker.
 * There the installer includes the Postgres programs, and the app runs its own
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

const START_SECONDS = 120;
const STOP_SECONDS = 30;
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
}

export interface NativePostgresDeps {
  /** The folder with `initdb`, `pg_ctl` and `postgres`. */
  binDir: string;
  env: Record<string, string>;
  /** The server's own log file. */
  logFile: string;
  /** Run a program to its end. It gives the exit code and does not throw. */
  run(file: string, args: string[], opts: RunOptions): Promise<{ code: number; stdout: string; stderr: string }>;
  /**
   * The program name and start time of a live process, or null when no process
   * has this pid. It must throw when the system gives no clear answer.
   */
  processInfo(pid: number): Promise<{ name: string; startedAtMs: number } | null>;
  log(line: string): void;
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
    const port = await findFreePort(POSTGRES_PORT_RANGE, { taken, probe });
    // The command line wins over each config file, so no file can open the server to the network.
    const options = `-p ${port} -c listen_addresses=127.0.0.1 -c unix_socket_directories=`;
    const start = await run(deps, "pg_ctl", ["start", "-D", dataDir, "-l", deps.logFile, "-w", "-t", String(START_SECONDS), "-o", options], {
      timeoutMs: (START_SECONDS + 10) * 1000,
      ignoreOutput: true,
    });
    if (start.code === 0) return nativeDatabaseUrl(password, port);
    // `pg_ctl` can stop waiting for a server that still starts.
    await stopNativePostgres(deps, stateDir);
    if (await probe(port, "127.0.0.1")) throw new Error(`Postgres did not start. Its log is ${deps.logFile}.`);
    // Another program took the port after the check.
    taken.push(port);
  }
}

/** Stop the server of this data folder. It never signals another Postgres. */
export async function stopNativePostgres(deps: NativePostgresDeps, stateDir: string): Promise<void> {
  const dataDir = path.join(stateDir, PG_DATA_DIR);
  if (!(await ownsRunningServer(deps, dataDir))) return;
  for (const mode of ["fast", "immediate"]) {
    const stop = await run(deps, "pg_ctl", ["stop", "-D", dataDir, "-m", mode, "-w", "-t", String(STOP_SECONDS)], {
      timeoutMs: (STOP_SECONDS + 10) * 1000,
    });
    if (stop.code === 0) return;
    deps.log(`pg_ctl stop -m ${mode} failed: ${lastLine(stop.stderr || stop.stdout)}`);
    // The server can end between the check and the stop, or just after the wait. A new check also keeps a reused pid safe.
    if (!(await ownsRunningServer(deps, dataDir))) return;
  }
  throw new Error("Skynet could not stop its Postgres server.");
}

/**
 * True when `postmaster.pid` names a live server of this data folder. A crash
 * leaves the file, and the system can give its pid to another program. So the
 * folder, the program name and the start time must all match.
 */
async function ownsRunningServer(deps: NativePostgresDeps, dataDir: string): Promise<boolean> {
  const file = path.join(dataDir, "postmaster.pid");
  let text: string;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw err;
  }
  // A power loss can leave the file empty, and Postgres then refuses each start.
  if (!text.replace(/\0/g, "").trim()) {
    fs.rmSync(file, { force: true });
    return false;
  }
  const [pidLine, folder = "", startLine = ""] = text.split(/\r?\n/);
  const pid = Number(pidLine);
  const startedAtMs = Number(startLine) * 1000;
  if (!Number.isInteger(pid) || pid <= 1 || !folder || !(startedAtMs > 0)) throw new Error(`Skynet cannot read ${file}.`);
  const info = await deps.processInfo(pid);
  // Postgres itself removes the file of a pid that is gone.
  if (!info) return false;
  const delay = startedAtMs - info.startedAtMs;
  const ours =
    sameFolder(folder, dataDir) &&
    /^postgres(\.exe)?$/i.test(info.name) &&
    delay >= -START_TIME_BEFORE_MS &&
    delay <= START_TIME_AFTER_MS;
  if (!ours) {
    // Postgres would take the other program for its own old server and refuse to start.
    deps.log(`postmaster.pid names pid ${pid}, which is not this app's Postgres; removing the old file`);
    fs.rmSync(file, { force: true });
  }
  return ours;
}

function sameFolder(a: string, b: string): boolean {
  const real = (dir: string) => {
    let full = path.resolve(dir);
    try {
      // Also gives the long form of a short Windows name (`GILADM~1`).
      full = fs.realpathSync.native(full);
    } catch {
      // The folder is gone; compare the names.
    }
    return process.platform === "win32" ? full.toLowerCase() : full;
  };
  return real(a) === real(b);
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
    const init = await run(
      deps,
      "initdb",
      ["-D", fresh, "-U", PG_USER, `--pwfile=${passwordFile}`, "--auth=scram-sha-256", "--encoding=UTF8", "--locale=C"],
      { timeoutMs: 5 * 60_000 },
    );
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
      await new Promise((r) => setTimeout(r, 250));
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

function run(deps: NativePostgresDeps, program: string, args: string[], opts: Omit<RunOptions, "env">) {
  const file = path.join(deps.binDir, process.platform === "win32" ? `${program}.exe` : program);
  // A PGPORT or PGOPTIONS of the user's own Postgres must not change this server.
  const env = Object.fromEntries(Object.entries(deps.env).filter(([name]) => !/^PG/i.test(name)));
  return deps.run(file, args, { ...opts, env });
}

function lastLine(text: string): string {
  return text.trim().split(/\r?\n/).filter(Boolean).pop() ?? "unknown error";
}
