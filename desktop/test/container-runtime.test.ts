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
  type RuntimeCtx,
} from "../src/main/container-runtime";
import {
  MIGRATE_DONE_FILE,
  MIGRATE_WARNED_FILE,
  migrationPlan,
  MigrationNoticeError,
  PG_VOLUME,
  PGDATA,
  startPostgres,
  startPostgresWithMigration,
} from "../src/main/postgres";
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
  "container system status") [ -f "$S/running" ] && exit 0; echo "apiserver is not running" >&2; exit 1 ;;
  "container system start") [ -f "$S/start-fails" ] && { echo "kernel download failed" >&2; exit 1; }; touch "$S/running" ;;
  "container image inspect")
    f="$S/image-$(key "$3")"; [ -f "$f" ] || { echo "not found" >&2; exit 1; }
    printf '[{"configuration":{"descriptor":{"digest":"%s"}}}]' "$(cat "$f")" ;;
  "container image load") cp "$S/load-digest" "$S/image-$(key "$(cat "$S/load-ref")")" ;;
  "container image list") cat "$S/images" 2>/dev/null ;;
  "container list --all") cat "$S/list.json" ;;
  "container volume inspect") [ -f "$S/volume-$3" ] || exit 1 ;;
  "container volume delete") [ -f "$S/volume-delete-fails" ] && { echo "volume in use" >&2; exit 1; }; rm -f "$S/volume-$3" ;;
  "container run"*) [ -f "$S/start-pg-fails" ] && { echo "no space" >&2; exit 1; }; prev=""; for a in "$@"; do [ "$prev" = "-v" ] && touch "$S/volume-\${a%%:*}"; prev="$a"; done ;;
  "container exec"*) [ -f "$S/restore-fails" ] && echo "$*" | grep -q pg_restore && { echo "restore broke" >&2; exit 1; }; exit 0 ;;
  "docker volume inspect") [ -f "$S/docker-volume" ] || exit 1 ;;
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
  it("stops at a macOS older than 15 without calling the CLI", async () => {
    expect(macosMajor("14.6.1")).toBe(14);
    const status = await ensureRuntime(ctx.bin, "14.6.1", ctx.env);
    expect(status).toMatchObject({ macosOk: false, path: null, running: false });
    expect(calls()).toEqual([]);
  });

  it("reports a missing CLI", async () => {
    const status = await ensureRuntime(path.join(dir, "nope"), "15.1.0", ctx.env);
    expect(status).toMatchObject({ macosOk: true, path: null, running: false });
  });

  it("does not start a system that already runs", async () => {
    fs.writeFileSync(path.join(dir, "running"), "");
    expect(await ensureRuntime(ctx.bin, "26.0", ctx.env)).toMatchObject({ path: ctx.bin, running: true, error: null });
    expect(calls().some((c) => c.includes("system start"))).toBe(false);
  });

  it("starts a stopped system with the kernel install and checks again", async () => {
    expect(await ensureRuntime(ctx.bin, "15.1.0", ctx.env)).toMatchObject({ running: true, error: null });
    expect(calls().map((c) => c.split(" pw=")[0])).toEqual([
      "container system status",
      "container system start --enable-kernel-install",
      "container system status",
    ]);
  });

  it("reports the error when the start fails", async () => {
    fs.writeFileSync(path.join(dir, "start-fails"), "");
    expect(await ensureRuntime(ctx.bin, "15.1.0", ctx.env)).toMatchObject({ running: false, error: "kernel download failed" });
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
    await startPostgres(ctx, 55432, "s3cret");
    const run = calls().find((c) => c.startsWith("container run"));
    expect(run).toContain(`-p 127.0.0.1:55432:5432 -v ${PG_VOLUME}:/var/lib/postgresql/data -e PGDATA=${PGDATA}`);
    expect(run).toContain("-e POSTGRES_PASSWORD pgvector/pgvector:pg16 pw=s3cret");
    expect(run?.split(" pw=")[0]).not.toContain("s3cret");
    expect(calls()[0]).toMatch(/^container delete --force skynet-local-postgres /);
    expect(calls().some((c) => c.includes("exec -e SKYNET_PG_PASSWORD") && c.endsWith("spw=s3cret"))).toBe(true);
  });
});

describe("Docker data copy", () => {
  const NO_DOCKER = { path: null, running: false, error: null };
  const STOPPED = { path: "/usr/local/bin/docker", running: false, error: "no daemon" };
  const RUNNING = { path: "/usr/local/bin/docker", running: true, error: null };
  const BASE = { done: false, override: false, warned: null, earlierInstall: true };
  const running = () => ({ status: { ...RUNNING, path: docker }, env: ctx.env });
  const stopped = () => ({ status: { ...STOPPED, path: docker }, env: ctx.env });
  const none = () => ({ status: NO_DOCKER, env: ctx.env });
  const log = () => calls().map((c) => c.split(" pw=")[0]);
  const done = () => fs.existsSync(path.join(dir, MIGRATE_DONE_FILE));
  const scene = (...files: string[]) => files.forEach((f) => fs.writeFileSync(path.join(dir, f), ""));
  const clearCalls = () => fs.rmSync(path.join(dir, "calls.log"), { force: true });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("plans from the done marker, not from the volume", () => {
    expect(migrationPlan({ ...BASE, docker: RUNNING })).toBe("copy");
    expect(migrationPlan({ ...BASE, docker: RUNNING, done: true })).toBe("none");
    expect(migrationPlan({ ...BASE, docker: RUNNING, override: true })).toBe("none");
    expect(migrationPlan({ ...BASE, docker: STOPPED })).toBe("copy_docker_stopped");
    expect(migrationPlan({ ...BASE, docker: STOPPED, warned: "copy_docker_stopped" })).toBe("none");
    expect(migrationPlan({ ...BASE, docker: STOPPED, warned: "copy_docker_missing" })).toBe("copy_docker_stopped");
    expect(migrationPlan({ ...BASE, docker: NO_DOCKER })).toBe("copy_docker_missing");
    expect(migrationPlan({ ...BASE, docker: NO_DOCKER, warned: "copy_docker_missing" })).toBe("none");
    expect(migrationPlan({ ...BASE, docker: NO_DOCKER, earlierInstall: false })).toBe("none");
    expect(migrationPlan({ ...BASE, docker: STOPPED, earlierInstall: false })).toBe("none");
    expect(migrationPlan({ ...BASE, docker: RUNNING, earlierInstall: false })).toBe("copy");
  });

  it("dumps from Docker, restores into the VM, deletes the dump and writes the done marker", async () => {
    scene("docker-volume");
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    const order = (prefix: string) => log().findIndex((c) => c.startsWith(prefix));
    expect(order("docker stop skynet-local-postgres")).toBeGreaterThan(-1);
    expect(order("docker exec skynet-migrate-postgres pg_dump")).toBeGreaterThan(order("docker run"));
    expect(order("docker cp")).toBeGreaterThan(order("docker exec skynet-migrate-postgres pg_dump"));
    expect(order("container run")).toBeGreaterThan(order("docker stop skynet-migrate-postgres"));
    expect(order("container copy")).toBeGreaterThan(order("container run"));
    expect(order("container exec skynet-local-postgres pg_restore")).toBeGreaterThan(order("container copy"));
    expect(fs.existsSync(path.join(dir, "migrate"))).toBe(false);
    expect(done()).toBe(true);
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    expect(log().some((c) => c.startsWith("docker"))).toBe(false);
  });

  it("copies again after a copy that stopped half way, into a new volume", async () => {
    // `run -v` created the volume, then the app died during pg_restore: no done marker.
    scene("docker-volume", `volume-${PG_VOLUME}`);
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    const order = (prefix: string) => log().findIndex((c) => c.startsWith(prefix));
    expect(order(`container volume delete ${PG_VOLUME}`)).toBeGreaterThan(order("docker cp"));
    expect(order("container run")).toBeGreaterThan(order(`container volume delete ${PG_VOLUME}`));
    expect(order("container exec skynet-local-postgres pg_restore")).toBeGreaterThan(order("container run"));
    expect(done()).toBe(true);
  });

  it("keeps an existing volume when Docker has no old data, and settles the copy", async () => {
    scene(`volume-${PG_VOLUME}`);
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    expect(log()).toContain(`docker volume inspect ${PG_VOLUME}`);
    expect(log().some((c) => c.includes("volume delete") || c.includes("pg_dump") || c.includes("pg_restore"))).toBe(false);
    expect(done()).toBe(true);
  });

  it("fails without starting when the half-copied volume cannot be deleted", async () => {
    scene("docker-volume", `volume-${PG_VOLUME}`, "volume-delete-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true)).rejects.toThrow(/volume delete .* failed: volume in use/);
    expect(log().some((c) => c.startsWith("container run"))).toBe(false);
    expect(done()).toBe(false);
  });

  it("deletes the new volume when the restore fails, and copies again on the next try", async () => {
    scene("docker-volume", "restore-fails");
    await expect(startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true)).rejects.toThrow(/restore broke/);
    expect(log()).toContain("container stop skynet-local-postgres");
    expect(log().at(-1)).toBe(`container volume delete ${PG_VOLUME}`);
    expect(fs.existsSync(path.join(dir, "migrate"))).toBe(false);
    expect(done()).toBe(false);
    fs.rmSync(path.join(dir, "restore-fails"));
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    expect(log().some((c) => c.includes("pg_restore"))).toBe(true);
    expect(done()).toBe(true);
  });

  it("stopped Docker after an earlier install: notice once, starts empty, and copies later when Docker runs", async () => {
    await expect(startPostgresWithMigration(ctx, stopped(), dir, 55432, "pw", true)).rejects.toMatchObject({
      kind: "copy_docker_stopped",
    });
    expect(fs.readFileSync(path.join(dir, MIGRATE_WARNED_FILE), "utf8")).toBe("copy_docker_stopped");
    await startPostgresWithMigration(ctx, stopped(), dir, 55432, "pw", true);
    expect(log().some((c) => c.startsWith("container run"))).toBe(true);
    expect(log().some((c) => c.startsWith("docker"))).toBe(false);
    expect(done()).toBe(false);
    await startPostgresWithMigration(ctx, stopped(), dir, 55432, "pw", true);
    expect(done()).toBe(false);
    scene("docker-volume");
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    expect(log()).toContain(`container volume delete ${PG_VOLUME}`);
    expect(log().some((c) => c.includes("pg_restore"))).toBe(true);
    expect(done()).toBe(true);
  });

  it("gives a first install with stopped Docker no notice, and settles it before the start", async () => {
    scene("start-pg-fails");
    await expect(startPostgresWithMigration(ctx, stopped(), dir, 55432, "pw", false)).rejects.toThrow();
    expect(done()).toBe(true);
    fs.rmSync(path.join(dir, "start-pg-fails"));
    // The failed first start created secrets, so the next launch looks like an earlier install.
    await startPostgresWithMigration(ctx, stopped(), dir, 55432, "pw", true);
    expect(fs.existsSync(path.join(dir, MIGRATE_WARNED_FILE))).toBe(false);
    expect(log().some((c) => c.startsWith("docker"))).toBe(false);
  });

  it("without Docker after an earlier install: notice once, starts empty, and copies later when Docker runs", async () => {
    const notice = startPostgresWithMigration(ctx, none(), dir, 55432, "pw", true);
    await expect(notice).rejects.toBeInstanceOf(MigrationNoticeError);
    await expect(notice).rejects.toMatchObject({ kind: "copy_docker_missing" });
    await startPostgresWithMigration(ctx, none(), dir, 55432, "pw", true);
    expect(log().some((c) => c.startsWith("container run"))).toBe(true);
    expect(done()).toBe(false);
    scene("docker-volume");
    clearCalls();
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    expect(log()).toContain(`container volume delete ${PG_VOLUME}`);
    expect(log().some((c) => c.includes("pg_restore"))).toBe(true);
    expect(done()).toBe(true);
  });

  it("starts empty and settles on a first install without Docker", async () => {
    await startPostgresWithMigration(ctx, none(), dir, 55432, "pw", false);
    expect(log().some((c) => c.startsWith("container run"))).toBe(true);
    expect(done()).toBe(true);
  });

  it("never touches Docker when SKYNET_DESKTOP_PG_VOLUME is set", async () => {
    vi.stubEnv("SKYNET_DESKTOP_PG_VOLUME", "skynet-test-pg");
    scene("docker-volume");
    await startPostgresWithMigration(ctx, running(), dir, 55432, "pw", true);
    expect(log().some((c) => c.startsWith("docker"))).toBe(false);
    expect(log().find((c) => c.startsWith("container run"))).toContain("-v skynet-test-pg:/var/lib/postgresql/data");
    expect(done()).toBe(false);
  });
});
