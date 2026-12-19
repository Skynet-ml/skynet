import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { installPiLauncher } from "../src/main/pi";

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
  it("runs the bundled CLI with the app's Node and passes every argument", () => {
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

  it("hides node mode from the CLI and from the commands it runs", () => {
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

  it("deletes an old launcher and returns null when the app has no bundled Pi", () => {
    const bin = path.join(dir, "bin");
    fs.mkdirSync(bin);
    fs.writeFileSync(path.join(bin, "pi"), "old");
    expect(installPiLauncher(path.join(dir, "Resources"), bin, "/usr/bin/false")).toBeNull();
    expect(fs.existsSync(path.join(bin, "pi"))).toBe(false);
  });
});
