import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  childPath,
  CLI_IDS,
  compareVersions,
  containerBin,
  FAKE_CLI_DIR_ENV,
  findExecutable,
  meetsFloor,
  MIN_VERSIONS,
  parseVersion,
  probeCli,
  probeClis,
  probeDocker,
  searchDirs,
  type Runner,
} from "../src/main/cli-detect";

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-cli-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

function fake(name: string, script: string): string {
  const file = path.join(dir, name);
  fs.writeFileSync(file, `#!/bin/sh\n${script}\n`, { mode: 0o755 });
  return file;
}

describe("version parsing and comparison", () => {
  it("extracts the version from real --version outputs", () => {
    expect(parseVersion("2.1.306 (Claude Code)")).toBe("2.1.306");
    expect(parseVersion("codex-cli 0.157.0")).toBe("0.157.0");
    expect(parseVersion("v0.231.0\n")).toBe("0.231.0");
    expect(parseVersion("unknown")).toBeNull();
  });

  it("compares numerically, not as strings", () => {
    expect(compareVersions("0.160.0", "0.157.0")).toBe(1);
    expect(compareVersions("0.99.0", "0.160.0")).toBe(-1);
    expect(compareVersions("2.1.226", "2.1.226")).toBe(0);
    expect(compareVersions("10.0.0", "9.9.9")).toBe(1);
  });

  it("checks the version floors", () => {
    expect(meetsFloor("2.1.306", MIN_VERSIONS.claude)).toBe(true);
    expect(meetsFloor("0.157.0", MIN_VERSIONS.codex)).toBe(false);
    expect(meetsFloor("0.160.0", MIN_VERSIONS.codex)).toBe(true);
    expect(meetsFloor(null, MIN_VERSIONS.codex)).toBe(false);
  });

  it("keeps the floors in step with backend MIN_VERSIONS", () => {
    expect(MIN_VERSIONS).toEqual({ claude: "2.1.226", codex: "0.160.0" });
    expect(CLI_IDS).toEqual(["claude", "codex"]);
  });
});

describe("search paths", () => {
  it("uses only the fake directory when it is set", () => {
    const env = { [FAKE_CLI_DIR_ENV]: dir, HOME: "/Users/x" };
    expect(searchDirs("/opt/homebrew/bin:/usr/bin", env)).toEqual([dir]);
    expect(childPath("/usr/bin", env)).toBe(`${dir}:/usr/bin`);
  });

  it("uses the bundled container CLI unless the fake directory is set", () => {
    const bundled = "/Applications/Skynet.app/Contents/Resources/container/bin/container";
    expect(containerBin(bundled, { HOME: "/Users/x" })).toBe(bundled);
    expect(containerBin(bundled, { [FAKE_CLI_DIR_ENV]: dir })).toBe(path.join(dir, "container"));
  });

  it("adds Homebrew and Docker Desktop locations to the login PATH", () => {
    const dirs = searchDirs("/usr/bin:/bin", { HOME: "/Users/x" });
    expect(dirs.slice(0, 2)).toEqual(["/usr/bin", "/bin"]);
    expect(dirs).toContain("/opt/homebrew/bin");
    expect(dirs).toContain("/Users/x/.docker/bin");
    expect(new Set(dirs).size).toBe(dirs.length);
  });

  it("finds only executable files", () => {
    fs.writeFileSync(path.join(dir, "codex"), "not executable", { mode: 0o644 });
    fs.mkdirSync(path.join(dir, "claude"));
    expect(findExecutable("codex", [dir])).toBeNull();
    expect(findExecutable("claude", [dir])).toBeNull();
    const docker = fake("docker", "echo 1.0.0");
    expect(findExecutable("docker", ["/nonexistent", dir])).toBe(docker);
  });
});

describe("probeCli with fake binaries", () => {
  it("reports a missing CLI", async () => {
    const status = await probeCli("codex", [dir], {});
    expect(status).toMatchObject({ path: null, version: null, versionOk: false });
  });

  it("reports a CLI below and at its floor", async () => {
    fake("codex", 'echo "codex-cli 0.157.0"');
    expect(await probeCli("codex", [dir], {})).toMatchObject({ version: "0.157.0", versionOk: false });
    fake("claude", 'echo "2.1.306 (Claude Code)"');
    expect(await probeCli("claude", [dir], {})).toMatchObject({ path: path.join(dir, "claude"), version: "2.1.306", versionOk: true });
  });

  it("probes only claude and codex, never droid", async () => {
    fake("droid", "exit 0");
    const ran: string[] = [];
    const runner: Runner = async (file) => {
      ran.push(path.basename(file));
      return { code: 0, stdout: "1.0.0", stderr: "" };
    };
    const statuses = await probeClis([dir], {}, runner);
    expect(statuses.map((s) => s.id)).toEqual(["claude", "codex"]);
    expect(ran).not.toContain("droid");
  });

  it("probes with only the allowed environment", async () => {
    fake("claude", "echo 2.1.300");
    const seen: Record<string, string>[] = [];
    const runner: Runner = async (_file, _args, env) => {
      seen.push(env);
      return { code: 0, stdout: "2.1.300", stderr: "" };
    };
    await probeClis(
      [dir],
      {
        ANTHROPIC_API_KEY: "sk-test",
        ANTHROPIC_PROFILE: "work",
        OPENAI_API_KEY: "sk-test",
        FACTORY_API_KEY: "fk-test",
        NODE_OPTIONS: "--require /tmp/x.js",
        HOME: "/Users/x",
      },
      runner,
    );
    expect(seen.length).toBeGreaterThan(0);
    for (const env of seen) expect(env).toEqual({ HOME: "/Users/x" });
  });
});

describe("probeDocker", () => {
  it("reports missing, stopped and running Docker", async () => {
    expect(await probeDocker([dir], {})).toEqual({ path: null, running: false, error: null });
    fake("docker", 'echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock." >&2; exit 1');
    expect(await probeDocker([dir], {})).toMatchObject({ running: false, error: expect.stringContaining("Cannot connect") });
    fake("docker", "echo 29.0.0");
    expect(await probeDocker([dir], {})).toMatchObject({ running: true, error: null });
  });
});
