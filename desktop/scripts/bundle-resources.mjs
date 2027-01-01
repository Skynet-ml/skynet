#!/usr/bin/env node
// Build steps for the desktop app.
//   app:   compile main, preload and renderer into out/
//   stack: stage the backend, the standalone frontend, a pinned uv binary, the pinned
//          Apple `container` CLI, the pinned Pi agent harness, the pinned OS sandbox
//          runtime and the sandbox image
//          (SKYNET_SANDBOX_IMAGE_DIR) into stage/. On Windows, pinned Postgres and Git
//          replace `container`. On Linux, Postgres that this script compiles replaces it.
//   pi:    stage only the pinned Pi into stage/pi
//   engine: stage only the chat engine into stage/engine (needs SKYNET_ENGINE_BUILD_T3, a built T3
//          checkout at the commit in engine/pin.json, and SKYNET_ENGINE_BUILD_NODE, an unpacked Node release; or
//          SKYNET_ENGINE_BUNDLE, a finished bundle)
//   sandbox-runtime: stage only the pinned OS sandbox runtime into stage/sandbox-runtime
//   tinyasr: build only the pinned offline dictation library into stage/tinyasr (macOS and Linux, needs Rust)
//   dev:   build app, then rebuild on every save and run Electron (the app reloads itself)
//   start: build app once, then run Electron
// electron-builder copies stage/ into Skynet.app/Contents/Resources, or into resources/ on
// Windows and Linux (see electron-builder.yml). Each build runs on its own system: the web app's
// native packages follow the computer that installs them.
import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";
import { dbusNextPatch } from "./dbus-next-patch.mjs";
import { buildEngineBundle, useEngineBundle, useWslEngine } from "./engine-bundle.mjs";
import { foreignBinaries, pruneForeignPrebuilds } from "./prune-prebuilds.mjs";
import { writeDatabaseFile } from "./release-database.mjs";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = path.resolve(desktopDir, "..");
const outDir = path.join(desktopDir, "out");
const stageDir = path.join(desktopDir, "stage");
const pkg = JSON.parse(fs.readFileSync(path.join(desktopDir, "package.json"), "utf8"));

// uv is pinned by version and checksum; a release asset that changes upstream fails the build.
// The Mac app is arm64 only: Apple `container` needs Apple silicon. The Linux app is x64 only.
const UV_VERSION = "0.13.4";
const UV_ASSET =
  process.platform === "linux"
    ? { triple: "x86_64-unknown-linux-gnu", sha256: "2b428396f12572d4429cf210ca234dd599a33b3af0958a4d5ed569d63e3f344f" }
    : { triple: "aarch64-apple-darwin", sha256: "e0b1d4743ce64c55d9f0f4a444afa6b81125680070ee04e853fcd0f6c1ebf8f1" };

// PostgreSQL publishes no programs for Linux that run from any folder, so the build compiles the official source.
const POSTGRES_VERSION = "16.16";
const POSTGRES_SHA256 = "9d5cd8633043b75740d5d59749c6b7365e6aeb53c47098b1a5e80bb18f87881a";

// Apple `container` is pinned the same way. Its installer pkg needs an admin
// password (it installs to /usr/local as root), so the build expands the pkg
// and the app ships the payload: the CLI, the API server and the plugins that
// `run`, images and networking need. The build, builder and cluster plugins
// stay out (about 290 MB). Apple's signatures stay (electron-builder.yml signIgnore),
// because the runtime and network plugins carry the virtualization entitlement.
const CONTAINER_VERSION = "1.7.1";
const CONTAINER_PKG_SHA256 = "b6739caf3d47ca53a78f1a7edf32521420a75c7941838c3cefa75f30b80f5a97";
const CONTAINER_PLUGINS = ["container-core-images", "container-network-vmnet", "container-runtime-linux", "machine-apiserver"];

// The offline dictation library has no release files, so the build compiles it. The commit id
// covers every file of the source, and the source has no dependencies. The app downloads the
// speech models itself, pinned in backend/core/local/dictation_models.py.
const TINYASR_REPO = "https://github.com/dkaraush/tinyasr";
const TINYASR_COMMIT = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84";

const WINDOWS = process.platform === "win32";
const LINUX = process.platform === "linux";
const TARGET = WINDOWS ? "win32" : LINUX ? "linux" : "darwin";
const TARGET_NAME = { win32: "x64 Windows", linux: "x64 Linux", darwin: "darwin arm64" }[TARGET];

// The Windows app gets these files from their official publishers, pinned the same way.
const WINDOWS_DOWNLOADS = {
  uv: {
    url: `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-x86_64-pc-windows-msvc.zip`,
    sha256: "ccec7508a07d9933d7cb1261880633efcf1f30d6e6eddab21823f1dae6f23225",
  },
  // The uv zip has no license text.
  uvLicense: {
    url: `https://raw.githubusercontent.com/astral-sh/uv/${UV_VERSION}/LICENSE-MIT`,
    sha256: "860e3d7a86b84e6a7012c7a635fc64df475cebc6cce34dfeb73a5982ec58176c",
  },
  // EDB makes the Windows builds that postgresql.org links to.
  postgres: {
    url: "https://get.enterprisedb.com/postgresql/postgresql-16.16-3-windows-x64-binaries.zip",
    sha256: "aef2668e9caf7cb7106335b57b098cb400afe9796912a28f9404de0f5d075ac1",
  },
  // Postgres needs Microsoft's C++ runtime. A clean Windows 11 does not always have it, and its
  // installer needs an admin. Microsoft also gives it as this package of Visual Studio 2022.
  vcRuntime: {
    url: "https://download.visualstudio.microsoft.com/download/pr/45d3b8dd-bced-4b37-9974-142f748d710c/4aaf54db0bfc9435f7c3660e1a00237a4b556042bfeea64bde44c2e0194e6ee5/Microsoft.VC.14.44.17.14.CRT.Redist.X64.base.vsix",
    sha256: "4aaf54db0bfc9435f7c3660e1a00237a4b556042bfeea64bde44c2e0194e6ee5",
  },
  // uv installs the GEPA package from a git commit, and the backend also runs git.
  // The backend refuses a GEPA that did not come from that commit, so a wheel cannot replace git.
  git: {
    url: "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-2.56.1.2-64-bit.zip",
    sha256: "e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28",
  },
};

const FONT_FILES = [
  "onest-latin-wght-normal.woff2",
  "heebo-hebrew-wght-normal.woff2",
  "heebo-latin-wght-normal.woff2",
  "geist-latin-wght-normal.woff2",
  "geist-mono-latin-wght-normal.woff2",
  "OFL.txt",
];

function run(cmd, args, opts = {}) {
  execFileSync(cmd, args, { stdio: "inherit", ...opts });
}

/** Run npm. On Windows it is npm.cmd, which Node starts only through a shell. */
function npm(args, opts) {
  if (WINDOWS) run(["npm", ...args].join(" "), [], { shell: true, ...opts });
  else run("npm", args, opts);
}

function copyStatic() {
  const rendererOut = path.join(outDir, "renderer");
  fs.mkdirSync(rendererOut, { recursive: true });
  fs.copyFileSync(path.join(desktopDir, "src/renderer/index.html"), path.join(rendererOut, "index.html"));
  fs.copyFileSync(path.join(desktopDir, "src/renderer/onboarding.css"), path.join(rendererOut, "onboarding.css"));
  fs.copyFileSync(path.join(desktopDir, "src/renderer/about.html"), path.join(rendererOut, "about.html"));
  fs.copyFileSync(path.join(desktopDir, "src/renderer/about.css"), path.join(rendererOut, "about.css"));
  // The web app's font files are the source of truth; copy them instead of committing a second set.
  fs.mkdirSync(path.join(rendererOut, "fonts"), { recursive: true });
  for (const file of FONT_FILES) {
    fs.copyFileSync(path.join(repoRoot, "frontend/public/fonts", file), path.join(rendererOut, "fonts", file));
  }
  fs.mkdirSync(path.join(outDir, "icons"), { recursive: true });
  for (const file of ["dock-light.png", "dock-dark.png"]) {
    fs.copyFileSync(path.join(desktopDir, "build", file), path.join(outDir, "icons", file));
  }
}

function appBuilds() {
  const common = { bundle: true, sourcemap: false, logLevel: "warning", target: "es2023" };
  return [
    {
      ...common,
      entryPoints: [path.join(desktopDir, "src/main/index.ts")],
      outfile: path.join(outDir, "main/index.js"),
      platform: "node",
      format: "cjs",
      external: ["electron", "electron-updater", "ffi-rs"],
      plugins: [dbusNextPatch],
    },
    {
      ...common,
      entryPoints: [path.join(desktopDir, "src/preload/index.ts")],
      outfile: path.join(outDir, "preload/index.js"),
      platform: "node",
      format: "cjs",
      external: ["electron"],
    },
    {
      ...common,
      entryPoints: [path.join(desktopDir, "src/preload/interface.ts")],
      outfile: path.join(outDir, "preload/interface.js"),
      platform: "node",
      format: "cjs",
      external: ["electron"],
    },
    {
      ...common,
      entryPoints: [path.join(desktopDir, "src/preload/usercontent.ts")],
      outfile: path.join(outDir, "preload/usercontent.js"),
      platform: "node",
      format: "cjs",
      external: ["electron"],
    },
    {
      ...common,
      entryPoints: [path.join(desktopDir, "src/renderer/onboarding.ts")],
      outfile: path.join(outDir, "renderer/onboarding.js"),
      platform: "browser",
      format: "iife",
    },
    {
      ...common,
      entryPoints: [path.join(desktopDir, "src/renderer/about.ts")],
      outfile: path.join(outDir, "renderer/about.js"),
      platform: "browser",
      format: "iife",
    },
  ];
}

async function buildApp() {
  fs.rmSync(outDir, { recursive: true, force: true });
  for (const options of appBuilds()) await esbuild.build(options);
  copyStatic();
  console.log(`built ${path.relative(desktopDir, outDir)}/`);
}

/**
 * Rebuild out/ on every save and run Electron once. With SKYNET_DESKTOP_DEV set,
 * the main process reloads the onboarding page when out/renderer changes and
 * relaunches itself (stopping the stack cleanly) when out/main or out/preload changes.
 */
async function dev() {
  await buildApp();
  for (const options of appBuilds()) await (await esbuild.context(options)).watch();
  for (const file of ["index.html", "onboarding.css", "about.html", "about.css"]) {
    fs.watch(path.join(desktopDir, "src/renderer", file), () => copyStatic());
  }
  spawn(electronBinary(), ["."], { cwd: desktopDir, stdio: "inherit", env: { ...process.env, SKYNET_DESKTOP_DEV: "1" } });
  console.log("watching src/ (Ctrl+C stops the watcher; quit the app with Cmd+Q)");
}

/** Build out/ once and run Electron, named Skynet in the Dock and menu bar. */
async function start() {
  await buildApp();
  spawn(electronBinary(), ["."], { cwd: desktopDir, stdio: "inherit" });
}

function electronBinary() {
  if (process.platform === "darwin") return devAppBinary();
  // The electron package gives the path of its program (dist/electron.exe on Windows), and downloads it when it is missing.
  // Windows cannot start node_modules/.bin/electron, because that file is a shell script.
  return createRequire(import.meta.url)("electron");
}

/**
 * Gives the closed dev app a light and a dark icon, as the packaged app has.
 * Without Xcode 26 the light icon.icns stays.
 */
function addLightDarkIcon(app, plist) {
  const resources = path.join(app, "Contents/Resources");
  if (!fs.existsSync(path.join(resources, "Assets.car"))) {
    const out = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-icon-"));
    try {
      execFileSync("xcrun", [
        "actool", path.join(desktopDir, "build/Icon.icon"),
        "--compile", out,
        "--output-partial-info-plist", path.join(out, "icon.plist"),
        "--app-icon", "Icon",
        "--platform", "macosx",
        "--target-device", "mac",
        "--minimum-deployment-target", "26.0",
      ], { stdio: "ignore" });
      fs.copyFileSync(path.join(out, "Assets.car"), path.join(resources, "Assets.car"));
    } catch {
      console.log("The dev app keeps the light icon only: Xcode 26 or later makes the dark one.");
      return;
    } finally {
      fs.rmSync(out, { recursive: true, force: true });
    }
  }
  execFileSync("plutil", ["-replace", "CFBundleIconName", "-string", "Icon", plist]);
}

/**
 * The Dock takes its hover name from the bundle folder and its menu bar name
 * from Info.plist, so dev runs a copy of Electron.app named Skynet.app.
 * Copied again only when the Electron version changes.
 */
function devAppBinary() {
  const source = path.join(desktopDir, "node_modules/electron/dist");
  // The same rule as src/main/dev-identity.ts. The name becomes a folder and a URL scheme here.
  const devName = process.env.SKYNET_DESKTOP_DEV_NAME;
  if (devName && (!/^[a-z][a-z0-9]{0,11}$/.test(devName) || devName === "staging")) throw new Error(`SKYNET_DESKTOP_DEV_NAME is not a valid name: ${devName}`);
  const appName = devName ? `Skynet ${devName}` : "Skynet";
  const folder = path.join(desktopDir, devName ? `dev-app-${devName}` : "dev-app");
  const app = path.join(folder, `${appName}.app`);
  const stamp = path.join(folder, "version");
  const version = fs.readFileSync(path.join(source, "version"), "utf8");
  if (!fs.existsSync(stamp) || fs.readFileSync(stamp, "utf8") !== version) {
    fs.rmSync(path.dirname(app), { recursive: true, force: true });
    execFileSync("ditto", [path.join(source, "Electron.app"), app]);
    const plist = path.join(app, "Contents/Info.plist");
    for (const [key, value] of [["CFBundleName", appName], ["CFBundleDisplayName", appName]]) {
      execFileSync("plutil", ["-replace", key, "-string", value, plist]);
    }
    fs.writeFileSync(stamp, version);
  }
  const plist = path.join(app, "Contents/Info.plist");
  // The Dock shows the bundle's icon, and Electron's own bundle carries the Electron logo.
  fs.copyFileSync(path.join(desktopDir, "build/icon.icns"), path.join(app, "Contents/Resources/icon.icns"));
  execFileSync("plutil", ["-replace", "CFBundleIconFile", "-string", "icon.icns", plist]);
  addLightDarkIcon(app, plist);
  // The Dock finds a minimized window's badge by bundle id. An id shared by the copies of
  // several worktrees shows the icon of any one of them, so each copy gets its own id.
  const copyId = createHash("sha256").update(desktopDir + (devName ?? "")).digest("hex").slice(0, 8);
  execFileSync("plutil", ["-replace", "CFBundleIdentifier", "-string", `com.skynet.desktop.dev.${copyId}`, plist]);
  // skynet:// (SKY-228): macOS routes the scheme only to bundles that declare it,
  // and Launch Services must see the edited Info.plist. Runs on every start so
  // an existing dev copy gets it too.
  const urlTypes = JSON.stringify([{ CFBundleURLName: "Skynet", CFBundleURLSchemes: [devName ? `skynet-${devName}` : "skynet"] }]);
  execFileSync("plutil", ["-replace", "CFBundleURLTypes", "-json", urlTypes, plist]);
  execFileSync("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister", ["-f", app]);
  return path.join(app, "Contents/MacOS/Electron");
}

/** Copy the tracked backend files only, so .env files, .venv and caches never ship. */
function stageBackend() {
  const target = path.join(stageDir, "backend");
  const files = execFileSync("git", ["ls-files", "-z", "--", "backend"], { cwd: repoRoot, encoding: "utf8" })
    .split("\0")
    .filter(Boolean);
  for (const rel of files) {
    const src = path.join(repoRoot, rel);
    if (!fs.existsSync(src)) continue;
    const base = path.basename(rel);
    if (base === ".env" || (base.startsWith(".env.") && base !== ".env.example")) continue;
    const dest = path.join(target, path.relative("backend", rel));
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.copyFileSync(src, dest);
    fs.chmodSync(dest, fs.statSync(src).mode);
  }
  console.log(`staged backend (${files.length} files)`);
}

/** Copy a folder, with a copy of the target in the place of each link: a Windows user needs a special right to make links. */
function copyWithoutLinks(src, dest) {
  fs.mkdirSync(dest, { recursive: true });
  for (const name of fs.readdirSync(src)) {
    const from = path.join(src, name);
    const to = path.join(dest, name);
    if (fs.statSync(from).isDirectory()) copyWithoutLinks(from, to);
    else fs.copyFileSync(from, to);
  }
}

function stageFrontend() {
  const frontendDir = path.join(repoRoot, "frontend");
  const standalone = path.join(frontendDir, ".next/standalone");
  if (!fs.existsSync(path.join(standalone, "server.js")) || process.env.SKYNET_DESKTOP_REBUILD_FRONTEND === "1") {
    const env = {
      ...process.env,
      NEXT_TELEMETRY_DISABLED: "1",
      // Charts load from the sandbox domain, not from the local stack.
      NEXT_PUBLIC_USERCONTENT_BASE: process.env.NEXT_PUBLIC_USERCONTENT_BASE || "https://skynetusercontent.com",
    };
    if (!fs.existsSync(path.join(frontendDir, "node_modules"))) npm(["ci", "--no-audit", "--no-fund"], { cwd: frontendDir, env });
    run("node", ["scripts/generate-third-party-licenses.mjs"], { cwd: frontendDir, env });
    npm(["run", "build"], { cwd: frontendDir, env });
  }
  if (!fs.existsSync(path.join(standalone, "server.js"))) {
    throw new Error("frontend/.next/standalone/server.js is missing; next.config.ts must keep output: \"standalone\"");
  }
  const target = path.join(stageDir, "frontend");
  if (WINDOWS) copyWithoutLinks(standalone, target);
  else fs.cpSync(standalone, target, { recursive: true, verbatimSymlinks: true });
  fs.cpSync(path.join(frontendDir, ".next/static"), path.join(target, ".next/static"), { recursive: true });
  fs.cpSync(path.join(frontendDir, "public"), path.join(target, "public"), { recursive: true });
  // Next copies .env files into the standalone output; local secrets come from the desktop instead.
  for (const name of fs.readdirSync(target)) {
    if (name.startsWith(".env")) fs.rmSync(path.join(target, name), { force: true });
  }
  console.log("staged frontend");
}

async function sha256File(file) {
  const hash = createHash("sha256");
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}

/** Download one of WINDOWS_DOWNLOADS to a file and check its SHA-256. */
async function downloadForWindows(name, file) {
  const { url, sha256 } = WINDOWS_DOWNLOADS[name];
  run("curl", ["-fsSL", "--retry", "3", "-o", file, url]);
  const digest = await sha256File(file);
  if (digest !== sha256) throw new Error(`${name} checksum mismatch: ${digest}`);
}

/** Download a zip and unpack it, or only the given members, into a new folder. The caller deletes the folder. */
async function unzipForWindows(name, members = []) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), `skynet-${name}-`));
  const archive = path.join(tmp, "download.zip");
  await downloadForWindows(name, archive);
  const dir = path.join(tmp, "x");
  fs.mkdirSync(dir);
  // The full path, because Git Bash puts its own tar first on PATH, and that tar cannot read a zip.
  run(path.join(process.env.SystemRoot, "System32", "tar.exe"), ["-xf", archive, "-C", dir, ...members]);
  return { dir, remove: () => fs.rmSync(tmp, { recursive: true, force: true }) };
}

async function stageUvForWindows() {
  const dest = path.join(stageDir, "uv");
  fs.mkdirSync(dest, { recursive: true });
  const { dir, remove } = await unzipForWindows("uv");
  fs.copyFileSync(path.join(dir, "uv.exe"), path.join(dest, "uv.exe"));
  remove();
  await downloadForWindows("uvLicense", path.join(dest, "LICENSE-MIT"));
  console.log(`staged uv ${UV_VERSION}`);
}

/**
 * Stage stage/postgres/{bin,lib,share}: the app runs initdb, pg_ctl and postgres
 * from postgres/bin (src/main/postgres-native.ts), and Postgres finds lib and share next to bin.
 */
async function stagePostgresForWindows() {
  const licenses = ["server_license.txt", "commandlinetools_3rd_party_licenses.txt"];
  const { dir, remove } = await unzipForWindows("postgres", ["bin", "lib", "share", ...licenses].map((name) => `pgsql/${name}`));
  const from = path.join(dir, "pgsql");
  const dest = path.join(stageDir, "postgres");
  const copyFiles = (folder, wanted) => {
    fs.mkdirSync(path.join(dest, folder), { recursive: true });
    for (const name of fs.readdirSync(path.join(from, folder)).filter(wanted)) {
      fs.copyFileSync(path.join(from, folder, name), path.join(dest, folder, name));
    }
  };
  const programs = ["initdb.exe", "pg_ctl.exe", "postgres.exe"];
  // The wx files belong to StackBuilder, and only the other client programs use libcurl.
  copyFiles("bin", (name) => programs.includes(name) || (name.endsWith(".dll") && !/^(wx|testplug|libcurl)/.test(name)));
  copyFiles("lib", (name) => name.endsWith(".dll"));
  // Without the translations Postgres writes English messages, which the app reads.
  fs.cpSync(path.join(from, "share"), path.join(dest, "share"), {
    recursive: true,
    filter: (src) => src !== path.join(from, "share", "locale"),
  });
  for (const name of licenses) fs.copyFileSync(path.join(from, name), path.join(dest, name));
  remove();

  const runtime = await unzipForWindows("vcRuntime");
  const crt = path.join(runtime.dir, "Contents/VC/Redist/MSVC/14.44.35112/x64/Microsoft.VC143.CRT");
  for (const name of ["vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"]) {
    fs.copyFileSync(path.join(crt, name), path.join(dest, "bin", name));
  }
  runtime.remove();
  console.log(`staged ${path.basename(WINDOWS_DOWNLOADS.postgres.url)}`);
}

/** Stage stage/git: git.exe is in git/cmd, and LICENSE.txt is at the root. */
async function stageGitForWindows() {
  const { dir, remove } = await unzipForWindows("git");
  fs.cpSync(dir, path.join(stageDir, "git"), { recursive: true });
  remove();
  // Repositories go to Linux sandboxes, so this Git must not change their line ends to CRLF.
  const config = path.join(stageDir, "git", "etc", "gitconfig");
  const text = fs.readFileSync(config, "utf8");
  if (!text.includes("autocrlf = true")) throw new Error("the Git package has no autocrlf setting to change");
  fs.writeFileSync(config, text.replace("autocrlf = true", "autocrlf = false"));
  console.log(`staged ${path.basename(WINDOWS_DOWNLOADS.git.url)}`);
}

async function stageUv() {
  const dest = path.join(stageDir, "uv");
  fs.mkdirSync(dest, { recursive: true });
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-uv-"));
  const archive = path.join(tmp, "uv.tar.gz");
  const url = `https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${UV_ASSET.triple}.tar.gz`;
  run("curl", ["-fsSL", "--retry", "3", "-o", archive, url]);
  const digest = await sha256File(archive);
  if (digest !== UV_ASSET.sha256) throw new Error(`uv checksum mismatch: ${digest}`);
  run("tar", ["-xzf", archive, "-C", tmp]);
  fs.copyFileSync(path.join(tmp, `uv-${UV_ASSET.triple}`, "uv"), path.join(dest, "uv"));
  fs.chmodSync(path.join(dest, "uv"), 0o755);
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`staged uv ${UV_VERSION}`);
}

/**
 * Stage stage/postgres/{bin,lib,share} for Linux, with the layout of the Windows app. It has no ICU,
 * because each Linux has another ICU version; src/main/postgres-native.ts then uses the C locale.
 */
async function stagePostgresForLinux() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-postgres-"));
  const archive = path.join(tmp, "postgresql.tar.bz2");
  run("curl", ["-fsSL", "--retry", "3", "-o", archive, `https://ftp.postgresql.org/pub/source/v${POSTGRES_VERSION}/postgresql-${POSTGRES_VERSION}.tar.bz2`]);
  const digest = await sha256File(archive);
  if (digest !== POSTGRES_SHA256) throw new Error(`Postgres ${POSTGRES_VERSION} checksum mismatch: ${digest}`);
  run("tar", ["-xjf", archive, "-C", tmp]);
  const src = path.join(tmp, `postgresql-${POSTGRES_VERSION}`);
  // Postgres adds a folder of its own under lib and share, unless the install path has "postgres" in it.
  const from = path.join(tmp, "postgres");
  run("./configure", [`--prefix=${from}`, "--without-icu", "--without-readline", "--without-zlib"], { cwd: src });
  // The programs find libpq beside themselves, because the user's folder is not the folder of this build.
  const make = (goal) => run("make", ["-s", `-j${os.availableParallelism()}`, "rpathdir=$$ORIGIN/../lib", goal], { cwd: src });
  make("all");
  make("install-strip");
  const dest = path.join(stageDir, "postgres");
  for (const folder of ["bin", "lib"]) fs.mkdirSync(path.join(dest, folder), { recursive: true });
  for (const name of ["initdb", "pg_ctl", "postgres"]) fs.copyFileSync(path.join(from, "bin", name), path.join(dest, "bin", name));
  for (const name of fs.readdirSync(path.join(from, "lib")).filter((file) => /\.so(\.\d+)?$/.test(file))) {
    fs.copyFileSync(path.join(from, "lib", name), path.join(dest, "lib", name));
  }
  fs.cpSync(path.join(from, "share"), path.join(dest, "share"), { recursive: true });
  fs.copyFileSync(path.join(src, "COPYRIGHT"), path.join(dest, "COPYRIGHT"));
  fs.rmSync(tmp, { recursive: true, force: true });
  // After the delete, so a program that still needs the build folder fails here and not at the user.
  for (const name of ["initdb", "pg_ctl", "postgres"]) run(path.join(dest, "bin", name), ["--version"]);
  console.log(`staged Postgres ${POSTGRES_VERSION}`);
}

/** Stage stage/container/{bin,libexec}: the app runs container/bin/container, which finds its plugins in ../libexec. */
async function stageContainer() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-container-"));
  const pkgFile = path.join(tmp, "container.pkg");
  const url = `https://github.com/apple/container/releases/download/${CONTAINER_VERSION}/container-${CONTAINER_VERSION}-installer-signed.pkg`;
  run("curl", ["-fsSL", "--retry", "3", "-o", pkgFile, url]);
  const digest = await sha256File(pkgFile);
  if (digest !== CONTAINER_PKG_SHA256) throw new Error(`container ${CONTAINER_VERSION} checksum mismatch: ${digest}`);
  const expanded = path.join(tmp, "x");
  run("pkgutil", ["--expand-full", pkgFile, expanded]);
  const payload = path.join(expanded, "Payload");
  const dest = path.join(stageDir, "container");
  // ditto keeps modes and Apple's code signatures intact.
  for (const bin of ["container", "container-apiserver"]) {
    run("ditto", [path.join(payload, "bin", bin), path.join(dest, "bin", bin)]);
  }
  for (const plugin of CONTAINER_PLUGINS) {
    const rel = path.join("libexec", "container", "plugins", plugin);
    run("ditto", [path.join(payload, rel), path.join(dest, rel)]);
  }
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`staged container ${CONTAINER_VERSION}`);
}

/** Stage stage/tinyasr: the library that the API loads for dictation (backend/core/local/dictation_engine.py). */
function stageTinyasr() {
  if (WINDOWS) throw new Error("the dictation library is not built for Windows");
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-tinyasr-"));
  const src = path.join(tmp, "src");
  run("git", ["init", "-q", src]);
  // The repository also holds the 70 MB of models, which the build does not need.
  run("git", ["-C", src, "sparse-checkout", "set", "src", "include"]);
  run("git", ["-C", src, "remote", "add", "origin", TINYASR_REPO]);
  run("git", ["-C", src, "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", TINYASR_COMMIT]);
  run("git", ["-C", src, "checkout", "-q", TINYASR_COMMIT]);
  buildTinyasr(src, path.join(tmp, "target"));
  fs.rmSync(tmp, { recursive: true, force: true });
  console.log(`staged tinyasr ${TINYASR_COMMIT.slice(0, 12)}`);
}

function buildTinyasr(src, target) {
  const triple = LINUX ? "x86_64-unknown-linux-gnu" : "aarch64-apple-darwin";
  const file = LINUX ? "libtinyasr.so" : "libtinyasr.dylib";
  run("cargo", ["rustc", "--release", "--offline", "--features", "c-api", "--crate-type", "cdylib", "--target", triple, "--target-dir", target], { cwd: src });
  const dest = path.join(stageDir, "tinyasr");
  fs.mkdirSync(dest, { recursive: true });
  // A new file, not a write into the old one: a running app may have the old library loaded.
  const next = path.join(dest, `${file}.new`);
  fs.copyFileSync(path.join(target, triple, "release", file), next);
  fs.renameSync(next, path.join(dest, file));
  fs.copyFileSync(path.join(src, "LICENSE"), path.join(dest, "LICENSE"));
}

/**
 * Stage stage/pi/node_modules from desktop/pi. `npm ci` installs the exact tree
 * of package-lock.json and checks each package's integrity hash, so a changed
 * upstream package fails the build. Pi 1.10.0 publishes no npm-shrinkwrap.json,
 * so this lockfile is the only pin of its third-party dependencies. Install
 * scripts stay off: Pi needs none, and the build runs no registry code.
 * The app runs the CLI with its own Node (src/main/pi.ts).
 */
function stagePi() {
  const dest = path.join(stageDir, "pi");
  fs.rmSync(dest, { recursive: true, force: true });
  fs.mkdirSync(dest, { recursive: true });
  for (const file of ["package.json", "package-lock.json"]) fs.copyFileSync(path.join(desktopDir, "pi", file), path.join(dest, file));
  npm(["ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"], { cwd: dest });
  const pinned = JSON.parse(fs.readFileSync(path.join(dest, "package.json"), "utf8")).dependencies["@earendil-works/pi-coding-agent"];
  const installed = JSON.parse(fs.readFileSync(path.join(dest, "node_modules/@earendil-works/pi-coding-agent/package.json"), "utf8")).version;
  if (installed !== pinned) throw new Error(`Pi ${installed} is installed, but desktop/pi/package.json pins ${pinned}`);
  pruneForeignPrebuilds(path.join(dest, "node_modules"), TARGET);
  const foreign = foreignBinaries(dest, TARGET);
  if (foreign.length) throw new Error(`stage/pi has native binaries that are not ${TARGET_NAME}: ${foreign.join(", ")}`);
  console.log(`staged pi ${installed}`);
}

/**
 * Stage stage/sandbox-runtime/node_modules from desktop/sandbox-runtime, as stagePi
 * does for Pi. The backend starts its CLI around the chat's commands
 * (src/main/sandbox-runtime.ts). The package has helper programs for Linux and
 * Windows that the Mac app cannot use or sign, so they go. The Windows app and the
 * Linux app each keep their own x64 helper.
 */
function stageSandboxRuntime() {
  const dest = path.join(stageDir, "sandbox-runtime");
  fs.rmSync(dest, { recursive: true, force: true });
  fs.mkdirSync(dest, { recursive: true });
  for (const file of ["package.json", "package-lock.json"]) fs.copyFileSync(path.join(desktopDir, "sandbox-runtime", file), path.join(dest, file));
  npm(["ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"], { cwd: dest });
  const root = path.join(dest, "node_modules/@anthropic-ai/sandbox-runtime");
  for (const other of [LINUX ? "seccomp/arm64" : "seccomp", WINDOWS ? "srt-win/arm64" : "srt-win"]) fs.rmSync(path.join(root, "vendor", other), { recursive: true, force: true });
  const foreign = foreignBinaries(dest, TARGET);
  if (foreign.length) throw new Error(`stage/sandbox-runtime has native binaries that are not ${TARGET_NAME}: ${foreign.join(", ")}`);
  console.log(`staged sandbox runtime ${JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version}`);
}

/**
 * Stage the sandbox image that scripts/build-sandbox-image.mjs wrote (CI
 * passes it as an artifact). Without SKYNET_SANDBOX_IMAGE_DIR the app still
 * builds, and its onboarding reports the missing image. The Windows and Linux apps have a folder
 * for each processor type of Docker, and need amd64. arm64 is optional: with both images
 * the installer is larger than the NSIS limit of about 2 GB.
 */
async function stageSandboxImage() {
  const src = process.env.SKYNET_SANDBOX_IMAGE_DIR;
  if (!src) {
    console.warn("SKYNET_SANDBOX_IMAGE_DIR is not set: this build has no sandbox image, and jobs cannot run");
    return;
  }
  if (TARGET === "darwin") return stageImage(src, path.join(stageDir, "sandbox-image"));
  for (const arch of ["amd64", "arm64"]) {
    const from = path.join(src, arch);
    if (arch !== "amd64" && !fs.existsSync(from)) continue;
    // The backend refuses an image without it, and build-sandbox-image.mjs writes it only with --arch.
    const { imageId } = JSON.parse(fs.readFileSync(path.join(from, "image.json"), "utf8"));
    if (!imageId) throw new Error(`${from} has no imageId: build the image with --arch ${arch}`);
    await stageImage(from, path.join(stageDir, "sandbox-image", arch));
  }
}

async function stageEngine() {
  const { SKYNET_ENGINE_BUILD_T3: t3, SKYNET_ENGINE_BUILD_NODE: node, SKYNET_ENGINE_BUILD_ADAPTER: adapter, SKYNET_ENGINE_BUNDLE: bundle } = process.env;
  if (bundle) {
    useEngineBundle(bundle);
    console.log(`staged the chat engine from ${bundle}`);
    return true;
  }
  if (!t3 || !node) {
    console.warn("SKYNET_ENGINE_BUILD_T3 or SKYNET_ENGINE_BUILD_NODE is not set: this build has no chat engine");
    return false;
  }
  const { openPoints } = await buildEngineBundle({ t3, node, adapter: adapter || undefined });
  console.log(`staged the chat engine. Open licence points: ${openPoints.length} (stage/engine/licenses/OPEN-POINTS.txt)`);
  return true;
}

/** Without SKYNET_WSL_ENGINE_DIR the app still builds, and it does not offer to run only in WSL. */
function stageWslEngine() {
  const src = process.env.SKYNET_WSL_ENGINE_DIR;
  if (!src) {
    console.warn("SKYNET_WSL_ENGINE_DIR is not set: this build cannot run the chat engine in WSL");
    return;
  }
  useWslEngine(src);
  console.log(`staged the Linux chat engine for WSL from ${src}`);
}

async function stageImage(src, dest) {
  const info = JSON.parse(fs.readFileSync(path.join(src, "image.json"), "utf8"));
  const tar = path.join(src, "image.tar");
  const digest = await sha256File(tar);
  if (digest !== info.tarSha256) throw new Error(`sandbox image tar checksum mismatch: ${digest}, expected ${info.tarSha256}`);
  fs.mkdirSync(dest, { recursive: true });
  fs.copyFileSync(tar, path.join(dest, "image.tar"));
  fs.writeFileSync(path.join(dest, "image.json"), `${JSON.stringify(info, null, 2)}\n`);
  console.log(`staged sandbox image ${info.reference} (${info.digest})`);
}

async function stageStack() {
  fs.rmSync(stageDir, { recursive: true, force: true });
  fs.mkdirSync(stageDir, { recursive: true });
  stageBackend();
  stageFrontend();
  if (WINDOWS) {
    await stageUvForWindows();
    await stagePostgresForWindows();
    await stageGitForWindows();
  } else if (LINUX) {
    // No Git: a Linux user installs it with the system, and the .deb asks for it.
    await stageUv();
    await stagePostgresForLinux();
    fs.cpSync(path.join(desktopDir, "gnome-extension"), path.join(stageDir, "gnome-extension"), { recursive: true });
    stageTinyasr();
  } else {
    await stageUv();
    await stageContainer();
    stageTinyasr();
  }
  stagePi();
  stageSandboxRuntime();
  await stageSandboxImage();
  await stageEngine();
  if (WINDOWS) stageWslEngine();
  if (TARGET !== "darwin") {
    const foreign = foreignBinaries(stageDir, TARGET);
    if (foreign.length) throw new Error(`stage/ has native binaries that are not ${TARGET_NAME}: ${foreign.join(", ")}`);
  }
  writeDatabaseFile(stageDir);
  // The app copies the bundle into Application Support once per bundle id.
  let commit = "nogit";
  try {
    commit = execFileSync("git", ["rev-parse", "--short=12", "HEAD"], { cwd: repoRoot, encoding: "utf8" }).trim();
  } catch {
    // Source tarballs have no git metadata; the timestamp still makes the id unique.
  }
  fs.writeFileSync(path.join(stageDir, "bundle-id.txt"), `${pkg.version}-${commit}-${Date.now()}\n`);
}

const mode = process.argv[2];
if (mode === "app") await buildApp();
else if (mode === "stack") await stageStack();
else if (mode === "pi") stagePi();
else if (mode === "engine") process.exitCode = (await stageEngine()) ? 0 : 1;
else if (mode === "sandbox-runtime") stageSandboxRuntime();
else if (mode === "tinyasr") stageTinyasr();
else if (mode === "dev") await dev();
else if (mode === "start") await start();
else {
  console.error("usage: bundle-resources.mjs app|stack|pi|engine|sandbox-runtime|tinyasr|dev|start");
  process.exit(2);
}
