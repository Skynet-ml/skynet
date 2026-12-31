import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";

const desktop = path.join(__dirname, "..");
let root: string;
beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-release-"));
  // Fakes: a release script that goes on must not reach a real program.
  for (const name of ["security", "aws", "npm", "npx", "xcrun", "codesign"]) {
    const body = name === "security" ? `echo '1) ABC "Developer ID Application: Test (ABCDE12345)"'` : `echo "fake ${name} ran"; exit 9`;
    fs.writeFileSync(path.join(root, name), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  }
  fs.writeFileSync(path.join(root, "image.tar"), "");
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

const env = (more: Record<string, string>) => ({ PATH: `${root}:/usr/bin:/bin`, HOME: root, ...more });
const NAMES = /SKYNET_ENGINE_BUILD_T3.*SKYNET_ENGINE_BUILD_NODE/;
const missing: Record<string, string>[] = [{}, { SKYNET_ENGINE_BUILD_T3: "/t3" }, { SKYNET_ENGINE_BUILD_NODE: "/node", SKYNET_ENGINE_BUILD_T3: "" }];

it.runIf(process.platform === "darwin").each(missing)("release-mac.mjs stops before the build without the chat engine: %j", (engine) => {
  const ran = spawnSync(process.execPath, [path.join(desktop, "scripts/release-mac.mjs"), "1.0.0"], {
    encoding: "utf8",
    env: env({ APPLE_KEYCHAIN_PROFILE: "test", SKYNET_SANDBOX_IMAGE_DIR: root, DESKTOP_RELEASES_BUCKET: "test", ...engine }),
  });
  expect(ran.status).toBe(1);
  expect(ran.stderr).toMatch(NAMES);
  expect(ran.stdout).toBe("");
});

it.runIf(process.platform !== "win32").each(missing)("the release job of desktop.yml stops before the build without the chat engine: %j", (engine) => {
  const release = fs.readFileSync(path.join(desktop, "../.github/workflows/desktop.yml"), "utf8").split("\n  release:\n")[1];
  const run = /- name: Build\n[^]*?run: \|\n([^]*?)\n {6}- /.exec(release)?.[1] as string;
  expect(run).toContain("npm run build");
  const ran = spawnSync("bash", ["-e", "-c", run], { cwd: root, encoding: "utf8", env: env(engine) });
  expect(ran.status).toBe(1);
  expect(ran.stdout).toMatch(/^::error::/);
  expect(ran.stdout).toMatch(NAMES);
  expect(ran.stdout).not.toContain("fake npm ran");
});
