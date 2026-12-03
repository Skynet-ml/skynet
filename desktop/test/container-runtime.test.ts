import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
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
  MIGRATE_WARNED_FILE,
  migrationPlan,
  NeedDockerError,
  PG_VOLUME,
  PGDATA,
  startPostgres,
  startPostgresWithMigration,
} from "../src/main/postgres";
import { ensureSandboxImage, ImageMissingError } from "../src/main/sandbox-image";

/**
 * A fake `container` (and `docker`) CLI. It logs each call to calls.log and
 * answers from files in the state dir, so a test sets the scene with files.
 */
const FAKE = `#!/bin/sh
S="$FAKE_STATE"
printf '%s\\n' "$(basename "$0") $* pw=\${POSTGRES_PASSWORD:-} spw=\${SKYNET_PG_PASSWORD:-}" | tr -d '\\n' >> "$S/calls.log"; echo >> "$S/calls.log"
key() { echo "$1" | tr ':/' '__'; }
case "$(basename "$0") $1 $2" in
  "container system status") [ -f "$S/running" ] && exit 0; echo "apiserver is not running" >&2; exit 1 ;;
  "container system start") [ -f "$S/start-fails" ] && { echo "kernel download failed" >&2; exit 1; }; touch "$S/running" ;;
  "container image inspect")
    f="$S/image-$(key "$3")"; [ -f "$f" ] || { echo "not found" >&2; exit 1; }
    printf '[{"configuration":{"descriptor":{"digest":"%s"}}}]' "$(cat "$f")" ;;
  "container image load") cp "$S/load-digest" "$S/image-$(key "$(cat "$S/load-ref")")" ;;
  "container image list") cat "$S/images" 2>/dev/null ;;
  "container list --all") cat "$S/list.json" ;;
  "container volume inspect") [ -f "$S/volume-$3" ] || exit 1 ;;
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

  it("plans the copy only for a new volume", () => {
    expect(migrationPlan({ newVolumeExists: true, docker: RUNNING, warned: false })).toBe("none");
    expect(migrationPlan({ newVolumeExists: false, docker: RUNNING, warned: true })).toBe("copy");
    expect(migrationPlan({ newVolumeExists: false, docker: STOPPED, warned: false })).toBe("need_docker");
    expect(migrationPlan({ newVolumeExists: false, docker: STOPPED, warned: true })).toBe("none");
    expect(migrationPlan({ newVolumeExists: false, docker: NO_DOCKER, warned: false })).toBe("none");
  });

  it("asks once for Docker, then starts empty", async () => {
    const stopped = { status: { ...STOPPED, path: docker }, env: ctx.env };
    await expect(startPostgresWithMigration(ctx, stopped, dir, 55432, "pw")).rejects.toBeInstanceOf(NeedDockerError);
    expect(fs.existsSync(path.join(dir, MIGRATE_WARNED_FILE))).toBe(true);
    await startPostgresWithMigration(ctx, stopped, dir, 55432, "pw");
    expect(calls().some((c) => c.startsWith("container run"))).toBe(true);
    expect(calls().some((c) => c.startsWith("docker"))).toBe(false);
  });

  it("does nothing when the new volume exists", async () => {
    fs.writeFileSync(path.join(dir, `volume-${PG_VOLUME}`), "");
    await startPostgresWithMigration(ctx, { status: { ...RUNNING, path: docker }, env: ctx.env }, dir, 55432, "pw");
    expect(calls().some((c) => c.startsWith("docker"))).toBe(false);
  });

  it("starts empty when Docker has no old volume", async () => {
    await startPostgresWithMigration(ctx, { status: { ...RUNNING, path: docker }, env: ctx.env }, dir, 55432, "pw");
    const log = calls().map((c) => c.split(" pw=")[0]);
    expect(log).toContain(`docker volume inspect ${PG_VOLUME}`);
    expect(log.some((c) => c.includes("pg_dump"))).toBe(false);
    expect(log.some((c) => c.includes("pg_restore"))).toBe(false);
  });

  it("dumps from Docker, restores into the VM and deletes the dump", async () => {
    fs.writeFileSync(path.join(dir, "docker-volume"), "");
    await startPostgresWithMigration(ctx, { status: { ...RUNNING, path: docker }, env: ctx.env }, dir, 55432, "pw");
    const log = calls().map((c) => c.split(" pw=")[0]);
    const order = (prefix: string) => log.findIndex((c) => c.startsWith(prefix));
    expect(order("docker stop skynet-local-postgres")).toBeGreaterThan(-1);
    expect(order("docker exec skynet-migrate-postgres pg_dump")).toBeGreaterThan(order("docker run"));
    expect(order("docker cp")).toBeGreaterThan(order("docker exec skynet-migrate-postgres pg_dump"));
    expect(order("container run")).toBeGreaterThan(order("docker stop skynet-migrate-postgres"));
    expect(order("container copy")).toBeGreaterThan(order("container run"));
    expect(order("container exec skynet-local-postgres pg_restore")).toBeGreaterThan(order("container copy"));
    expect(fs.existsSync(path.join(dir, "migrate"))).toBe(false);
  });

  it("deletes the new volume when the restore fails, so the next try copies again", async () => {
    fs.writeFileSync(path.join(dir, "docker-volume"), "");
    fs.writeFileSync(path.join(dir, "restore-fails"), "");
    await expect(
      startPostgresWithMigration(ctx, { status: { ...RUNNING, path: docker }, env: ctx.env }, dir, 55432, "pw"),
    ).rejects.toThrow(/restore broke/);
    const log = calls().map((c) => c.split(" pw=")[0]);
    expect(log).toContain("container stop skynet-local-postgres");
    expect(log.at(-1)).toBe(`container volume delete ${PG_VOLUME}`);
    expect(fs.existsSync(path.join(dir, "migrate"))).toBe(false);
  });
});
