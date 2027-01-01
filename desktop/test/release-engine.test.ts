import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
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

const LICENCE = /@cursor\/sdk.*SKYNET_CURSOR_SDK_LICENCE_ACCEPTED=1/;
const engineSet = { SKYNET_ENGINE_BUILD_T3: "/t3", SKYNET_ENGINE_BUILD_NODE: "/node" };
const bundleSet = { SKYNET_ENGINE_BUNDLE: "/engine" };
const notAccepted: Record<string, string>[] = [engineSet, { ...engineSet, SKYNET_CURSOR_SDK_LICENCE_ACCEPTED: "0" }];

const releaseMac = (more: Record<string, string>) =>
  spawnSync(process.execPath, [path.join(desktop, "scripts/release-mac.mjs"), "1.0.0"], {
    encoding: "utf8",
    env: env({ APPLE_KEYCHAIN_PROFILE: "test", SKYNET_SANDBOX_IMAGE_DIR: root, DESKTOP_RELEASES_BUCKET: "test", ...more }),
  });
const step = (file: string, name: string) => {
  const run = new RegExp(`- name: ${name}\\n[^]*?run: \\|\\n([^]*?)\\n {4,6}- `).exec(file)?.[1];
  expect(run, name).toBeTruthy();
  return run as string;
};
const workflow = fs.readFileSync(path.join(desktop, "../.github/workflows/desktop.yml"), "utf8");
const job = (name: string) => workflow.split(`\n  ${name}:\n`)[1].split(/\n {2}[a-z0-9-]+:\n/)[0];
const releaseJob = (more: Record<string, string>) => {
  const run = step(job("release"), "Build");
  expect(run).toContain("npm run build");
  return spawnSync("bash", ["-e", "-c", run], { cwd: root, encoding: "utf8", env: env(more) });
};

it.runIf(process.platform === "darwin").each(missing)("release-mac.mjs stops before the build without the chat engine: %j", (engine) => {
  const ran = releaseMac(engine);
  expect(ran.status).toBe(1);
  expect(ran.stderr).toMatch(NAMES);
  expect(ran.stdout).toBe("");
});

it.runIf(process.platform !== "win32").each([{}, { SKYNET_ENGINE_BUNDLE: "" }, engineSet] as Record<string, string>[])("the release job of desktop.yml stops before the build without the chat engine: %j", (engine) => {
  const ran = releaseJob(engine);
  expect(ran.status).toBe(1);
  expect(ran.stdout).toMatch(/^::error::/);
  expect(ran.stdout).toContain("SKYNET_ENGINE_BUNDLE");
  expect(ran.stdout).not.toContain("fake npm ran");
});

it.runIf(process.platform === "darwin").each(notAccepted)("release-mac.mjs stops until a person accepts the Cursor licence: %j", (more) => {
  const ran = releaseMac(more);
  expect(ran.status).toBe(1);
  expect(ran.stderr).toMatch(LICENCE);
  expect(ran.stdout).toBe("");
});

it.runIf(process.platform !== "win32").each([bundleSet, { ...bundleSet, SKYNET_CURSOR_SDK_LICENCE_ACCEPTED: "0" }] as Record<string, string>[])("the release job stops until a person accepts the Cursor licence: %j", (more) => {
  const ran = releaseJob(more);
  expect(ran.status).toBe(1);
  expect(ran.stdout).toMatch(/^::error::/);
  expect(ran.stdout).toMatch(LICENCE);
  expect(ran.stdout).not.toContain("fake npm ran");
});

it.runIf(process.platform !== "win32")("the release job starts the build after both checks pass", () => {
  expect(releaseJob({ ...bundleSet, SKYNET_CURSOR_SDK_LICENCE_ACCEPTED: "1" }).stdout).toContain("fake npm ran");
});

it("keeps T3's build away from the job that can write and has the secrets", () => {
  expect(job("release")).toMatch(/permissions:\n {6}contents: write\n/);
  expect(job("release")).not.toContain("actions/chat-engine");
  expect(job("release")).toContain("ENGINE_SHA256: ${{ needs.engine.outputs.sha256 }}");
  expect(job("engine")).toMatch(/permissions:\n {6}contents: read\n/);
  for (const name of ["engine", "build", "windows", "linux"]) {
    expect(job(name), name).toContain("uses: ./.github/actions/chat-engine\n");
    expect(job(name), name).not.toMatch(/secrets\.|: write/);
  }
  for (const name of ["engine", "build", "windows", "linux", "sign", "release"]) {
    expect(job(name), name).toContain("uses: actions/checkout@v4\n        with:\n          persist-credentials: false\n");
  }
});

it.runIf(process.platform !== "win32")("the release job unpacks only the chat engine that the engine job made", () => {
  const sh = (run: string, more: Record<string, string>) =>
    spawnSync("bash", ["-e", "-c", run], { cwd: root, encoding: "utf8", env: env({ RUNNER_TEMP: root, GITHUB_OUTPUT: path.join(root, "output"), GITHUB_ENV: path.join(root, "env"), ...more }) });
  fs.mkdirSync(path.join(root, "desktop/stage/engine"), { recursive: true });
  fs.writeFileSync(path.join(root, "desktop/stage/engine/node"), "", { mode: 0o755 });
  fs.writeFileSync(path.join(root, "desktop/stage/engine/engine.json"), JSON.stringify({ databaseMigration: 42 }));
  expect(sh(step(job("engine"), "Pack the chat engine"), {}).status).toBe(0);
  const [, sha] = /^sha256=([0-9a-f]{64})\nmigration=42\n$/.exec(fs.readFileSync(path.join(root, "output"), "utf8")) ?? [];
  fs.mkdirSync(path.join(root, "chat-engine"));
  fs.renameSync(path.join(root, "engine.tar"), path.join(root, "chat-engine/engine.tar"));

  const unpack = step(job("release"), "Check and unpack the chat engine");
  for (const wrong of ["", "0".repeat(64)]) {
    const ran = sh(unpack, { ENGINE_SHA256: wrong });
    expect(ran.status).toBe(1);
    expect(ran.stdout).toMatch(/^::error::/);
  }
  expect(fs.existsSync(path.join(root, "chat-engine/engine"))).toBe(false);
  expect(sh(unpack, { ENGINE_SHA256: sha }).status).toBe(0);
  expect(fs.statSync(path.join(root, "chat-engine/engine/node")).mode & 0o111).toBe(0o111);
  expect(fs.readFileSync(path.join(root, "env"), "utf8")).toMatch(/^SKYNET_ENGINE_BUNDLE=.*\/chat-engine\/engine\n$/);
});

it("gives the key of the updates to one step of a job that builds nothing", () => {
  const sign = job("sign");
  expect(sign).toContain("if: startsWith(github.ref, 'refs/tags/desktop-v')\n");
  expect(sign).toContain("needs: [engine, build, windows, linux]\n");
  expect(sign).toContain("environment: desktop-update-signing\n");
  expect(sign).toMatch(/permissions:\n {6}contents: read\n/);
  expect(sign.replace(/^ *#.*$/gm, "")).not.toMatch(/\bnpm\b|\bnpx\b|cache:|chat-engine/);
  expect(workflow.match(/secrets\.SKYNET_UPDATE_SIGNING_KEY/g)).toHaveLength(1);
  expect(sign.split("- name: Sign the update feeds\n")[1]).toContain("secrets.SKYNET_UPDATE_SIGNING_KEY");
  expect(sign.indexOf("Check that the build jobs made these files")).toBeLessThan(sign.indexOf("Sign the update feeds"));
  expect(job("release")).toMatch(/needs: \[.*\bsign\b.*\]/);
});

it("loads only built-in modules of Node in the step that has the key", () => {
  const imports = (file: string): string[] =>
    [...fs.readFileSync(path.join(desktop, "scripts", file), "utf8").matchAll(/(?:\bfrom\s+|\bimport\s*\(?\s*|\brequire\()["']([^"']+)["']/g)]
      .flatMap(([, name]) => (name.startsWith("./") ? [name, ...imports(name)] : [name]));
  const names = imports("release-feed.mjs");
  expect(names).toContain("./release-database.mjs");
  expect(names.filter((name) => !name.startsWith("node:") && name !== "./release-database.mjs")).toEqual([]);
});

it.runIf(process.platform !== "win32").each([["sign", "Sign the update feeds"], ["release", "Create the draft release"]])("the job %s stops before \"%s\" when an installer is not the one that its build job made", (name, next) => {
  const dist = path.join(root, "desktop/dist");
  fs.mkdirSync(dist, { recursive: true });
  fs.cpSync(path.join(desktop, "scripts/check-installers.sh"), path.join(root, "desktop/scripts/check-installers.sh"));
  const files = { EXE_SHA256: "win-x64.exe", APPIMAGE_SHA256: "linux-x86_64.AppImage", DEB_SHA256: "linux-amd64.deb" };
  for (const end of Object.values(files)) fs.writeFileSync(path.join(dist, `Skynet-1.2.3-${end}`), end);
  const sh = (run: string, more: Record<string, string>) =>
    spawnSync("bash", ["-e", "-c", run], { cwd: dist, encoding: "utf8", env: env({ PATH: `${root}:/usr/bin:/bin:/sbin`, GITHUB_REF_NAME: "desktop-v1.2.3", GITHUB_OUTPUT: path.join(root, "output"), ...more }) });
  expect(sh(step(job("windows"), "Take the digest of the installer"), {}).status).toBe(0);
  expect(sh(step(job("linux"), "Take the digests of the packages"), {}).status).toBe(0);
  const made = Object.fromEntries(fs.readFileSync(path.join(root, "output"), "utf8").trim().split("\n").map((line) => line.split("=")));
  const good = { EXE_SHA256: made.exe, APPIMAGE_SHA256: made.appimage, DEB_SHA256: made.deb };
  const title = "Check that the build jobs made these files";
  const check = step(job(name), title);
  for (const [variable, output] of [["EXE_SHA256", "windows.outputs.exe"], ["APPIMAGE_SHA256", "linux.outputs.appimage"], ["DEB_SHA256", "linux.outputs.deb"]])
    expect(job(name).split(title)[1]).toContain(`${variable}: \${{ needs.${output} }}\n`);
  expect(job(name).lastIndexOf("actions/download-artifact")).toBeLessThan(job(name).indexOf(title));
  expect(job(name).indexOf(title)).toBeLessThan(job(name).indexOf(`- name: ${next}`));
  expect(sh(check, good).status).toBe(0);
  for (const [variable, end] of Object.entries(files)) {
    for (const wrong of ["", "0".repeat(64)]) {
      const ran = sh(check, { ...good, [variable]: wrong });
      expect(ran.status, variable).toBe(1);
      expect(ran.stdout).toContain(`::error::Skynet-1.2.3-${end} is not the file`);
    }
  }
  fs.appendFileSync(path.join(dist, "Skynet-1.2.3-linux-amd64.deb"), "x");
  expect(sh(check, good).status).toBe(1);
});

it.runIf(process.platform !== "win32")("the action takes only the Node archive that engine/pin.json names", () => {
  const run = step(fs.readFileSync(path.join(desktop, "../.github/actions/chat-engine/action.yml"), "utf8"), "Get T3 and Node");
  const bytes = "fake archive";
  const get = (sha: string) => {
    fs.mkdirSync(path.join(root, "desktop/engine"), { recursive: true });
    fs.writeFileSync(path.join(root, "desktop/engine/pin.json"), JSON.stringify({ t3Commit: "c", nodeVersion: "1.2.3", nodeSha256: { "linux-x64": sha } }));
    // Fakes: the step must not reach the network or change Rust.
    fs.writeFileSync(path.join(root, "curl"), `#!/bin/sh\nfor url; do :; done\nprintf '%s' '${bytes}' > "\${url##*/}"\n`, { mode: 0o755 });
    for (const name of ["git", "tar", "rustup"]) fs.writeFileSync(path.join(root, name), `#!/bin/sh\necho "fake ${name} ran"\n`, { mode: 0o755 });
    return spawnSync("bash", ["-e", "-c", run], {
      cwd: root,
      encoding: "utf8",
      env: env({ PATH: `${root}:${path.dirname(process.execPath)}:/usr/bin:/bin`, RUNNER_TEMP: root, RUNNER_OS: "Linux", RUNNER_ARCH: "X64", GITHUB_ENV: path.join(root, "env") }),
    });
  };
  const wrong = get("0".repeat(64));
  expect(wrong.status).toBe(1);
  expect(wrong.stdout).toContain("::error::node-v1.2.3-linux-x64.tar.xz has the wrong checksum");
  expect(wrong.stdout).not.toContain("fake tar ran");
  expect(get(createHash("sha256").update(bytes).digest("hex")).stdout).toContain("fake tar ran");
});
