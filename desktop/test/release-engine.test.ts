import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it } from "vitest";
import { readPin, useWslEngine } from "../scripts/engine-bundle.mjs";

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
const macJob = (more: Record<string, string>) => {
  const run = step(job("mac"), "Build");
  expect(run).toContain("npm run build");
  return spawnSync("bash", ["-e", "-c", run], { cwd: root, encoding: "utf8", env: env(more) });
};

it.runIf(process.platform === "darwin").each(missing)("release-mac.mjs stops before the build without the chat engine: %j", (engine) => {
  const ran = releaseMac(engine);
  expect(ran.status).toBe(1);
  expect(ran.stderr).toMatch(NAMES);
  expect(ran.stdout).toBe("");
});

it.runIf(process.platform !== "win32").each([{}, { SKYNET_ENGINE_BUNDLE: "" }, engineSet] as Record<string, string>[])("the Mac job of desktop.yml stops before the build without the chat engine: %j", (engine) => {
  const ran = macJob(engine);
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

it.runIf(process.platform === "darwin")("release-mac.mjs builds the web app again, and stops when it cannot read the released version", () => {
  const ready = { ...engineSet, SKYNET_CURSOR_SDK_LICENCE_ACCEPTED: "1" };
  const fake = (name: string, body: string) => fs.writeFileSync(path.join(root, name), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  fake("npm", 'echo "npm $2 rebuild=$SKYNET_DESKTOP_REBUILD_FRONTEND"; [ "$2" = build ]');
  const denied = releaseMac(ready);
  expect(denied.status).toBe(1);
  expect(denied.stderr).toContain("cannot read the released version");
  expect(denied.stdout).toBe("");
  fake("aws", 'echo "fatal error: An error occurred (404) when calling the HeadObject operation: Not Found" >&2; exit 1');
  const first = releaseMac(ready);
  expect(first.stdout).toContain("npm build rebuild=\nnpm bundle:stack rebuild=1\n");
});

it("gives the Apple secrets only to the step that signs, which runs no npm script", () => {
  const [before, sign] = job("mac").split("- name: Package and sign\n");
  expect(before).not.toContain("secrets.");
  expect(sign).toContain("secrets.CSC_LINK");
  expect(sign).not.toMatch(/\bnpm\b/);
});

// A Mac has shasum, and not each Mac has sha256sum.
const onThisSystem = (run: string) => run.replaceAll("sha256sum", "shasum -a 256");
/** What a step writes as its `sha256` output. */
const sumsOf = (output: string) => /^sha256<<END\n([^]*?)\nEND$/m.exec(fs.readFileSync(output, "utf8"))![1];

it.runIf(process.platform !== "win32").each([["mac", ""], ["windows", "amd64/"], ["linux", "amd64/"]])("the job %s takes only the sandbox image that the image job made", (name, folder) => {
  const check = onThisSystem(step(job(name), "Check the sandbox image"));
  const files = ["image.tar", "image.json"].map((file) => path.join(root, "sandbox-image", folder, file));
  fs.mkdirSync(path.dirname(files[0]), { recursive: true });
  for (const file of files) fs.writeFileSync(file, "made");
  const line = (file: string) => `${createHash("sha256").update("made").digest("hex")}  ${folder}${file}`;
  const status = (IMAGE_SHA256: string) => spawnSync("bash", ["-e", "-c", check], { cwd: root, env: env({ RUNNER_TEMP: root, IMAGE_SHA256 }) }).status;
  const sums = `${line("image.tar")}\n${line("image.json")}`;
  expect(status(sums)).toBe(0);
  expect(status("")).not.toBe(0);
  for (const file of files) {
    fs.writeFileSync(file, "changed");
    expect(status(sums), file).not.toBe(0);
    fs.writeFileSync(file, "made");
  }
  if (!folder) return;
  fs.mkdirSync(path.join(root, "sandbox-image/arm64"));
  expect(status(sums)).not.toBe(0);
});

it.runIf(process.platform !== "win32").each([bundleSet, { ...bundleSet, SKYNET_CURSOR_SDK_LICENCE_ACCEPTED: "0" }] as Record<string, string>[])("the Mac job stops until a person accepts the Cursor licence: %j", (more) => {
  const ran = macJob(more);
  expect(ran.status).toBe(1);
  expect(ran.stdout).toMatch(/^::error::/);
  expect(ran.stdout).toMatch(LICENCE);
  expect(ran.stdout).not.toContain("fake npm ran");
});

it.runIf(process.platform !== "win32")("the Mac job starts the build after both checks pass", () => {
  expect(macJob({ ...bundleSet, SKYNET_CURSOR_SDK_LICENCE_ACCEPTED: "1" }).stdout).toContain("fake npm ran");
});

it("keeps T3's build away from the job that has the Apple secrets", () => {
  expect(job("mac")).toMatch(/permissions:\n {6}contents: read\n/);
  expect(job("mac")).not.toContain("actions/chat-engine");
  expect(job("mac")).toContain("ENGINE_SHA256: ${{ needs.engine.outputs.sha256 }}");
  expect(job("engine")).toMatch(/permissions:\n {6}contents: read\n/);
  for (const name of ["engine", "wsl-engine", "build", "windows", "linux"]) {
    expect(job(name), name).toContain("uses: ./.github/actions/chat-engine\n");
    expect(job(name), name).not.toMatch(/secrets\.|: write/);
  }
  for (const name of ["engine", "wsl-engine", "build", "windows", "linux", "sign", "mac", "release"]) {
    expect(job(name), name).toContain("uses: actions/checkout@v4\n        with:\n          persist-credentials: false\n");
  }
});

it.runIf(process.platform !== "win32")("the Mac job unpacks only the chat engine that the engine job made", () => {
  const sh = (run: string, more: Record<string, string>) =>
    spawnSync("bash", ["-e", "-c", run], { cwd: root, encoding: "utf8", env: env({ RUNNER_TEMP: root, GITHUB_OUTPUT: path.join(root, "output"), GITHUB_ENV: path.join(root, "env"), ...more }) });
  fs.mkdirSync(path.join(root, "desktop/stage/engine"), { recursive: true });
  fs.writeFileSync(path.join(root, "desktop/stage/engine/node"), "", { mode: 0o755 });
  fs.writeFileSync(path.join(root, "desktop/stage/engine/engine.json"), JSON.stringify({ databaseMigration: 42 }));
  expect(sh(step(job("engine"), "Pack the chat engine"), {}).status).toBe(0);
  const [, sha] = /^sha256=([0-9a-f]{64})\nmigration=42\n$/.exec(fs.readFileSync(path.join(root, "output"), "utf8")) ?? [];
  fs.mkdirSync(path.join(root, "chat-engine"));
  fs.renameSync(path.join(root, "engine.tar"), path.join(root, "chat-engine/engine.tar"));

  const unpack = step(job("mac"), "Check and unpack the chat engine");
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

it("lets only the last job write, which runs no package and no build", () => {
  const release = job("release");
  expect(workflow.match(/: write\b/g)).toHaveLength(1);
  expect(release).toMatch(/permissions:\n {6}contents: write\n/);
  expect(release).toContain("needs: [mac, windows, linux, sign]\n");
  expect(release.replace(/^ *#.*$/gm, "")).not.toMatch(/\bnpm\b|\bnpx\b|\bnode\b|cache:|chat-engine|setup-/);
  expect(release.match(/secrets\.\w+/g)).toEqual(["secrets.GITHUB_TOKEN"]);
  // The script checks each file that the job publishes.
  const published = step(`${release}      - `, "Create the draft release").match(/(?:Skynet-|latest-)[^\s"]+/g) ?? [];
  const script = fs.readFileSync(path.join(desktop, "scripts/check-installers.sh"), "utf8").replaceAll("$1", "$version").replaceAll('"', "");
  expect(published).toHaveLength(8);
  for (const file of published) expect(script).toContain(`check ${file} `);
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

it.runIf(process.platform !== "win32").each([["sign", "Sign the update feeds"], ["release", "Create the draft release"]])("the job %s stops before \"%s\" when a file is not the one that its job made", (name, next) => {
  const dist = path.join(root, "desktop/dist");
  fs.mkdirSync(dist, { recursive: true });
  fs.cpSync(path.join(desktop, "scripts/check-installers.sh"), path.join(root, "desktop/scripts/check-installers.sh"));
  const installers = [
    ["EXE_SHA256", "windows", "exe", "Skynet-1.2.3-win-x64.exe"],
    ["APPIMAGE_SHA256", "linux", "appimage", "Skynet-1.2.3-linux-x86_64.AppImage"],
    ["DEB_SHA256", "linux", "deb", "Skynet-1.2.3-linux-amd64.deb"],
  ];
  const others = [
    ["DMG_SHA256", "mac", "dmg", "Skynet-1.2.3-mac-arm64.dmg"],
    ["ZIP_SHA256", "mac", "zip", "Skynet-1.2.3-mac-arm64.zip"],
    ["WIN32_FEED_SHA256", "sign", "win32", "latest-win32-x64.json"],
    ["APPIMAGE_FEED_SHA256", "sign", "appimage", "latest-linux-appimage-x64.json"],
    ["DEB_FEED_SHA256", "sign", "deb", "latest-linux-deb-x64.json"],
  ];
  for (const [, , , file] of [...installers, ...others]) fs.writeFileSync(path.join(dist, file), file);
  const sh = (run: string, more: Record<string, string>) =>
    spawnSync("bash", ["-e", "-c", run], { cwd: dist, encoding: "utf8", env: env({ PATH: `${root}:/usr/bin:/bin:/sbin`, GITHUB_REF_NAME: "desktop-v1.2.3", ...more }) });
  const made: Record<string, string> = {};
  for (const [from, title] of [["windows", "Take the digest of the installer"], ["linux", "Take the digests of the packages"], ["mac", "Take the digests of the Mac files"], ["sign", "Take the digests of the feeds"]]) {
    const output = path.join(root, `output-${from}`);
    expect(sh(step(job(from), title), { GITHUB_OUTPUT: output }).status).toBe(0);
    for (const line of fs.readFileSync(output, "utf8").trim().split("\n")) {
      const [key, value] = line.split("=");
      made[`${from}.${key}`] = value;
      expect(job(from)).toContain(`      ${key}: \${{ steps.digests.outputs.${key} }}\n`);
    }
  }
  const files = name === "release" ? [...installers, ...others] : installers;
  const good = Object.fromEntries(files.map(([variable, from, key]) => [variable, made[`${from}.${key}`]]));
  const title = "Check that the build jobs made these files";
  const check = step(job(name), title);
  for (const [variable, from, key] of files) expect(job(name).split(title)[1]).toContain(`${variable}: \${{ needs.${from}.outputs.${key} }}\n`);
  expect(job(name).lastIndexOf("actions/download-artifact")).toBeLessThan(job(name).indexOf(title));
  expect(job(name).indexOf(title)).toBeLessThan(job(name).indexOf(`- name: ${next}`));
  expect(sh(check, good).status).toBe(0);
  for (const [variable, , , file] of files) {
    for (const wrong of ["", "0".repeat(64)]) {
      const ran = sh(check, { ...good, [variable]: wrong });
      expect(ran.status, variable).toBe(1);
      expect(ran.stdout).toContain(`::error::${file} is not the file`);
    }
    fs.appendFileSync(path.join(dist, file), "x");
    expect(sh(check, good).status, file).toBe(1);
    fs.writeFileSync(path.join(dist, file), file);
  }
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

it.runIf(process.platform !== "win32")("the Windows app gets the Linux chat engine that the WSL job packed", () => {
  expect(job("wsl-engine")).toContain("    if: vars.SKYNET_CURSOR_SDK_LICENCE_ACCEPTED == '1'\n");
  const engine = path.join(root, "desktop/stage/engine");
  fs.mkdirSync(engine, { recursive: true });
  fs.writeFileSync(path.join(engine, "node"), "", { mode: 0o755 });
  const { t3Commit, nodeVersion } = readPin();
  fs.writeFileSync(path.join(engine, "engine.json"), JSON.stringify({ t3Commit, nodeVersion, target: "linux" }));
  const pack = step(job("wsl-engine"), "Pack the chat engine for WSL");
  expect(spawnSync("bash", ["-e", "-c", pack], { cwd: root, env: env({ RUNNER_TEMP: root, GITHUB_WORKSPACE: root, GITHUB_OUTPUT: path.join(root, "output") }) }).status).toBe(0);

  const check = onThisSystem(step(job("windows"), "Check the chat engine for WSL"));
  const status = (ENGINE_SHA256: string) => spawnSync("bash", ["-e", "-c", check], { cwd: root, env: env({ RUNNER_TEMP: root, ENGINE_SHA256 }) }).status;
  const sums = sumsOf(path.join(root, "output"));
  expect(status(sums)).toBe(0);
  expect(status("")).not.toBe(0);
  const manifest = path.join(root, "wsl-engine/engine.json");
  const made = fs.readFileSync(manifest);
  fs.writeFileSync(manifest, "changed");
  expect(status(sums)).not.toBe(0);
  fs.writeFileSync(manifest, made);

  const out = path.join(root, "wsl");
  useWslEngine(path.join(root, "wsl-engine"), out);
  const list = spawnSync("tar", ["-tvzf", path.join(out, "wsl-runtime.tar.gz")], { encoding: "utf8" }).stdout;
  expect(list).toMatch(/^-rwxr-xr-x.* engine\/node$/m);
});
