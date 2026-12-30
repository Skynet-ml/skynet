import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ensureRuntime,
  imageDigest,
  isSandbox,
  listSandboxes,
  macosMajor,
  removeSandboxes,
  volumeExists,
  type RuntimeCtx,
} from "../src/main/container-runtime";
import {
  BACKUP_DIR,
  EMPTY_START_FILE,
  MIGRATE_DONE_FILE,
  MIGRATE_WARNED_FILE,
  databaseUrl,
  MigrationNoticeError,
  OneTryChoice,
  PG_VOLUME,
  PGDATA,
  pgSocketDir,
  REPLACE_PENDING_FILE,
  setShuttingDown,
  startPostgres,
  settleFirstInstall,
  startPostgresWithMigration,
} from "../src/main/postgres";
import { SECRETS_FILE } from "../src/main/secrets";
import { ensureSandboxImage, ImageMissingError } from "../src/main/sandbox-image";

// Each fake call is a real process. On a loaded machine one call can take over a second, so the 5 s default budget is too small (SKY-876 review).
vi.setConfig({ testTimeout: 60_000, hookTimeout: 60_000 });

/**
 * A fake `container` (and `docker`) CLI. It uses shell expansion instead of
 * `basename`, so each call forks as few processes as possible. It logs each call to calls.log and
 * answers from files in the state dir, so a test sets the scene with files.
 */
const FAKE = `#!/bin/sh
S="$FAKE_STATE"
printf '%s\\n' "\${0##*/} $* pw=\${POSTGRES_PASSWORD:-} spw=\${SKYNET_PG_PASSWORD:-}" | tr -d '\\n' >> "$S/calls.log"; echo >> "$S/calls.log"
key() { echo "$1" | tr ':/' '__'; }
case "\${0##*/} $1 $2" in
  "container system status") [ -f "$S/running" ] && { [ -f "$S/stale-root" ] && echo "paths.installRoot   /nonexistent/skynet-stage/"; exit 0; }; echo "apiserver is not running" >&2; exit 1 ;;
  "container system stop") rm -f "$S/running" "$S/stale-root" ;;
  "container system start") [ -f "$S/start-fails" ] && { echo "kernel download failed" >&2; exit 1; }; touch "$S/running" ;;
  "container image inspect")
    f="$S/image-$(key "$3")"; [ -f "$f" ] || { echo "not found" >&2; exit 1; }
    printf '[{"configuration":{"descriptor":{"digest":"sha256:%s"}},"variants":[{"digest":"%s","platform":{"os":"linux","architecture":"%s"}}]}]' "$(printf '%064d' 0)" "$(cat "$f")" "$([ -f "$S/inspect-amd64" ] && echo amd64 || echo arm64)" ;;
  "container image load") cp "$S/load-digest" "$S/image-$(key "$(cat "$S/load-ref")")" ;;
  "container image list") cat "$S/images" 2>/dev/null ;;
  "container list --all") cat "$S/list.json" ;;
  "container volume inspect")
    [ -f "$S/volume-inspect-fails" ] && { echo 'Error: internalError: "XPC connection error"' >&2; exit 1; }
    [ -f "$S/volume-hidden-once" ] && { rm -f "$S/volume-hidden-once"; echo "Error: notFound: \"volume not found: $3\"" >&2; exit 1; }
    [ -f "$S/volume-$3" ] || { echo "Error: notFound: \"volume not found: $3\"" >&2; exit 1; } ;;
  "container volume delete")
    [ -f "$S/volume-delete-fails-gone" ] && { rm -f "$S/volume-$3"; echo "volume in use" >&2; exit 1; }
    [ -f "$S/volume-delete-fails" ] && { echo "volume in use" >&2; exit 1; }; rm -f "$S/volume-$3" ;;
  "container run"*) [ -f "$S/start-pg-fails" ] && { echo "no space" >&2; exit 1; }; prev=""; for a in "$@"; do [ "$prev" = "-v" ] && touch "$S/volume-\${a%%:*}"; prev="$a"; done ;;
  "container exec"*)
    case "$*" in
      *pg_restore*)
        [ -f "$S/restore-fails" ] && { echo "restore broke" >&2; exit 1; }
        [ -f "$S/restore-fails-once" ] && { rm -f "$S/restore-fails-once"; echo "restore broke" >&2; exit 1; } ;;
      *pg_dump*) [ -f "$S/backup-fails" ] && { echo "dump broke" >&2; exit 1; } ;;
    esac
    exit 0 ;;
  "container copy"*) case "$2" in /*) ;; *) if [ -f "$S/backup-empty" ]; then : > "$3"; else echo backup > "$3"; fi ;; esac ;;
  "docker volume inspect")
    [ -f "$S/docker-inspect-fails" ] && { echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock" >&2; exit 1; }
    [ -f "$S/docker-volume" ] || { echo "Error response from daemon: get $3: no such volume" >&2; exit 1; } ;;
  "docker exec"*) case "$*" in *pg_dump*) [ -f "$S/docker-dump-fails" ] && { echo "pg_dump: server closed the connection" >&2; exit 1; } ;; esac ;;
  "docker cp"*) echo dump > "$4" ;;
esac
exit 0
`;

let dir: string;
let ctx: RuntimeCtx;
let docker: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-container-"));
  const bin = path.join(dir, "container");
  docker = path.join(dir, "docker");
  fs.writeFileSync(bin, FAKE, { mode: 0o755 });
  fs.writeFileSync(docker, FAKE, { mode: 0o755 });
  ctx = { bin, env: { PATH: "/usr/bin:/bin", FAKE_STATE: dir } };
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

function calls(): string[] {
  try {
    return fs.readFileSync(path.join(dir, "calls.log"), "utf8").trim().split("\n").filter(Boolean);
  } catch {
    return [];
  }
}

const DIGEST = `sha256:${"a".repeat(64)}`;
const OTHER = `sha256:${"b".repeat(64)}`;

describe("ensureRuntime", () => {
  it("stops at a macOS older than 26 without calling the CLI", async () => {
    expect(macosMajor("15.6.1")).toBe(15);
    const status = await ensureRuntime(ctx.bin, "15.6.1", ctx.env);
    expect(status).toMatchObject({ macosOk: false, path: null, running: false });
    expect(calls()).toEqual([]);
  });

  it("reports a missing CLI", async () => {
    const status = await ensureRuntime(path.join(dir, "nope"), "26.1.0", ctx.env);
    expect(status).toMatchObject({ macosOk: true, path: null, running: false });
  });

  it("does not start a system that already runs", async () => {
    fs.writeFileSync(path.join(dir, "running"), "");
    expect(await ensureRuntime(ctx.bin, "26.0", ctx.env)).toMatchObject({ path: ctx.bin, running: true, error: null });
    expect(calls().some((c) => c.includes("system start"))).toBe(false);
  });

  it("starts a stopped system with the kernel install and checks again", async () => {
    expect(await ensureRuntime(ctx.bin, "26.1.0", ctx.env)).toMatchObject({ running: true, error: null });
    expect(calls().map((c) => c.split(" pw=")[0])).toEqual([
      "container system status",
      "container system start --enable-kernel-install",
      "container system status",
    ]);
  });

  it("restarts a running system whose install folder is gone", async () => {
    fs.writeFileSync(path.join(dir, "running"), "");
    fs.writeFileSync(path.join(dir, "stale-root"), "");
    expect(await ensureRuntime(ctx.bin, "26.1.0", ctx.env)).toMatchObject({ running: true, error: null });
    expect(calls().map((c) => c.split(" pw=")[0])).toEqual([
      "container system status",
      "container system stop",
      "container system status",
      "container system start --enable-kernel-install",
      "container system status",
    ]);
  });

  it("reports the error when the start fails", async () => {
    fs.writeFileSync(path.join(dir, "start-fails"), "");
    expect(await ensureRuntime(ctx.bin, "26.1.0", ctx.env)).toMatchObject({ running: false, error: "kernel download failed" });
  });
});

describe("job VMs", () => {
  it("knows the backend's sandbox labels", () => {
    expect(isSandbox({ "skynet.job": "j1" })).toBe(true);
    expect(isSandbox({ skynet: "sandbox" })).toBe(true);
    expect(isSandbox({ skynet: "postgres" })).toBe(false);
    expect(isSandbox({})).toBe(false);
  });

  it("lists and deletes only the job VMs", async () => {
    const list = [
      { configuration: { id: "job-1", labels: { "skynet.job": "abc" } } },
      { configuration: { id: "box-2", labels: { skynet: "sandbox" } } },
      { configuration: { id: "skynet-local-postgres", labels: {} } },
      { configuration: { id: "other", labels: { app: "x" } } },
    ];
    fs.writeFileSync(path.join(dir, "list.json"), JSON.stringify(list));
    expect(await listSandboxes(ctx)).toEqual(["job-1", "box-2"]);
    await removeSandboxes(ctx);
    expect(calls().at(-1)).toMatch(/^container delete --force job-1 box-2 /);
  });

  it("removes only the VMs of its own copy", async () => {
    const list = [
      { configuration: { id: "normal", labels: { skynet: "sandbox", "skynet.job": "a" } } },
      { configuration: { id: "two", labels: { skynet: "sandbox", "skynet.job": "b", "skynet.app": "two" } } },
      { configuration: { id: "three", labels: { skynet: "sandbox", "skynet.app": "three" } } },
    ];
    fs.writeFileSync(path.join(dir, "list.json"), JSON.stringify(list));
    await removeSandboxes(ctx);
    expect(calls().at(-1)).toMatch(/^container delete --force normal /);
    await removeSandboxes({ ...ctx, appName: "two" });
    expect(calls().at(-1)).toMatch(/^container delete --force two /);
  });

  it("returns no ids for unreadable output", async () => {
    fs.writeFileSync(path.join(dir, "list.json"), "not json");
    expect(await listSandboxes(ctx)).toEqual([]);
    await removeSandboxes(ctx);
    expect(calls().some((c) => c.startsWith("container delete"))).toBe(false);
  });
});

describe("ensureSandboxImage", () => {
  const ref = "skynet-local-sandbox:abc123";
  let imageDir: string;
  const logFile = () => path.join(dir, "image.log");

  beforeEach(() => {
    imageDir = path.join(dir, "sandbox-image");
    fs.mkdirSync(imageDir);
    fs.writeFileSync(path.join(imageDir, "image.json"), JSON.stringify({ reference: ref, digest: DIGEST }));
    fs.writeFileSync(path.join(imageDir, "image.tar"), "tar");
    fs.writeFileSync(path.join(dir, "load-ref"), ref);
    fs.writeFileSync(path.join(dir, "load-digest"), DIGEST);
  });

  it("raises ImageMissingError when the bundle has no image", async () => {
    fs.rmSync(path.join(imageDir, "image.json"));
    await expect(ensureSandboxImage(ctx, imageDir, logFile())).rejects.toBeInstanceOf(ImageMissingError);
    fs.writeFileSync(path.join(imageDir, "image.json"), JSON.stringify({ reference: ref, digest: DIGEST }));
    fs.rmSync(path.join(imageDir, "image.tar"));
    await expect(ensureSandboxImage(ctx, imageDir, logFile())).rejects.toBeInstanceOf(ImageMissingError);
  });

  it("loads the tar, verifies the digest and drops older tags", async () => {
    fs.writeFileSync(path.join(dir, "images"), `${ref}\nskynet-local-sandbox:old\npgvector/pgvector:pg16\n`);
    expect(await ensureSandboxImage(ctx, imageDir, logFile())).toBe(ref);
    const log = calls().map((c) => c.split(" pw=")[0]);
    expect(log).toContain(`container image load -i ${path.join(imageDir, "image.tar")}`);
    expect(log.at(-1)).toBe("container image delete skynet-local-sandbox:old");
    expect(await imageDigest(ctx, ref)).toBe(DIGEST);
  });

  it("reads the arm64 variant digest, not the index digest that the load makes", async () => {
    fs.writeFileSync(path.join(dir, `image-${ref.replace(":", "_")}`), DIGEST);
    expect(await imageDigest(ctx, ref)).toBe(DIGEST);
    fs.writeFileSync(path.join(dir, "inspect-amd64"), "");
    expect(await imageDigest(ctx, ref)).toBeNull();
  });

  it("skips the load when the image with the pinned digest is there", async () => {
    fs.writeFileSync(path.join(dir, `image-${ref.replace(":", "_")}`), DIGEST);
    await ensureSandboxImage(ctx, imageDir, logFile());
    expect(calls().some((c) => c.includes("image load"))).toBe(false);
  });

  it("fails when the loaded image has another digest", async () => {
    fs.writeFileSync(path.join(dir, "load-digest"), OTHER);
    await expect(ensureSandboxImage(ctx, imageDir, logFile())).rejects.toThrow(/expected sha256:a/);
  });
});

describe("Postgres VM", () => {
  it("runs with a named volume and PGDATA, and keeps the password out of argv", async () => {
    await startPostgres(ctx, "/tmp/skynet-pg-x", "s3cret");
    const run = calls().find((c) => c.startsWith("container run"));
    expect(run).toContain(`--publish-socket /tmp/skynet-pg-x/.s.PGSQL.5432:/run/postgresql/.s.PGSQL.5432 -v ${PG_VOLUME}:/var/lib/postgresql/data -e PGDATA=${PGDATA}`);
    expect(run).toContain("-e POSTGRES_PASSWORD pgvector/pgvector:pg16 pw=s3cret");
    expect(run?.split(" pw=")[0]).not.toContain("s3cret");
    expect(calls()[0]).toMatch(/^container delete --force skynet-local-postgres /);
    expect(calls().some((c) => c.includes("exec -e SKYNET_PG_PASSWORD") && c.endsWith("spw=s3cret"))).toBe(true);
  });

  it("gives the backend the published socket, with the socket folder as host", () => {
    expect(databaseUrl("p@ss word", "/Users/a/Library/Application Support/Skynet/pg")).toBe(
      "postgresql://skynet:p%40ss%20word@/skynet?host=/Users/a/Library/Application Support/Skynet/pg",
    );
  });

  it("keeps the socket in the app data folder, out of the temp folder that macOS cleans", () => {
    expect(pgSocketDir("/Users/a/Library/Application Support/Skynet")).toBe("/Users/a/Library/Application Support/Skynet/pg");
  });

  it("keeps a 103-byte socket path in the app data folder", () => {
    const dataDir = `/${"u".repeat(85)}`;
    expect(Buffer.byteLength(path.join(dataDir, "pg", ".s.PGSQL.5432"))).toBe(103);
    expect(pgSocketDir(dataDir)).toBe(path.join(dataDir, "pg"));
  });

  it("falls back to a short folder in the home folder when the socket path reaches the 104-byte limit", () => {
    const dir = pgSocketDir(`/${"u".repeat(86)}`, "/Users/a");
    expect(dir).toMatch(/^\/Users\/a\/\.skynet-pg-[0-9a-f]{8}$/);
    expect(pgSocketDir(`/${"u".repeat(86)}`, "/Users/a")).toBe(dir);
    expect(pgSocketDir(`/${"v".repeat(86)}`, "/Users/a")).not.toBe(dir);
  });

  it("falls back when the app data path has a character that the URL query changes", () => {
    expect(pgSocketDir("/Users/a/dev+test", "/Users/a")).toMatch(/^\/Users\/a\/\.skynet-pg-[0-9a-f]{8}$/);
    expect(pgSocketDir("/Users/a/dev:test", "/Users/a")).toMatch(/^\/Users\/a\/\.skynet-pg-[0-9a-f]{8}$/);
  });

  it("makes a relative app data path absolute, so libpq reads it as a socket folder", () => {
    const dir = pgSocketDir("tmp/skynet", "/Users/a");
    expect(path.isAbsolute(dir)).toBe(true);
    expect(dir).not.toBe("tmp/skynet/pg");
  });

  it("refuses when no socket folder is usable", () => {
    expect(() => pgSocketDir("/Users/a+b/data", "/Users/a+b")).toThrow(/No usable Postgres socket folder/);
  });
});

describe("volumeExists", () => {
  it("answers no only on the CLI's not-found answer, and throws on any other failure", async () => {
    expect(await volumeExists(ctx, "vol")).toBe(false);
    fs.writeFileSync(path.join(dir, "volume-vol"), "");
    expect(await volumeExists(ctx, "vol")).toBe(true);
    fs.writeFileSync(path.join(dir, "volume-inspect-fails"), "");
    await expect(volumeExists(ctx, "vol")).rejects.toThrow(/volume inspect vol failed: .*XPC connection error/);
  });
});

describe("Docker data copy", () => {
  const running = () => ({ status: { path: docker, running: true, error: null }, env: ctx.env });
  const stopped = () => ({ status: { path: docker, running: false, error: "no daemon" }, env: ctx.env });
  const none = () => ({ status: { path: null, running: false, error: null }, env: ctx.env });
  const log = () => calls().map((c) => c.split(" pw=")[0]);
  const has = (prefix: string) => log().some((c) => c.startsWith(prefix));
  const at = (prefix: string) => log().findIndex((c) => c.startsWith(prefix));
  const done = () => fs.existsSync(path.join(dir, MIGRATE_DONE_FILE));
  const pending = () => fs.existsSync(path.join(dir, REPLACE_PENDING_FILE));
  const scene = (...files: string[]) => files.forEach((f) => fs.writeFileSync(path.join(dir, f), ""));
  const clearCalls = () => fs.rmSync(path.join(dir, "calls.log"), { force: true });
  const backups = () => {
    try {
      return fs.readdirSync(path.join(dir, BACKUP_DIR)).map((f) => path.join(dir, BACKUP_DIR, f));
    } catch {
      return [];
    }
  };
  /** An earlier install that saw the notice and started empty, then used that database. */
  async function emptyStart(): Promise<void> {
    await expect(startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null)).rejects.toMatchObject({ kind: "copy_docker_missing" });
    await startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null);
    expect(fs.existsSync(path.join(dir, EMPTY_START_FILE))).toBe(true);
    expect(fs.readdirSync(dir).filter((f) => f.endsWith(".tmp"))).toEqual([]);
    expect(done()).toBe(false);
    scene("docker-volume");
    clearCalls();
  }

  afterEach(() => {
    vi.unstubAllEnvs();
    setShuttingDown(false);
  });
  /** A launch that finds the pending marker of a replace that stopped after the volume delete. */
  function pendingReplace(): string {
    const backup = path.join(dir, "before-docker-copy-x.dump");
    fs.writeFileSync(backup, "backup");
    fs.writeFileSync(path.join(dir, REPLACE_PENDING_FILE), backup);
    return backup;
  }

  it("settles a first install before the secrets exist, and never later", () => {
    settleFirstInstall(dir);
    expect(done()).toBe(true);
    const other = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-earlier-"));
    try {
      fs.writeFileSync(path.join(other, SECRETS_FILE), "{}");
      settleFirstInstall(other);
      expect(fs.existsSync(path.join(other, MIGRATE_DONE_FILE))).toBe(false);
    } finally {
      fs.rmSync(other, { recursive: true, force: true });
    }
  });

  it("gives a first install whose first start failed no notice on the next launch", async () => {
    settleFirstInstall(dir);
    // The first start created secrets, then Postgres failed.
    fs.writeFileSync(path.join(dir, SECRETS_FILE), "{}");
    scene("start-pg-fails");
    await expect(startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/no space/);
    fs.rmSync(path.join(dir, "start-pg-fails"));
    settleFirstInstall(dir);
    await startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null);
    expect(fs.existsSync(path.join(dir, MIGRATE_WARNED_FILE))).toBe(false);
    expect(has("docker")).toBe(false);
  });

  it("dumps from Docker, restores into the VM, deletes the dump and writes the done marker", async () => {
    scene("docker-volume");
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(at("docker stop skynet-local-postgres")).toBeGreaterThan(-1);
    expect(at("docker exec skynet-migrate-postgres pg_dump")).toBeGreaterThan(at("docker run"));
    expect(at("docker cp")).toBeGreaterThan(at("docker exec skynet-migrate-postgres pg_dump"));
    expect(at("container run")).toBeGreaterThan(at("docker stop skynet-migrate-postgres"));
    expect(at("container copy")).toBeGreaterThan(at("container run"));
    expect(at("container exec skynet-local-postgres pg_restore")).toBeGreaterThan(at("container copy"));
    expect(fs.existsSync(path.join(dir, "migrate"))).toBe(false);
    expect(done()).toBe(true);
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(has("docker")).toBe(false);
  });

  it("copies again into a new volume after a copy that stopped half way", async () => {
    // `run -v` created the volume, then the app died during pg_restore: no done marker and no empty start.
    scene("docker-volume", `volume-${PG_VOLUME}`);
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(at(`container volume delete ${PG_VOLUME}`)).toBeGreaterThan(at("docker cp"));
    expect(at("container run")).toBeGreaterThan(at(`container volume delete ${PG_VOLUME}`));
    expect(at("container exec skynet-local-postgres pg_restore")).toBeGreaterThan(at("container run"));
    expect(done()).toBe(true);
  });

  it("closes the copy only on Docker's explicit no-such-volume answer", async () => {
    scene(`volume-${PG_VOLUME}`);
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(log()).toContain(`docker volume inspect ${PG_VOLUME}`);
    expect(log().some((c) => c.includes("volume delete") || c.includes("pg_dump") || c.includes("pg_restore"))).toBe(false);
    expect(done()).toBe(true);
  });

  it("keeps the copy open and starts nothing when Docker cannot answer", async () => {
    scene("docker-inspect-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(
      /could not check Docker.*Cannot connect to the Docker daemon/,
    );
    expect(has("container run")).toBe(false);
    expect(done()).toBe(false);
    fs.rmSync(path.join(dir, "docker-inspect-fails"));
    scene("docker-volume");
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(has("container exec skynet-local-postgres pg_restore")).toBe(true);
    expect(done()).toBe(true);
  });

  it("fails without starting when the half-copied volume cannot be deleted", async () => {
    scene("docker-volume", `volume-${PG_VOLUME}`, "volume-delete-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/volume delete .* failed: volume in use/);
    expect(has("container run")).toBe(false);
    expect(done()).toBe(false);
  });

  it("deletes the new volume when the restore fails, and copies again on the next try", async () => {
    scene("docker-volume", "restore-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/restore broke/);
    expect(log()).toContain("container stop skynet-local-postgres");
    expect(log().at(-1)).toBe(`container volume delete ${PG_VOLUME}`);
    expect(fs.existsSync(path.join(dir, "migrate"))).toBe(false);
    expect(done()).toBe(false);
    fs.rmSync(path.join(dir, "restore-fails"));
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(has("container exec skynet-local-postgres pg_restore")).toBe(true);
    expect(done()).toBe(true);
  });

  it("shows copy_failed when the Docker export fails, and starts without the old data on that answer", async () => {
    scene("docker-volume", "docker-dump-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toMatchObject({
      kind: "copy_failed",
      message: expect.stringMatching(/^pg_dump of the old database failed: pg_dump: server closed the connection/),
    });
    expect(has("container run")).toBe(false);
    expect(done()).toBe(false);
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "empty");
    expect(has("docker")).toBe(false);
    expect(log().some((c) => c.includes("volume delete"))).toBe(false);
    expect(has("container run")).toBe(true);
    expect(fs.existsSync(path.join(dir, EMPTY_START_FILE))).toBe(true);
    expect(done()).toBe(false);
    // The old data stays in Docker, so a later launch with a working export asks.
    fs.rmSync(path.join(dir, "docker-dump-fails"));
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toMatchObject({ kind: "copy_ask" });
  });

  it("on the empty answer, deletes a half-copied volume before the start", async () => {
    scene("docker-volume", `volume-${PG_VOLUME}`);
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "empty");
    expect(at(`container volume delete ${PG_VOLUME}`)).toBeGreaterThan(-1);
    expect(at("container run")).toBeGreaterThan(at(`container volume delete ${PG_VOLUME}`));
    expect(has("docker")).toBe(false);
    expect(fs.existsSync(path.join(dir, EMPTY_START_FILE))).toBe(true);
  });

  it("on a quit during the copy, leaves the new volume to the next launch", async () => {
    scene("docker-volume", "restore-fails");
    setShuttingDown(true);
    const copy = startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    await expect(copy).rejects.toThrow(/restore broke/);
    await expect(copy).rejects.not.toBeInstanceOf(MigrationNoticeError);
    expect(log().some((c) => c.startsWith("container stop") || c.includes("volume delete"))).toBe(false);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(done()).toBe(false);
    setShuttingDown(false);
    fs.rmSync(path.join(dir, "restore-fails"));
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(at("container run")).toBeGreaterThan(at(`container volume delete ${PG_VOLUME}`));
    expect(done()).toBe(true);
  });

  it("shows the Docker notice once, then starts empty without the done marker", async () => {
    await expect(startPostgresWithMigration(ctx, stopped(), dir, path.join(dir, "pg"), "pw", null)).rejects.toBeInstanceOf(MigrationNoticeError);
    expect(fs.readFileSync(path.join(dir, MIGRATE_WARNED_FILE), "utf8")).toBe("copy_docker_stopped");
    expect(has("container run")).toBe(false);
    await startPostgresWithMigration(ctx, stopped(), dir, path.join(dir, "pg"), "pw", null);
    expect(has("container run")).toBe(true);
    expect(has("docker")).toBe(false);
    expect(fs.existsSync(path.join(dir, EMPTY_START_FILE))).toBe(true);
    expect(done()).toBe(false);
  });

  it.each([
    ["stopped", "missing"],
    ["missing", "stopped"],
  ])("after an empty start with Docker %s, starts with Docker %s and shows no notice", async (first, later) => {
    const status = (kind: string) => (kind === "stopped" ? stopped() : none());
    await expect(startPostgresWithMigration(ctx, status(first), dir, path.join(dir, "pg"), "pw", null)).rejects.toBeInstanceOf(MigrationNoticeError);
    await startPostgresWithMigration(ctx, status(first), dir, path.join(dir, "pg"), "pw", null);
    const warned = fs.readFileSync(path.join(dir, MIGRATE_WARNED_FILE), "utf8");
    clearCalls();
    await startPostgresWithMigration(ctx, status(later), dir, path.join(dir, "pg"), "pw", null);
    expect(has("container run")).toBe(true);
    expect(fs.readFileSync(path.join(dir, MIGRATE_WARNED_FILE), "utf8")).toBe(warned);
    expect(done()).toBe(false);
  });

  it("after an empty start, asks before any copy and touches nothing", async () => {
    await emptyStart();
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toMatchObject({ kind: "copy_ask" });
    expect(log()).toEqual([`docker volume inspect ${PG_VOLUME}`, `container volume inspect ${PG_VOLUME}`]);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(done()).toBe(false);
  });

  it("after an empty start, deletes nothing when the volume check fails for another reason", async () => {
    await emptyStart();
    scene("volume-inspect-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/volume inspect .* failed: .*XPC connection error/);
    expect(log().some((c) => c.includes("volume delete") || c.includes("pg_restore") || c.startsWith("container run"))).toBe(false);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(done()).toBe(false);
  });

  it("after an empty start, asks instead of dropping a volume that shows up during the copy", async () => {
    await emptyStart();
    scene("volume-hidden-once");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toMatchObject({ kind: "copy_ask" });
    expect(log().some((c) => c.includes("volume delete") || c.includes("pg_restore"))).toBe(false);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(fs.existsSync(path.join(dir, "migrate"))).toBe(false);
    expect(done()).toBe(false);
  });

  it("keeps the current database on Keep, and never asks again", async () => {
    await emptyStart();
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "keep");
    expect(log().some((c) => c.includes("volume delete") || c.includes("pg_dump") || c.includes("pg_restore"))).toBe(false);
    expect(has("container run")).toBe(true);
    expect(done()).toBe(true);
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(has("docker")).toBe(false);
  });

  it("on Replace, backs up the current database before it deletes the volume", async () => {
    await emptyStart();
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "replace");
    const [backup] = backups();
    expect(backup).toBeDefined();
    expect(fs.statSync(backup).mode & 0o777).toBe(0o600);
    expect(at("container exec skynet-local-postgres pg_dump")).toBeGreaterThan(at("docker cp"));
    expect(at(`container copy skynet-local-postgres:/tmp/skynet-backup.dump ${backup}`)).toBeGreaterThan(at("container exec skynet-local-postgres pg_dump"));
    expect(at(`container volume delete ${PG_VOLUME}`)).toBeGreaterThan(at("container copy skynet-local-postgres:"));
    expect(at("container exec skynet-local-postgres pg_restore")).toBeGreaterThan(at(`container volume delete ${PG_VOLUME}`));
    expect(done()).toBe(true);
    expect(pending()).toBe(false);
  });

  it("on Replace, deletes nothing when the backup is empty", async () => {
    await emptyStart();
    scene("backup-empty");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "replace")).rejects.toThrow(/backup at .* is empty/);
    expect(log().some((c) => c.includes("volume delete"))).toBe(false);
    expect(pending()).toBe(false);
    expect(done()).toBe(false);
  });

  it("on Replace, deletes nothing when the backup fails", async () => {
    await emptyStart();
    scene("backup-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "replace")).rejects.toThrow(/pg_dump of the current database failed/);
    expect(log().some((c) => c.includes("volume delete"))).toBe(false);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(done()).toBe(false);
  });

  it("on Replace, puts the backup back when the restore fails, and asks again", async () => {
    await emptyStart();
    scene("restore-fails-once");
    const replace = startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "replace");
    await expect(replace).rejects.toThrow(/put back your current database\. The backup is at .*before-docker-copy-.*\.dump/);
    const [backup] = backups();
    const copies = log().filter((c) => c.startsWith("container copy /"));
    expect(copies.at(-1)).toBe(`container copy ${backup} skynet-local-postgres:/tmp/skynet.dump`);
    expect(log().filter((c) => c.includes("pg_restore"))).toHaveLength(2);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(fs.existsSync(backup)).toBe(true);
    expect(done()).toBe(false);
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toMatchObject({ kind: "copy_ask" });
  });

  it("on Replace, names the backup when putting it back fails too", async () => {
    await emptyStart();
    scene("restore-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "replace")).rejects.toThrow(
      /putting back the current database failed too .*The backup is at .*before-docker-copy-/,
    );
    expect(backups()).toHaveLength(1);
    expect(done()).toBe(false);
    expect(pending()).toBe(true);
  });

  it("on a quit during Replace, keeps the pending marker and leaves the put-back to the next launch", async () => {
    await emptyStart();
    scene("restore-fails-once");
    setShuttingDown(true);
    const replace = startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "replace");
    await expect(replace).rejects.toThrow(/restore broke/);
    // No put-back starts, so no put-back error joins the restore error.
    await expect(replace).rejects.not.toThrow(/failed too|quitting/);
    expect(log().filter((c) => c.includes("pg_restore"))).toHaveLength(1);
    expect(pending()).toBe(true);
    expect(done()).toBe(false);
    setShuttingDown(false);
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/put back your database from the backup/);
    expect(pending()).toBe(false);
  });

  it("starts no put-back at launch while the app quits", async () => {
    await emptyStart();
    pendingReplace();
    setShuttingDown(true);
    await expect(startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/quitting/);
    expect(log().some((c) => c.startsWith("container stop") || c.includes("volume delete") || c.startsWith("container run"))).toBe(false);
    expect(pending()).toBe(true);
  });

  it("fails the put-back and keeps the pending marker when the volume delete fails and the volume stays", async () => {
    await emptyStart();
    pendingReplace();
    scene("volume-delete-fails");
    await expect(startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/volume in use/);
    expect(log().some((c) => c.startsWith("container run") || c.includes("pg_restore"))).toBe(false);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(pending()).toBe(true);
  });

  it("goes on with the put-back and logs the error when the volume delete fails but the volume is gone", async () => {
    await emptyStart();
    const backup = pendingReplace();
    scene("volume-delete-fails-gone");
    const lines: string[] = [];
    ctx.log = (line) => lines.push(line);
    await expect(startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(/put back your database from the backup/);
    expect(lines.some((l) => /volume in use; the volume is gone, so the put-back goes on/.test(l))).toBe(true);
    expect(log().filter((c) => c.startsWith("container copy /")).at(-1)).toBe(`container copy ${backup} skynet-local-postgres:/tmp/skynet.dump`);
    expect(pending()).toBe(false);
  });

  it("after a replace that stopped after the volume delete, puts the backup back and never settles on Keep", async () => {
    // A put-back that also failed leaves the same state as a quit during pg_restore: the pending marker and a new, empty volume.
    await emptyStart();
    scene("restore-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "replace")).rejects.toThrow(/failed too/);
    const [backup] = backups();
    expect(fs.readFileSync(path.join(dir, REPLACE_PENDING_FILE), "utf8")).toBe(backup);
    fs.rmSync(path.join(dir, "restore-fails"));
    clearCalls();
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", "keep")).rejects.toThrow(
      new RegExp(`stopped half way, so Skynet put back your database from the backup at ${backup}`),
    );
    expect(log().filter((c) => c.startsWith("container copy /")).at(-1)).toBe(`container copy ${backup} skynet-local-postgres:/tmp/skynet.dump`);
    expect(has("docker")).toBe(false);
    expect(pending()).toBe(false);
    expect(done()).toBe(false);
    await expect(startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null)).rejects.toMatchObject({ kind: "copy_ask" });
  });

  it("keeps the pending marker and names the backup when the launch cannot put it back", async () => {
    await emptyStart();
    const backup = path.join(dir, "before-docker-copy-x.dump");
    fs.writeFileSync(backup, "backup");
    fs.writeFileSync(path.join(dir, REPLACE_PENDING_FILE), backup);
    scene("restore-fails");
    await expect(startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(
      new RegExp(`putting back the database failed .*The backup is at ${backup}\\.`),
    );
    expect(pending()).toBe(true);
    expect(done()).toBe(false);
  });

  it.each([
    ["an empty pending marker", () => "", /Your backups are in /],
    ["a moved backup", () => path.join(dir, "moved.dump"), /no backup file with data .*moved\.dump/],
    ["an empty backup", () => {
      fs.writeFileSync(path.join(dir, "empty.dump"), "");
      return path.join(dir, "empty.dump");
    }, /no backup file with data .*empty\.dump/],
  ])("keeps the current volume when the launch finds %s", async (_name, backup, message) => {
    await emptyStart();
    fs.writeFileSync(path.join(dir, REPLACE_PENDING_FILE), backup());
    await expect(startPostgresWithMigration(ctx, none(), dir, path.join(dir, "pg"), "pw", null)).rejects.toThrow(message);
    expect(log().some((c) => c.startsWith("container stop") || c.includes("volume delete") || c.startsWith("container run"))).toBe(false);
    expect(fs.existsSync(path.join(dir, `volume-${PG_VOLUME}`))).toBe(true);
    expect(pending()).toBe(true);
  });

  it("drops the pending marker of a replace that was settled already", async () => {
    scene(MIGRATE_DONE_FILE, REPLACE_PENDING_FILE);
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(pending()).toBe(false);
    expect(log().some((c) => c.includes("pg_restore") || c.includes("volume delete"))).toBe(false);
    expect(has("container run")).toBe(true);
  });

  it("never touches Docker when SKYNET_DESKTOP_PG_VOLUME is set", async () => {
    vi.stubEnv("SKYNET_DESKTOP_PG_VOLUME", "skynet-test-pg");
    scene("docker-volume");
    await startPostgresWithMigration(ctx, running(), dir, path.join(dir, "pg"), "pw", null);
    expect(has("docker")).toBe(false);
    expect(log().find((c) => c.startsWith("container run"))).toContain("-v skynet-test-pg:/var/lib/postgresql/data");
    expect(done()).toBe(false);
  });
});

describe("OneTryChoice", () => {
  it("takes keep or replace only on copy_ask, and empty only on copy_failed", () => {
    const choice = new OneTryChoice();
    expect(choice.offer("copy_failed", false, "keep")).toBe(false);
    expect(choice.offer("copy_ask", false, "empty")).toBe(false);
    expect(choice.offer("starting", false, "empty")).toBe(false);
    expect(choice.offer("copy_failed", true, "empty")).toBe(false);
    expect(choice.take()).toBeNull();
    expect(choice.offer("copy_failed", false, "empty")).toBe(true);
    expect(choice.take()).toBe("empty");
  });

  it("takes an answer only on the copy_ask screen", () => {
    const choice = new OneTryChoice();
    expect(choice.offer("starting", false, "replace")).toBe(false);
    expect(choice.offer("copy_ask", false, "drop")).toBe(false);
    expect(choice.take()).toBeNull();
    expect(choice.offer("copy_ask", false, "replace")).toBe(true);
    expect(choice.take()).toBe("replace");
  });

  it("refuses an answer while a try runs, so no answer waits for a later try", () => {
    // The catch shows copy_ask before stopStack ends, while the try is still busy.
    const choice = new OneTryChoice();
    expect(choice.offer("copy_ask", true, "replace")).toBe(false);
    expect(choice.take()).toBeNull();
  });

  it("gives the answer to one try only", () => {
    const choice = new OneTryChoice();
    choice.offer("copy_ask", false, "replace");
    // A try that stops before the postgres step still used the answer.
    choice.take();
    expect(choice.take()).toBeNull();
  });
});
