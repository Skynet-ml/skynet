import { execFileSync, execSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { foreignBinaries, pruneForeignPrebuilds } from "../scripts/prune-prebuilds.mjs";
import { installPiLauncher, piEnv, piLauncher } from "../src/main/pi";

let dir: string;

beforeEach(() => {
  // A space and a quote, as in "Application Support" and a user name with an apostrophe.
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet pi's-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

/** Stage a fake Pi CLI and a fake Node that prints its node-mode flag and its arguments. */
function stage(): { resources: string; node: string; cli: string } {
  const resources = path.join(dir, "Resources");
  const cli = path.join(resources, "pi", "node_modules", "@earendil-works", "pi-coding-agent", "dist", "bundle", "cli.js");
  fs.mkdirSync(path.dirname(cli), { recursive: true });
  fs.writeFileSync(cli, "");
  const node = path.join(dir, "Skynet Helper");
  fs.writeFileSync(node, '#!/bin/sh\necho "mode=$ELECTRON_RUN_AS_NODE"\nfor arg in "$@"; do echo "$arg"; done\n', { mode: 0o755 });
  return { resources, node, cli };
}

describe("installPiLauncher", () => {
  it.skipIf(process.platform === "win32")("runs the bundled CLI with the app's Node and passes every argument", () => {
    const { resources, node, cli } = stage();
    const launcher = installPiLauncher(resources, path.join(dir, "bin"), node);
    expect(launcher).toBe(path.join(dir, "bin", "pi"));
    const out = execFileSync(launcher as string, ["--mode", "rpc", "a b"], { encoding: "utf8", env: {} });
    expect(out.trim().split("\n")).toEqual([
      "mode=1",
      "--import",
      "data:text/javascript,delete process.env.ELECTRON_RUN_AS_NODE",
      cli,
      "--mode",
      "rpc",
      "a b",
    ]);
  });

  // This runs under plain Node. The same check with the built app's Skynet Helper
  // (dist/mac-arm64/Skynet.app) printed cli=unset and child=unset (SKY-1343).
  it.skipIf(process.platform === "win32")("hides node mode from the CLI and from the commands it runs", () => {
    const { resources, cli } = stage();
    fs.writeFileSync(
      cli,
      [
        'const { execFileSync } = require("node:child_process");',
        'console.log(`cli=${process.env.ELECTRON_RUN_AS_NODE ?? "unset"}`);',
        'process.stdout.write(execFileSync("/bin/sh", ["-c", "echo child=${ELECTRON_RUN_AS_NODE-unset}"], { encoding: "utf8" }));',
      ].join("\n"),
    );
    const launcher = installPiLauncher(resources, path.join(dir, "bin"), process.execPath);
    const out = execFileSync(launcher as string, [], { encoding: "utf8", env: {} });
    expect(out.trim().split("\n")).toEqual(["cli=unset", "child=unset"]);
  });

  it("writes a .cmd file for Windows that keeps % signs and refuses a quote", () => {
    expect(piLauncher("C:\\a 100%\\Skynet.exe", "C:\\pi\\cli.js", "data:x", "win32").split("\r\n")).toEqual([
      "@echo off",
      "setlocal DisableDelayedExpansion",
      '"%SystemRoot%\\System32\\chcp.com" 65001 >nul',
      'set "ELECTRON_RUN_AS_NODE=1"',
      '"C:\\a 100%%\\Skynet.exe" --import "data:x" "C:\\pi\\cli.js" %*',
      "",
    ]);
    expect(() => piLauncher('C:\\a"b', "cli.js", "data:x", "win32")).toThrow(/quote/);
  });

  it.runIf(process.platform === "win32")("[Windows] starts the CLI with arguments that contain spaces, out of node mode", () => {
    dir = path.join(dir, "ש 100%");
    const { resources, cli } = stage();
    fs.writeFileSync(
      cli,
      [
        'const { execFileSync } = require("node:child_process");',
        'const child = execFileSync(process.execPath, ["-p", "process.env.ELECTRON_RUN_AS_NODE ?? null"], { encoding: "utf8" }).trim();',
        "console.log(JSON.stringify([process.env.ELECTRON_RUN_AS_NODE ?? null, child, process.argv.slice(2)]));",
      ].join("\n"),
    );
    const launcher = installPiLauncher(resources, path.join(dir, "bin"), process.execPath);
    expect(launcher).toBe(path.join(dir, "bin", "pi.cmd"));
    const out = execSync(`"${launcher}" --mode rpc "a b"`, { encoding: "utf8", env: { SystemRoot: process.env.SystemRoot } });
    expect(JSON.parse(out)).toEqual([null, "null", ["--mode", "rpc", "a b"]]);
    dir = path.dirname(dir);
  }, 30_000);

  it("installs no launcher on Windows in a folder that cmd.exe would split", () => {
    const { resources, node } = stage();
    for (const user of ["R&D", "a^b", "a,b", "a;b", "a=b"]) {
      const bin = path.join(dir, user, "bin");
      fs.mkdirSync(bin, { recursive: true });
      fs.writeFileSync(path.join(bin, "pi.cmd"), "old");
      expect(installPiLauncher(resources, bin, node, "win32"), user).toBeNull();
      expect(fs.readdirSync(bin), user).toEqual([]);
    }
    expect(installPiLauncher(resources, path.join(dir, "a b", "bin"), node, "win32")).toBe(path.join(dir, "a b", "bin", "pi.cmd"));
    expect(installPiLauncher(resources, path.join(dir, "R&D", "bin"), node, "darwin")).toBe(path.join(dir, "R&D", "bin", "pi"));
  });

  it("deletes an old launcher and returns null when the app has no bundled Pi", () => {
    const bin = path.join(dir, "bin");
    fs.mkdirSync(bin);
    const name = process.platform === "win32" ? "pi.cmd" : "pi";
    fs.writeFileSync(path.join(bin, name), "old");
    expect(installPiLauncher(path.join(dir, "Resources"), bin, "/usr/bin/false")).toBeNull();
    expect(fs.existsSync(path.join(bin, name))).toBe(false);
  });
});

describe("piEnv", () => {
  it("puts the launcher folder first on PATH and sets PI_BINARY", () => {
    expect(piEnv("/data/bin/pi", "/usr/bin:/bin", "darwin")).toEqual({ PATH: "/data/bin:/usr/bin:/bin", PI_BINARY: "/data/bin/pi" });
  });

  it("keeps PATH and unsets PI_BINARY when there is no launcher", () => {
    expect(piEnv(null, "/data/bin:/usr/bin")).toEqual({ PATH: "/data/bin:/usr/bin", PI_BINARY: undefined });
  });

  it("moves the launcher folder to the front when PATH already has it", () => {
    expect(piEnv("/data/bin/pi", "/opt/pi:/data/bin:/usr/bin", "darwin").PATH).toBe("/data/bin:/opt/pi:/usr/bin");
  });
});

describe("piEnv on Windows", () => {
  it("joins with ; and finds the launcher folder", () => {
    expect(piEnv("C:\\data\\bin\\pi.cmd", "C:\\x;C:\\data\\bin", "win32")).toEqual({ PATH: "C:\\data\\bin;C:\\x", PI_BINARY: "C:\\data\\bin\\pi.cmd" });
  });
});

describe("pruneForeignPrebuilds", () => {
  /** Write a fake package with one native module for each target under `<pkg>/prebuilds`. */
  function prebuilds(pkg: string, targets: string[]): string {
    fs.mkdirSync(path.join(dir, "node_modules", pkg), { recursive: true });
    fs.writeFileSync(path.join(dir, "node_modules", pkg, "package.json"), "{}");
    const root = path.join(dir, "node_modules", pkg, "prebuilds");
    for (const target of targets) {
      fs.mkdirSync(path.join(root, target), { recursive: true });
      fs.writeFileSync(path.join(root, target, "native.node"), "");
    }
    return root;
  }

  it("keeps only the Mac builds that hold arm64", () => {
    const root = prebuilds("tui", ["darwin-arm64", "darwin-x64+arm64", "darwin-x64", "linux-x64", "win32-x64"]);
    pruneForeignPrebuilds(path.join(dir, "node_modules"));
    expect(fs.readdirSync(root).sort()).toEqual(["darwin-arm64", "darwin-x64+arm64"]);
  });

  it("keeps a package whose Mac build is in another prebuilds folder", () => {
    const linux = prebuilds(path.join("tui", "native", "linux"), ["linux-x64"]);
    const mac = prebuilds(path.join("tui", "native", "darwin"), ["darwin-arm64"]);
    fs.writeFileSync(path.join(dir, "node_modules", "tui", "package.json"), "{}");
    fs.rmSync(path.join(dir, "node_modules", "tui", "native", "linux", "package.json"));
    fs.rmSync(path.join(dir, "node_modules", "tui", "native", "darwin", "package.json"));
    pruneForeignPrebuilds(path.join(dir, "node_modules"));
    expect([fs.readdirSync(linux), fs.readdirSync(mac)]).toEqual([[], ["darwin-arm64"]]);
  });

  it("fails when a package has no arm64 Mac build", () => {
    prebuilds("tui", ["darwin-arm64"]);
    prebuilds("linux-only", ["linux-x64", "win32-x64", "darwin-x64"]);
    expect(() => pruneForeignPrebuilds(path.join(dir, "node_modules"))).toThrow(/linux-only.*no arm64 Mac build/);
  });
});

describe("foreignBinaries", () => {
  /** Write a file that starts with these bytes. */
  function binary(name: string, bytes: number[]): void {
    fs.mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
    fs.writeFileSync(path.join(dir, name), Buffer.from([...bytes, ...Array(64).fill(0)]));
  }

  it("flags every ELF and non-arm64 Mach-O file and passes arm64 Mach-O and WebAssembly", () => {
    binary("a/arm64.node", [0xcf, 0xfa, 0xed, 0xfe, 0x0c, 0x00, 0x00, 0x01]);
    binary("a/x64.node", [0xcf, 0xfa, 0xed, 0xfe, 0x07, 0x00, 0x00, 0x01]);
    binary("b/linux.node", [0x7f, 0x45, 0x4c, 0x46, 0x02, 0x01, 0x01, 0x00]);
    binary("b/crypto.so", [0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00]);
    // A universal file with an x86_64 slice and an arm64 slice.
    binary("c/universal.node", [0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 2, 0x01, 0, 0, 0x07, ...Array(16).fill(0), 0x01, 0, 0, 0x0c]);
    fs.writeFileSync(path.join(dir, "c", "notes.txt"), "plain text");
    expect(foreignBinaries(dir).sort()).toEqual([path.join("a", "x64.node"), path.join("b", "linux.node")]);
  });

  it("flags a 32-bit or 64-bit universal file only when it has no arm64 slice", () => {
    const x64 = [0x01, 0, 0, 0x07];
    const arm64 = [0x01, 0, 0, 0x0c];
    // fat_arch entries are 20 bytes and fat_arch_64 entries are 32 bytes; each starts with the CPU type.
    binary("fat32/with.node", [0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 2, ...x64, ...Array(16).fill(0), ...arm64]);
    binary("fat32/without.node", [0xca, 0xfe, 0xba, 0xbe, 0, 0, 0, 1, ...x64]);
    binary("fat64/with.node", [0xca, 0xfe, 0xba, 0xbf, 0, 0, 0, 2, ...x64, ...Array(28).fill(0), ...arm64]);
    binary("fat64/without.node", [0xca, 0xfe, 0xba, 0xbf, 0, 0, 0, 1, ...x64]);
    expect(foreignBinaries(dir).sort()).toEqual([path.join("fat32", "without.node"), path.join("fat64", "without.node")]);
  });

  it.skipIf(process.platform === "win32")("names the file that it cannot read", () => {
    binary("locked/secret.node", [0x7f, 0x45, 0x4c, 0x46]);
    fs.chmodSync(path.join(dir, "locked", "secret.node"), 0o000);
    expect(() => foreignBinaries(dir)).toThrow(/^cannot read locked\/secret\.node: EACCES/);
  });
});
