import fs from "node:fs";
import path from "node:path";
import type { DockerStatus } from "./cli-detect";
import { deleteVolume, lastLine, stopContainer, volumeExists, type RuntimeCtx } from "./container-runtime";
import { runCommand, waitFor } from "./supervisor";

export const PG_CONTAINER = "skynet-local-postgres";
export const PG_IMAGE = "pgvector/pgvector:pg16";
export const PG_VOLUME = "skynet-local-pgdata";
/** A new ext4 volume holds lost+found, and initdb refuses a non-empty directory, so the data lives one level down. */
export const PGDATA = "/var/lib/postgresql/data/pgdata";

/**
 * The Postgres volume: PG_VOLUME, or SKYNET_DESKTOP_PG_VOLUME for test runs
 * that must not touch the real data. Only a plain volume name is accepted,
 * because a path would make `run -v` bind-mount a host folder.
 */
export function pgVolume(env: NodeJS.ProcessEnv = process.env): string {
  const name = env.SKYNET_DESKTOP_PG_VOLUME || PG_VOLUME;
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(name)) throw new Error(`SKYNET_DESKTOP_PG_VOLUME is not a Docker volume name: ${name}`);
  return name;
}
export const PG_DB = "skynet";
export const PG_USER = "skynet";

export function databaseUrl(password: string, port: number): string {
  return `postgresql://${PG_USER}:${encodeURIComponent(password)}@127.0.0.1:${port}/${PG_DB}`;
}

/**
 * Start the Postgres VM on 127.0.0.1:<port>. A leftover VM from a crashed
 * session is deleted first; the data lives in the named volume, so deleting
 * the VM loses nothing. POSTGRES_PASSWORD only takes effect when the volume is
 * empty, which is why the password step below runs on every start.
 */
export async function startPostgres(ctx: RuntimeCtx, port: number, password: string): Promise<void> {
  await runCommand(ctx.bin, ["delete", "--force", PG_CONTAINER], { env: ctx.env, timeoutMs: 60_000 });
  const run = await runCommand(
    ctx.bin,
    [
      "run",
      "-d",
      "--rm",
      "--name",
      PG_CONTAINER,
      "-p",
      `127.0.0.1:${port}:5432`,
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
      const res = await runCommand(ctx.bin, ["exec", PG_CONTAINER, "pg_isready", "-U", PG_USER, "-d", PG_DB], {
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
  return ["exec", "-e", PG_PASSWORD_VAR, PG_CONTAINER, "sh", "-c", script];
}

export async function stopPostgres(ctx: RuntimeCtx): Promise<void> {
  await stopContainer(ctx, PG_CONTAINER);
}

// ---------------------------------------------------------------------------
// One-time copy of the database from the Docker volume of earlier versions.

export interface DockerCtx {
  docker: string;
  env: Record<string, string>;
}

const MIGRATE_CONTAINER = "skynet-migrate-postgres";
const DUMP_NAME = "skynet.dump";
/** Written once the user saw the "start Docker to copy" message, so the next try starts empty. */
export const MIGRATE_WARNED_FILE = "docker-migrate-warned";

export type MigrationPlan = "none" | "copy" | "need_docker";

/**
 * Decide the one-time copy. Only a missing new volume (the first start with
 * Apple `container`) can need it. A running Docker gets a copy attempt (it is
 * a no-op when Docker has no old volume). An installed but stopped Docker
 * gets one message; after that the app starts with an empty database.
 */
export function migrationPlan(input: { newVolumeExists: boolean; docker: DockerStatus; warned: boolean }): MigrationPlan {
  if (input.newVolumeExists) return "none";
  if (input.docker.running) return "copy";
  if (input.docker.path && !input.warned) return "need_docker";
  return "none";
}

export class NeedDockerError extends Error {
  constructor() {
    super(
      "Skynet now runs its database without Docker. To copy your earlier data, start Docker Desktop and click Try again. To start with an empty database instead, click Try again and leave Docker stopped.",
    );
  }
}

/**
 * Dump the old database from the Docker volume to `<dumpDir>/skynet.dump`.
 * Returns the dump path, or null when Docker has no old volume. The old app's
 * Postgres container is stopped first, so two servers never share the data.
 */
export async function dumpFromDocker(docker: DockerCtx, dumpDir: string): Promise<string | null> {
  const inspect = await runCommand(docker.docker, ["volume", "inspect", PG_VOLUME], { env: docker.env, timeoutMs: 30_000 });
  if (inspect.code !== 0) return null;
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
export async function restoreDump(ctx: RuntimeCtx, dumpFile: string): Promise<void> {
  const copy = await runCommand(ctx.bin, ["copy", dumpFile, `${PG_CONTAINER}:/tmp/${DUMP_NAME}`], {
    env: ctx.env,
    timeoutMs: 30 * 60_000,
  });
  if (copy.code !== 0) throw new Error(`container copy of the database dump failed: ${lastLine(copy.stderr || copy.stdout)}`);
  const restore = await runCommand(
    ctx.bin,
    [
      "exec",
      PG_CONTAINER,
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
  await runCommand(ctx.bin, ["exec", PG_CONTAINER, "rm", "-f", `/tmp/${DUMP_NAME}`], { env: ctx.env, timeoutMs: 30_000 });
}

/**
 * Start Postgres, with the one-time copy from Docker when it applies.
 * `stateDir` holds the "warned" marker and the temporary dump.
 */
export async function startPostgresWithMigration(
  ctx: RuntimeCtx,
  docker: { status: DockerStatus; env: Record<string, string> },
  stateDir: string,
  port: number,
  password: string,
): Promise<void> {
  const warnedFile = path.join(stateDir, MIGRATE_WARNED_FILE);
  const plan = migrationPlan({
    newVolumeExists: await volumeExists(ctx, pgVolume()),
    docker: docker.status,
    warned: fs.existsSync(warnedFile),
  });
  if (plan === "need_docker") {
    fs.writeFileSync(warnedFile, new Date().toISOString());
    throw new NeedDockerError();
  }
  const dumpDir = path.join(stateDir, "migrate");
  const dump = plan === "copy" && docker.status.path ? await dumpFromDocker({ docker: docker.status.path, env: docker.env }, dumpDir) : null;
  try {
    await startPostgres(ctx, port, password);
    if (dump) await restoreDump(ctx, dump);
  } catch (err) {
    // Without this, the half-filled new volume would skip the copy on the next try.
    if (dump) {
      await stopPostgres(ctx);
      await deleteVolume(ctx, pgVolume());
    }
    throw err;
  } finally {
    if (dump) fs.rmSync(dumpDir, { recursive: true, force: true });
  }
}
