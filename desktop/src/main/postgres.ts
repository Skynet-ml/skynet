import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type { DockerStatus } from "./cli-detect";
import { deleteVolume, lastLine, stopContainer, volumeExists, type RuntimeCtx } from "./container-runtime";
import { LEGACY_SECRETS_FILE, SECRETS_FILE } from "./secrets";
import { runCommand, waitFor } from "./supervisor";

const PG_CONTAINER = "skynet-local-postgres";
const PG_IMAGE = "pgvector/pgvector:pg16";
export const PG_VOLUME = "skynet-local-pgdata";
/** A new ext4 volume holds lost+found, and initdb refuses a non-empty directory, so the data lives one level down. */
export const PGDATA = "/var/lib/postgresql/data/pgdata";

/** "-staging" in the Skynet Staging app, so it never stops or reads the production app's Postgres (SKY-1303). */
let nameSuffix = "";
let PG_DB = "skynet";

/** Use the Postgres container and volume names of the staging app or of the production app. A named development copy gets its own names, also for the database. */
export function usePostgresNames(staging: boolean, devName?: string): void {
  nameSuffix = devName ? `-${devName}` : staging ? "-staging" : "";
  PG_DB = devName ? `skynet_${devName}` : "skynet";
}

/** The Postgres container in the container system. */
export function pgContainer(): string {
  return `${PG_CONTAINER}${nameSuffix}`;
}

/**
 * The Postgres volume: PG_VOLUME (with the staging suffix), or SKYNET_DESKTOP_PG_VOLUME for test runs
 * that must not touch the real data. Only a plain volume name is accepted,
 * because a path would make `run -v` bind-mount a host folder.
 */
export function pgVolume(env: NodeJS.ProcessEnv = process.env): string {
  const name = env.SKYNET_DESKTOP_PG_VOLUME || `${PG_VOLUME}${nameSuffix}`;
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(name)) throw new Error(`SKYNET_DESKTOP_PG_VOLUME is not a Docker volume name: ${name}`);
  return name;
}
const PG_USER = "skynet";

/** The Postgres socket that `--publish-socket` makes on the host, in socketDir. */
const PG_SOCKET = ".s.PGSQL.5432";
/** The image's socket. /var/run is a symlink to /run, and the socket relay does not follow it. */
const PG_VM_SOCKET = `/run/postgresql/${PG_SOCKET}`;

/** The longest Unix socket path that macOS accepts, in bytes (sun_path is 104 bytes with the NUL). */
const MAX_SOCKET_PATH = 103;

/** A folder that fits the socket limit, stays intact in the URL query (SQLAlchemy reads "+" as a space and "%" as an escape), and has no ":", which splits the --publish-socket value. */
function usableSocketDir(dir: string): boolean {
  return Buffer.byteLength(path.join(dir, PG_SOCKET)) <= MAX_SOCKET_PATH && !/[%+&#:]/.test(dir);
}

/**
 * The folder for the published socket. It is dataDir/pg when that is usable.
 * Otherwise it is ~/.skynet-pg-<hash of dataDir>: short, stable for one dataDir,
 * and out of $TMPDIR, which macOS cleans of files older than 3 days.
 * The caller makes the folder 0700, because the image trusts its local socket.
 * The folder is absolute: libpq reads a host that does not start with "/" as a TCP host name.
 */
export function pgSocketDir(dataDir: string, home: string = os.homedir()): string {
  const absDataDir = path.resolve(dataDir);
  const dir = path.join(absDataDir, "pg");
  if (usableSocketDir(dir)) return dir;
  const hash = crypto.createHash("sha256").update(absDataDir).digest("hex").slice(0, 8);
  const fallback = path.join(home, `.skynet-pg-${hash}`);
  if (usableSocketDir(fallback)) return fallback;
  throw new Error(`No usable Postgres socket folder: ${dir} and ${fallback} are too long for a Unix socket or contain %, +, &, # or :.`);
}

/**
 * The URL of the published socket. The host is not percent-encoded:
 * Alembic's set_main_option rejects "%", pgSocketDir refuses the characters
 * that the query parser changes, and SQLAlchemy and libpq read a raw path with spaces.
 */
export function databaseUrl(password: string, socketDir: string): string {
  return `postgresql://${PG_USER}:${encodeURIComponent(password)}@/${PG_DB}?host=${socketDir}`;
}

/**
 * Start the Postgres VM, published as a Unix socket in socketDir (SKY-1135).
 * A published TCP port fails with "No route to host" when macOS Local
 * Network privacy blocks the runtime's port forwarder. The socket relay uses
 * vsock, which that setting does not block. The image trusts its local
 * socket, so socketDir must be private (0700). A leftover VM from a crashed
 * session is deleted first; the data lives in the named volume, so deleting
 * the VM loses nothing. POSTGRES_PASSWORD only takes effect when the volume is
 * empty, which is why the password step below runs on every start.
 */
export async function startPostgres(ctx: RuntimeCtx, socketDir: string, password: string): Promise<void> {
  await runCommand(ctx.bin, ["delete", "--force", pgContainer()], { env: ctx.env, timeoutMs: 60_000 });
  const socket = path.join(socketDir, PG_SOCKET);
  fs.rmSync(socket, { force: true });
  const run = await runCommand(
    ctx.bin,
    [
      "run",
      "-d",
      "--rm",
      "--name",
      pgContainer(),
      "--publish-socket",
      `${socket}:${PG_VM_SOCKET}`,
      "-v",
      `${pgVolume()}:/var/lib/postgresql/data`,
      "-e",
      `PGDATA=${PGDATA}`,
      "-e",
      `POSTGRES_DB=${PG_DB}`,
      "-e",
      `POSTGRES_USER=${PG_USER}`,
      "-e",
      "POSTGRES_PASSWORD",
      PG_IMAGE,
    ],
    // The password goes through the environment, not argv, so `ps` never shows it.
    { env: { ...ctx.env, POSTGRES_PASSWORD: password }, timeoutMs: 10 * 60_000 },
  );
  if (run.code !== 0) throw new Error(`container run ${PG_IMAGE} failed: ${lastLine(run.stderr || run.stdout)}`);
  await waitFor(
    "Postgres",
    async () => {
      const res = await runCommand(ctx.bin, ["exec", pgContainer(), "pg_isready", "-U", PG_USER, "-d", PG_DB], {
        env: ctx.env,
        timeoutMs: 10_000,
      });
      return res.code === 0;
    },
    { timeoutMs: 120_000, intervalMs: 1_000 },
  );
  // pg_isready can pass on the entrypoint's short-lived init server, so the
  // password step retries until it reaches the real server.
  let lastError = "";
  try {
    await waitFor(
      "The Postgres password",
      async () => {
        const res = await runCommand(ctx.bin, setPasswordArgs(), {
          env: { ...ctx.env, [PG_PASSWORD_VAR]: password },
          timeoutMs: 15_000,
        });
        if (res.code !== 0) lastError = lastLine(res.stderr || res.stdout);
        return res.code === 0;
      },
      { timeoutMs: 60_000, intervalMs: 1_000 },
    );
  } catch (err) {
    throw new Error(`${(err as Error).message}: ${lastError || "unknown error"}`);
  }
}

export const PG_PASSWORD_VAR = "SKYNET_PG_PASSWORD";

/**
 * `container` args that set the role password to the value of PG_PASSWORD_VAR.
 * POSTGRES_PASSWORD acts only on an empty volume, so this step makes the
 * volume match secrets.json on every start, also after new secrets replace
 * lost or legacy ones. psql connects over the VM's Unix socket, which the
 * image trusts, so the old password is not needed. The password stays out of
 * argv: `exec -e NAME` copies it from the CLI's environment, and psql reads
 * it with \getenv and quotes it with :'pw'.
 */
export function setPasswordArgs(): string[] {
  const script = `printf '%s\\n' '\\getenv pw ${PG_PASSWORD_VAR}' "ALTER ROLE CURRENT_USER PASSWORD :'pw';" | psql -X -q -v ON_ERROR_STOP=1 -U ${PG_USER} -d ${PG_DB}`;
  return ["exec", "-e", PG_PASSWORD_VAR, pgContainer(), "sh", "-c", script];
}

export async function stopPostgres(ctx: RuntimeCtx): Promise<void> {
  await stopContainer(ctx, pgContainer());
}

// ---------------------------------------------------------------------------
// One-time copy of the database from the Docker volume of earlier versions.

export interface DockerCtx {
  docker: string;
  env: Record<string, string>;
}

const MIGRATE_CONTAINER = "skynet-migrate-postgres";
const DUMP_NAME = "skynet.dump";
/** Written only after the copy finished or was settled, so a copy that stopped half way runs again. */
export const MIGRATE_DONE_FILE = "docker-migrate-done";
/** Holds the notice the user saw last, so each notice shows once. */
export const MIGRATE_WARNED_FILE = "docker-migrate-warned";
/** Written before an empty start after a notice: from then on the volume can hold data that exists nowhere else. */
export const EMPTY_START_FILE = "docker-migrate-empty-start";
/** Under the data folder. A replace saves the current database here first. */
export const BACKUP_DIR = "backups";
/**
 * Holds the backup path while a replace has no current database: written
 * before the volume is deleted, removed after the copy is settled or the
 * backup is back. A launch that finds it puts the backup back first.
 */
export const REPLACE_PENDING_FILE = "docker-migrate-replace-pending";
const BACKUP_NAME = "skynet-backup.dump";

export type MigrationNotice = "copy_docker_stopped" | "copy_docker_missing" | "copy_ask" | "copy_failed";
/** The answer to the copy_ask screen ("keep" or "replace") or to the copy_failed screen ("empty"). */
export type CopyChoice = "keep" | "replace" | "empty";

const NOTICES: Record<MigrationNotice, string> = {
  copy_docker_stopped:
    "Your earlier database is in Docker, and Docker is stopped. Start Docker Desktop and try again to copy it. Or try again with Docker stopped to start empty; a later launch with Docker running asks whether to replace that database with the earlier data.",
  copy_docker_missing:
    "Your earlier database is in Docker, and Docker is not installed. Try again to start empty. A later launch with Docker running asks whether to replace that database with the earlier data.",
  copy_ask:
    "Docker holds your earlier database, and Skynet now has a database of its own. Keep the current database, or replace it with the earlier data after a backup.",
  copy_failed: "Skynet could not copy your earlier database from Docker.",
};

let shuttingDown = false;

/** Set by the quit path: from then on no recovery step starts a VM or deletes a volume. The next launch recovers. */
export function setShuttingDown(value: boolean): void {
  shuttingDown = value;
}

/**
 * Stop a recovery step while the app quits.
 *
 * Raises:
 *   Error: When the quit path started.
 */
function haltOnQuit(): void {
  if (shuttingDown) throw new Error("Skynet is quitting; the next launch finishes the database recovery");
}

/**
 * The answer to the copy_ask or copy_failed screen, good for one try. It is
 * accepted only while its screen shows, and each try takes it, so a later
 * try asks again.
 */
export class OneTryChoice {
  private value: CopyChoice | null = null;

  /**
   * Store the answer when its screen shows and no try runs: "keep" or
   * "replace" on copy_ask, "empty" on copy_failed.
   *
   * Args:
   *   kind: The onboarding screen that shows now.
   *   busy: True while a try runs. That try took its answer already, so a
   *     stored answer would wait for a later try.
   *   choice: The answer from the renderer.
   *
   * Returns:
   *   True when the answer is stored.
   */
  offer(kind: string, busy: boolean, choice: unknown): boolean {
    const fits = kind === "copy_ask" ? choice === "keep" || choice === "replace" : kind === "copy_failed" && choice === "empty";
    if (busy || !fits) return false;
    this.value = choice as CopyChoice;
    return true;
  }

  /** Return the stored answer, or null, and clear it. */
  take(): CopyChoice | null {
    const value = this.value;
    this.value = null;
    return value;
  }
}

/** A copy notice or question; onboarding shows the screen of the same kind. */
export class MigrationNoticeError extends Error {
  /**
   * Make the notice.
   *
   * Args:
   *   kind: The onboarding screen to show.
   *   detail: The cause, shown in place of the notice text. The screen title
   *     already says what failed.
   */
  constructor(
    readonly kind: MigrationNotice,
    detail?: string,
  ) {
    super(detail || NOTICES[kind]);
  }
}

/** Flush a folder's entries to disk, so a new or renamed file in it survives a power loss. */
function syncDir(dir: string): void {
  const fd = fs.openSync(dir, "r");
  try {
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
}

/**
 * Write a marker file and flush it to disk, so a power loss cannot undo it.
 * The text goes to a temporary file that is renamed into place, so a power
 * loss never leaves a marker that exists but is empty.
 */
function writeMarker(file: string, text: string): void {
  const temp = `${file}.tmp`;
  const fd = fs.openSync(temp, "w", 0o600);
  try {
    fs.writeSync(fd, text);
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
  fs.renameSync(temp, file);
  syncDir(path.dirname(file));
}

/**
 * Settle the copy for a first install. No secrets in the data folder means
 * no earlier (Docker) build ran here, so there is nothing to copy. Call it
 * once at launch, before the secrets step: a later step that fails cannot
 * then turn a first install into an earlier one.
 */
export function settleFirstInstall(dataDir: string): void {
  const done = path.join(dataDir, MIGRATE_DONE_FILE);
  if (fs.existsSync(done)) return;
  if ([SECRETS_FILE, LEGACY_SECRETS_FILE].some((name) => fs.existsSync(path.join(dataDir, name)))) return;
  writeMarker(done, new Date().toISOString());
}

/**
 * Whether the Docker volume of earlier builds exists. Only Docker's explicit
 * "no such volume" answer means no old data; any other failure (a daemon
 * that still starts, a wrong context, a timeout) throws, so the copy stays open.
 */
async function dockerHasOldData(docker: DockerCtx): Promise<boolean> {
  const res = await runCommand(docker.docker, ["volume", "inspect", PG_VOLUME], { env: docker.env, timeoutMs: 30_000 });
  if (res.code === 0) return true;
  const out = res.stderr || res.stdout;
  if (/no such volume/i.test(out)) return false;
  throw new Error(`Skynet could not check Docker for your earlier database. Try again when Docker is ready: ${lastLine(out) || `exit ${res.code}`}`);
}

/**
 * Dump the old database from the Docker volume to `<dumpDir>/skynet.dump` and
 * return the path. The caller checks first that the volume exists. The old
 * app's Postgres container is stopped first, so two servers never share the data.
 */
async function dumpFromDocker(docker: DockerCtx, dumpDir: string): Promise<string> {
  await runCommand(docker.docker, ["stop", PG_CONTAINER], { env: docker.env, timeoutMs: 60_000 });
  await runCommand(docker.docker, ["rm", "-f", MIGRATE_CONTAINER], { env: docker.env, timeoutMs: 30_000 });
  const run = await runCommand(
    docker.docker,
    ["run", "-d", "--rm", "--name", MIGRATE_CONTAINER, "-v", `${PG_VOLUME}:/var/lib/postgresql/data`, PG_IMAGE],
    { env: docker.env, timeoutMs: 10 * 60_000 },
  );
  if (run.code !== 0) throw new Error(`docker run for the database copy failed: ${lastLine(run.stderr || run.stdout)}`);
  try {
    await waitFor(
      "The old Postgres",
      async () => {
        const res = await runCommand(docker.docker, ["exec", MIGRATE_CONTAINER, "pg_isready", "-U", PG_USER, "-d", PG_DB], {
          env: docker.env,
          timeoutMs: 10_000,
        });
        return res.code === 0;
      },
      { timeoutMs: 90_000, intervalMs: 1_000 },
    );
    const dump = await runCommand(
      docker.docker,
      ["exec", MIGRATE_CONTAINER, "pg_dump", "-U", PG_USER, "-d", PG_DB, "-Fc", "-f", `/tmp/${DUMP_NAME}`],
      { env: docker.env, timeoutMs: 30 * 60_000 },
    );
    if (dump.code !== 0) throw new Error(`pg_dump of the old database failed: ${lastLine(dump.stderr || dump.stdout)}`);
    fs.mkdirSync(dumpDir, { recursive: true, mode: 0o700 });
    const file = path.join(dumpDir, DUMP_NAME);
    fs.rmSync(file, { force: true });
    const copy = await runCommand(docker.docker, ["cp", `${MIGRATE_CONTAINER}:/tmp/${DUMP_NAME}`, file], {
      env: docker.env,
      timeoutMs: 30 * 60_000,
    });
    if (copy.code !== 0) throw new Error(`docker cp of the database dump failed: ${lastLine(copy.stderr || copy.stdout)}`);
    return file;
  } finally {
    await runCommand(docker.docker, ["stop", MIGRATE_CONTAINER], { env: docker.env, timeoutMs: 60_000 });
  }
}

/** Restore a dump into the running Postgres VM. */
async function restoreDump(ctx: RuntimeCtx, dumpFile: string): Promise<void> {
  const copy = await runCommand(ctx.bin, ["copy", dumpFile, `${pgContainer()}:/tmp/${DUMP_NAME}`], {
    env: ctx.env,
    timeoutMs: 30 * 60_000,
  });
  if (copy.code !== 0) throw new Error(`container copy of the database dump failed: ${lastLine(copy.stderr || copy.stdout)}`);
  const restore = await runCommand(
    ctx.bin,
    [
      "exec",
      pgContainer(),
      "pg_restore",
      "--no-owner",
      "--clean",
      "--if-exists",
      "--exit-on-error",
      "--single-transaction",
      "-U",
      PG_USER,
      "-d",
      PG_DB,
      `/tmp/${DUMP_NAME}`,
    ],
    { env: ctx.env, timeoutMs: 30 * 60_000 },
  );
  if (restore.code !== 0) throw new Error(`pg_restore of the old database failed: ${lastLine(restore.stderr || restore.stdout)}`);
  await runCommand(ctx.bin, ["exec", pgContainer(), "rm", "-f", `/tmp/${DUMP_NAME}`], { env: ctx.env, timeoutMs: 30_000 });
}

/** Dump the running Postgres VM's database to `file` (mode 0600). */
async function backupDatabase(ctx: RuntimeCtx, file: string): Promise<void> {
  const dump = await runCommand(ctx.bin, ["exec", pgContainer(), "pg_dump", "-U", PG_USER, "-d", PG_DB, "-Fc", "-f", `/tmp/${BACKUP_NAME}`], {
    env: ctx.env,
    timeoutMs: 30 * 60_000,
  });
  if (dump.code !== 0) throw new Error(`pg_dump of the current database failed: ${lastLine(dump.stderr || dump.stdout)}`);
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const copy = await runCommand(ctx.bin, ["copy", `${pgContainer()}:/tmp/${BACKUP_NAME}`, file], { env: ctx.env, timeoutMs: 30 * 60_000 });
  if (copy.code !== 0 || !fs.existsSync(file)) throw new Error(`container copy of the backup failed: ${lastLine(copy.stderr || copy.stdout)}`);
  fs.chmodSync(file, 0o600);
  // The volume is deleted next, so the backup must be on disk, not only in the page cache.
  const fd = fs.openSync(file, "r");
  try {
    fs.fsyncSync(fd);
    if (fs.fstatSync(fd).size === 0) throw new Error(`the backup at ${file} is empty`);
  } finally {
    fs.closeSync(fd);
  }
  syncDir(path.dirname(file));
  await runCommand(ctx.bin, ["exec", pgContainer(), "rm", "-f", `/tmp/${BACKUP_NAME}`], { env: ctx.env, timeoutMs: 30_000 });
}

/** Delete the Postgres VM and its volume. Throws when the volume stays. */
async function dropVolume(ctx: RuntimeCtx, volume: string): Promise<void> {
  await runCommand(ctx.bin, ["delete", "--force", pgContainer()], { env: ctx.env, timeoutMs: 60_000 });
  await deleteVolume(ctx, volume);
}

/**
 * Copy the Docker data into a new volume. A volume that exists already is
 * from a copy that stopped half way, so it is deleted first. When the
 * restore fails, the new volume is deleted, so the next try copies again.
 */
async function copyIntoNewVolume(ctx: RuntimeCtx, docker: DockerCtx, stateDir: string, socketDir: string, password: string): Promise<void> {
  const volume = pgVolume();
  const dumpDir = path.join(stateDir, "migrate");
  try {
    const dump = await dumpFromDocker(docker, dumpDir);
    if (await volumeExists(ctx, volume)) {
      // After an empty start the volume can hold the user's only copy of new data: ask, never drop it.
      if (fs.existsSync(path.join(stateDir, EMPTY_START_FILE))) throw new MigrationNoticeError("copy_ask");
      await dropVolume(ctx, volume);
    }
    try {
      await startPostgres(ctx, socketDir, password);
      await restoreDump(ctx, dump);
    } catch (err) {
      // On a quit the next launch deletes this volume: it has no done marker and no empty start.
      if (shuttingDown) throw err;
      await stopPostgres(ctx);
      await deleteVolume(ctx, volume).catch(() => undefined);
      throw err;
    }
  } finally {
    fs.rmSync(dumpDir, { recursive: true, force: true });
  }
}

/**
 * Put a backup into a new, empty volume and leave Postgres running on it.
 *
 * Raises:
 *   Error: Before anything is deleted, when the backup is not a file with data.
 */
async function putBackBackup(ctx: RuntimeCtx, socketDir: string, password: string, backup: string): Promise<void> {
  let size = 0;
  try {
    const stat = fs.statSync(backup);
    if (stat.isFile()) size = stat.size;
  } catch {
    // A missing backup has size 0.
  }
  if (!backup || size === 0) throw new Error(`no backup file with data at "${backup}", so Skynet kept the current database`);
  haltOnQuit();
  await stopPostgres(ctx);
  const volume = pgVolume();
  try {
    await deleteVolume(ctx, volume);
  } catch (err) {
    // A restore into a volume that still holds data would mix the two databases.
    if (await volumeExists(ctx, volume)) throw err;
    ctx.log?.(`${(err as Error).message}; the volume is gone, so the put-back goes on`);
  }
  haltOnQuit();
  await startPostgres(ctx, socketDir, password);
  haltOnQuit();
  await restoreDump(ctx, backup);
}

/**
 * Replace the current database with the Docker data. The current database
 * goes to a backup file before anything is deleted. When the restore fails,
 * the backup goes back into a new volume, so the user keeps the current data.
 * The pending marker stays until the caller settles the copy, so a quit or a
 * power loss half way puts the backup back on the next launch.
 */
async function replaceWithCopy(ctx: RuntimeCtx, docker: DockerCtx, stateDir: string, socketDir: string, password: string): Promise<void> {
  const volume = pgVolume();
  const dumpDir = path.join(stateDir, "migrate");
  const pendingFile = path.join(stateDir, REPLACE_PENDING_FILE);
  try {
    const dump = await dumpFromDocker(docker, dumpDir);
    await startPostgres(ctx, socketDir, password);
    const backup = path.join(stateDir, BACKUP_DIR, `before-docker-copy-${new Date().toISOString().replace(/[:.]/g, "-")}.dump`);
    await backupDatabase(ctx, backup);
    writeMarker(pendingFile, backup);
    await dropVolume(ctx, volume);
    try {
      await startPostgres(ctx, socketDir, password);
      await restoreDump(ctx, dump);
    } catch (err) {
      // The pending marker stays, so the next launch puts the backup back.
      if (shuttingDown) throw err;
      const reason = (err as Error).message;
      try {
        await putBackBackup(ctx, socketDir, password, backup);
      } catch (undo) {
        throw new Error(`The copy of the earlier database failed (${reason}), and putting back the current database failed too (${(undo as Error).message}). The backup is at ${backup}.`);
      }
      fs.rmSync(pendingFile, { force: true });
      throw new Error(`The copy of the earlier database failed, so Skynet put back your current database. The backup is at ${backup}. ${reason}`);
    }
  } finally {
    fs.rmSync(dumpDir, { recursive: true, force: true });
  }
}

/**
 * Start Postgres, with the one-time copy from Docker when it applies.
 * `stateDir` holds the markers, the temporary dump and the backups. `choice`
 * is the answer to the copy_ask or copy_failed screen for this try only, or
 * null. A copy from a running Docker that fails gives the copy_failed screen,
 * so the user can start without the old data.
 */
export async function startPostgresWithMigration(
  ctx: RuntimeCtx,
  docker: { status: DockerStatus; env: Record<string, string> },
  stateDir: string,
  socketDir: string,
  password: string,
  choice: CopyChoice | null,
): Promise<void> {
  const doneFile = path.join(stateDir, MIGRATE_DONE_FILE);
  const warnedFile = path.join(stateDir, MIGRATE_WARNED_FILE);
  const emptyFile = path.join(stateDir, EMPTY_START_FILE);
  const pendingFile = path.join(stateDir, REPLACE_PENDING_FILE);
  const settle = () => writeMarker(doneFile, new Date().toISOString());
  // A test volume must never touch the real Docker data.
  if (process.env.SKYNET_DESKTOP_PG_VOLUME) return startPostgres(ctx, socketDir, password);
  if (fs.existsSync(pendingFile)) {
    // With the done marker, the replace finished and only the marker removal was lost.
    if (fs.existsSync(doneFile)) {
      fs.rmSync(pendingFile, { force: true });
    } else {
      const backup = fs.readFileSync(pendingFile, "utf8").trim();
      try {
        await putBackBackup(ctx, socketDir, password, backup);
      } catch (err) {
        const where = backup ? `The backup is at ${backup}.` : `Your backups are in ${path.join(stateDir, BACKUP_DIR)}.`;
        throw new Error(`An earlier replace of the database stopped half way, and putting back the database failed (${(err as Error).message}). ${where}`);
      }
      fs.rmSync(pendingFile, { force: true });
      throw new Error(`An earlier replace of the database stopped half way, so Skynet put back your database from the backup at ${backup}. Try again to continue.`);
    }
  }
  if (fs.existsSync(doneFile)) return startPostgres(ctx, socketDir, password);
  if (choice === "empty") {
    // Without an empty start, a volume is from a copy that stopped half way (see copyIntoNewVolume).
    if (!fs.existsSync(emptyFile) && (await volumeExists(ctx, pgVolume()))) await dropVolume(ctx, pgVolume());
    writeMarker(emptyFile, new Date().toISOString());
    return startPostgres(ctx, socketDir, password);
  }
  if (!docker.status.running || !docker.status.path) {
    // After an empty start the user saw a notice, and the volume can hold new data: start it with no new notice.
    if (fs.existsSync(emptyFile)) return startPostgres(ctx, socketDir, password);
    const notice: MigrationNotice = docker.status.path ? "copy_docker_stopped" : "copy_docker_missing";
    let warned: string | null = null;
    try {
      warned = fs.readFileSync(warnedFile, "utf8").trim();
    } catch {
      // No notice shown yet.
    }
    if (warned !== notice) {
      writeMarker(warnedFile, notice);
      throw new MigrationNoticeError(notice);
    }
    writeMarker(emptyFile, new Date().toISOString());
    return startPostgres(ctx, socketDir, password);
  }
  const dockerCtx = { docker: docker.status.path, env: docker.env };
  const copyFailed = (err: unknown) =>
    err instanceof MigrationNoticeError || shuttingDown ? err : new MigrationNoticeError("copy_failed", (err as Error).message);
  let hasOldData: boolean;
  try {
    hasOldData = await dockerHasOldData(dockerCtx);
  } catch (err) {
    throw copyFailed(err);
  }
  if (!hasOldData) {
    await startPostgres(ctx, socketDir, password);
    settle();
    return;
  }
  if (fs.existsSync(emptyFile) && (await volumeExists(ctx, pgVolume()))) {
    // The user worked in this volume since the empty start: never replace it without asking.
    if (choice === null) throw new MigrationNoticeError("copy_ask");
    if (choice === "keep") {
      settle();
      return startPostgres(ctx, socketDir, password);
    }
    await replaceWithCopy(ctx, dockerCtx, stateDir, socketDir, password);
    settle();
    fs.rmSync(pendingFile, { force: true });
    return;
  }
  try {
    await copyIntoNewVolume(ctx, dockerCtx, stateDir, socketDir, password);
  } catch (err) {
    throw copyFailed(err);
  }
  settle();
}
