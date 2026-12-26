import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { installSandboxLauncher } from "../src/main/sandbox-runtime";

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet sandbox's-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

describe("installSandboxLauncher", () => {
  it("installs nothing on Windows, where the backend has no OS sandbox", () => {
    expect(installSandboxLauncher(dir, path.join(dir, "bin"), process.execPath, "win32")).toBeNull();
    expect(fs.existsSync(path.join(dir, "bin"))).toBe(false);
  });

  it.skipIf(process.platform === "win32")("runs the bundled CLI out of node mode, with the flag that keeps its arguments right in Electron", () => {
    const cli = path.join(dir, "sandbox-runtime", "node_modules", "@anthropic-ai", "sandbox-runtime", "dist", "cli.js");
    fs.mkdirSync(path.dirname(cli), { recursive: true });
    fs.writeFileSync(cli, "console.log(JSON.stringify([process.defaultApp, process.env.ELECTRON_RUN_AS_NODE ?? null, process.argv.slice(2)]));");
    const launcher = installSandboxLauncher(dir, path.join(dir, "bin"), process.execPath);
    expect(launcher).toBe(path.join(dir, "bin", "sandbox-runtime"));
    const out = execFileSync(launcher as string, ["--settings", "a b", "--", "true"], { encoding: "utf8", env: {} });
    expect(JSON.parse(out)).toEqual([true, null, ["--settings", "a b", "--", "true"]]);
  });

  it.skipIf(process.platform === "win32")("deletes an old launcher and returns null when the app has no bundle", () => {
    const old = path.join(dir, "bin", "sandbox-runtime");
    fs.mkdirSync(path.dirname(old));
    fs.writeFileSync(old, "old");
    expect(installSandboxLauncher(dir, path.join(dir, "bin"), "/usr/bin/false")).toBeNull();
    expect(fs.existsSync(old)).toBe(false);
  });
});
