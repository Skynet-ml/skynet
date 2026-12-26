import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  childPath,
  containerBin,
  FAKE_CLI_DIR_ENV,
  findExecutable,
  probeDocker,
  searchDirs,
  type Runner,
} from "../src/main/cli-detect";
import { executableName } from "../src/main/platform";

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

describe("search paths", () => {
  it("uses only the fake directory when it is set", () => {
    const env = { [FAKE_CLI_DIR_ENV]: dir, HOME: "/Users/x" };
    expect(searchDirs("/opt/homebrew/bin:/usr/bin", env, "darwin")).toEqual([dir]);
    expect(childPath("/usr/bin", env, "darwin")).toBe(`${dir}:/usr/bin`);
  });

  it("uses the bundled container CLI unless the fake directory is set", () => {
    const bundled = "/Applications/Skynet.app/Contents/Resources/container/bin/container";
    expect(containerBin(bundled, { HOME: "/Users/x" })).toBe(bundled);
    expect(containerBin(bundled, { [FAKE_CLI_DIR_ENV]: dir })).toBe(path.join(dir, "container"));
  });

  it("adds Homebrew and Docker Desktop locations to the login PATH", () => {
    const dirs = searchDirs("/usr/bin:/bin", { HOME: "/Users/x" }, "darwin");
    expect(dirs.slice(0, 2)).toEqual(["/usr/bin", "/bin"]);
    expect(dirs).toContain("/opt/homebrew/bin");
    expect(dirs).toContain("/Users/x/.docker/bin");
    expect(new Set(dirs).size).toBe(dirs.length);
  });

  it("adds the Windows install folders to the Windows PATH", () => {
    const env = { USERPROFILE: "C:\\Users\\x", APPDATA: "C:\\Users\\x\\AppData\\Roaming", LOCALAPPDATA: "C:\\Users\\x\\AppData\\Local" };
    expect(searchDirs("C:\\Windows\\System32;C:\\Docker\\bin", env, "win32")).toEqual([
      "C:\\Windows\\System32",
      "C:\\Docker\\bin",
      "C:\\Users\\x\\.local\\bin",
      "C:\\Users\\x\\AppData\\Roaming\\npm",
      "C:\\Users\\x\\AppData\\Local\\Microsoft\\WinGet\\Links",
    ]);
    expect(childPath("C:\\bin", { [FAKE_CLI_DIR_ENV]: "D:\\fake" }, "win32")).toBe("D:\\fake;C:\\bin");
  });

  it("finds only an .exe on Windows", () => {
    fake("docker", "");
    fake("docker.cmd", "");
    expect(findExecutable("docker", [dir], "win32")).toBeNull();
    const docker = fake("docker.exe", "");
    expect(findExecutable("docker", [dir], "win32")).toBe(docker);
  });

  it.skipIf(process.platform === "win32")("finds only executable files", () => {
    fs.writeFileSync(path.join(dir, "codex"), "not executable", { mode: 0o644 });
    fs.mkdirSync(path.join(dir, "claude"));
    expect(findExecutable("codex", [dir])).toBeNull();
    expect(findExecutable("claude", [dir])).toBeNull();
    const docker = fake("docker", "echo 1.0.0");
    expect(findExecutable("docker", ["/nonexistent", dir])).toBe(docker);
  });
});

describe("probeDocker", () => {
  it.skipIf(process.platform === "win32")("reports missing, stopped and running Docker", async () => {
    expect(await probeDocker([dir], {})).toEqual({ path: null, running: false, error: null });
    fake("docker", 'echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock." >&2; exit 1');
    expect(await probeDocker([dir], {})).toMatchObject({ running: false, error: expect.stringContaining("Cannot connect") });
    fake("docker", "echo 29.0.0");
    expect(await probeDocker([dir], {})).toMatchObject({ running: true, error: null });
  });

  it("probes with only the allowed environment", async () => {
    fake(executableName("docker"), "echo 29.0.0");
    const seen: Record<string, string>[] = [];
    const runner: Runner = async (_file, _args, env) => {
      seen.push(env);
      return { code: 0, stdout: "29.0.0", stderr: "" };
    };
    await probeDocker(
      [dir],
      {
        ANTHROPIC_API_KEY: "sk-test",
        OPENAI_API_KEY: "sk-test",
        NODE_OPTIONS: "--require /tmp/x.js",
        HOME: "/Users/x",
      },
      runner,
    );
    expect(seen).toEqual([{ HOME: "/Users/x" }]);
  });
});
