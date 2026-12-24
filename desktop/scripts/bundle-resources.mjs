#!/usr/bin/env node
// Build steps for the desktop app.
//   app:   compile main, preload and renderer into out/
//   stack: stage the backend, the standalone frontend, a pinned uv binary, the pinned
//          Apple `container` CLI, the pinned Pi agent harness, the pinned OS sandbox
//          runtime and the sandbox image
//          (SKYNET_SANDBOX_IMAGE_DIR) into stage/
//   pi:    stage only the pinned Pi into stage/pi
//   sandbox-runtime: stage only the pinned OS sandbox runtime into stage/sandbox-runtime
//   dev:   build app, then rebuild on every save and run Electron (the app reloads itself)
//   start: build app once, then run Electron
// electron-builder copies stage/ into Skynet.app/Contents/Resources (see electron-builder.yml).
import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import * as esbuild from "esbuild";
import { foreignBinaries, pruneForeignPrebuilds } from "./prune-prebuilds.mjs";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = path.resolve(desktopDir, "..");
const outDir = path.join(desktopDir, "out");
const stageDir = path.join(desktopDir, "stage");
const pkg = JSON.parse(fs.readFileSync(path.join(desktopDir, "package.json"), "utf8"));

// uv is pinned by version and checksum; a release asset that changes upstream fails the build.
// The app is arm64 only: Apple `container` needs Apple silicon.
const UV_VERSION = "0.13.4";
const UV_ASSET = { triple: "aarch64-apple-darwin", sha256: "e0b1d4743ce64c55d9f0f4a444afa6b81125680070ee04e853fcd0f6c1ebf8f1" };

// Apple `container` is pinned the same way. Its installer pkg needs an admin
// password (it installs to /usr/local as root), so the build expands the pkg
// and the app ships the payload: the CLI, the API server and the plugins that
// `run`, images and networking need. The build, builder and cluster plugins
// stay out (about 290 MB). Apple's signatures stay (electron-builder.yml signIgnore),
// because the runtime and network plugins carry the virtualization entitlement.
const CONTAINER_VERSION = "1.7.1";
const CONTAINER_PKG_SHA256 = "b6739caf3d47ca53a78f1a7edf32521420a75c7941838c3cefa75f30b80f5a97";
const CONTAINER_PLUGINS = ["container-core-images", "container-network-vmnet", "container-runtime-linux", "machine-apiserver"];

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
      external: ["electron", "electron-updater"],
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
  return process.platform === "darwin" ? devAppBinary() : path.join(desktopDir, "node_modules/.bin/electron");
}

/**
 * The Dock takes its hover name from the bundle folder and its menu bar name
 * from Info.plist, so dev runs a copy of Electron.app named Skynet.app.
 * Copied again only when the Electron version changes.
 */
function devAppBinary() {
  const source = path.join(desktopDir, "node_modules/electron/dist");
  const app = path.join(desktopDir, "dev-app/Skynet.app");
  const stamp = path.join(desktopDir, "dev-app/version");
  const version = fs.readFileSync(path.join(source, "version"), "utf8");
  if (!fs.existsSync(stamp) || fs.readFileSync(stamp, "utf8") !== version) {
    fs.rmSync(path.dirname(app), { recursive: true, force: true });
    execFileSync("ditto", [path.join(source, "Electron.app"), app]);
    const plist = path.join(app, "Contents/Info.plist");
    for (const [key, value] of [["CFBundleName", "Skynet"], ["CFBundleDisplayName", "Skynet"]]) {
      execFileSync("plutil", ["-replace", key, "-string", value, plist]);
    }
    fs.writeFileSync(stamp, version);
  }
  const plist = path.join(app, "Contents/Info.plist");
  // The Dock shows the bundle's icon, and Electron's own bundle carries the Electron logo.
  fs.copyFileSync(path.join(desktopDir, "build/icon.icns"), path.join(app, "Contents/Resources/icon.icns"));
  execFileSync("plutil", ["-replace", "CFBundleIconFile", "-string", "icon.icns", plist]);
  // The Dock finds a minimized window's badge by bundle id. An id shared by the copies of
  // several worktrees shows the icon of any one of them, so each copy gets its own id.
  const copyId = createHash("sha256").update(desktopDir).digest("hex").slice(0, 8);
  execFileSync("plutil", ["-replace", "CFBundleIdentifier", "-string", `com.skynet.desktop.dev.${copyId}`, plist]);
  // skynet:// (SKY-228): macOS routes the scheme only to bundles that declare it,
  // and Launch Services must see the edited Info.plist. Runs on every start so
  // an existing dev copy gets it too.
  const urlTypes = JSON.stringify([{ CFBundleURLName: "Skynet", CFBundleURLSchemes: ["skynet"] }]);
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
    if (!fs.existsSync(path.join(frontendDir, "node_modules"))) run("npm", ["ci", "--no-audit", "--no-fund"], { cwd: frontendDir, env });
    run("node", ["scripts/generate-third-party-licenses.mjs"], { cwd: frontendDir, env });
    run("npm", ["run", "build"], { cwd: frontendDir, env });
  }
  if (!fs.existsSync(path.join(standalone, "server.js"))) {
    throw new Error("frontend/.next/standalone/server.js is missing; next.config.ts must keep output: \"standalone\"");
  }
  const target = path.join(stageDir, "frontend");
  fs.cpSync(standalone, target, { recursive: true, verbatimSymlinks: true });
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
  run("npm", ["ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"], { cwd: dest });
  const pinned = JSON.parse(fs.readFileSync(path.join(dest, "package.json"), "utf8")).dependencies["@earendil-works/pi-coding-agent"];
  const installed = JSON.parse(fs.readFileSync(path.join(dest, "node_modules/@earendil-works/pi-coding-agent/package.json"), "utf8")).version;
  if (installed !== pinned) throw new Error(`Pi ${installed} is installed, but desktop/pi/package.json pins ${pinned}`);
  pruneForeignPrebuilds(path.join(dest, "node_modules"));
  const foreign = foreignBinaries(dest);
  if (foreign.length) throw new Error(`stage/pi has native binaries that are not darwin arm64: ${foreign.join(", ")}`);
  console.log(`staged pi ${installed}`);
}

/**
 * Stage stage/sandbox-runtime/node_modules from desktop/sandbox-runtime, as stagePi
 * does for Pi. The backend starts its CLI around the chat's commands
 * (src/main/sandbox-runtime.ts). The package has helper programs for Linux and
 * Windows that the Mac app cannot use or sign, so they go.
 */
function stageSandboxRuntime() {
  const dest = path.join(stageDir, "sandbox-runtime");
  fs.rmSync(dest, { recursive: true, force: true });
  fs.mkdirSync(dest, { recursive: true });
  for (const file of ["package.json", "package-lock.json"]) fs.copyFileSync(path.join(desktopDir, "sandbox-runtime", file), path.join(dest, file));
  run("npm", ["ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"], { cwd: dest });
  const root = path.join(dest, "node_modules/@anthropic-ai/sandbox-runtime");
  for (const other of ["seccomp", "srt-win"]) fs.rmSync(path.join(root, "vendor", other), { recursive: true, force: true });
  const foreign = foreignBinaries(dest);
  if (foreign.length) throw new Error(`stage/sandbox-runtime has native binaries that are not darwin arm64: ${foreign.join(", ")}`);
  console.log(`staged sandbox runtime ${JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8")).version}`);
}

/**
 * Stage the sandbox image that scripts/build-sandbox-image.mjs wrote (CI
 * passes it as an artifact). Without SKYNET_SANDBOX_IMAGE_DIR the app still
 * builds, and its onboarding reports the missing image.
 */
async function stageSandboxImage() {
  const src = process.env.SKYNET_SANDBOX_IMAGE_DIR;
  if (!src) {
    console.warn("SKYNET_SANDBOX_IMAGE_DIR is not set: this build has no sandbox image, and jobs cannot run");
    return;
  }
  const info = JSON.parse(fs.readFileSync(path.join(src, "image.json"), "utf8"));
  const tar = path.join(src, "image.tar");
  const digest = await sha256File(tar);
  if (digest !== info.tarSha256) throw new Error(`sandbox image tar checksum mismatch: ${digest}, expected ${info.tarSha256}`);
  const dest = path.join(stageDir, "sandbox-image");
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
  await stageUv();
  await stageContainer();
  stagePi();
  stageSandboxRuntime();
  await stageSandboxImage();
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
else if (mode === "sandbox-runtime") stageSandboxRuntime();
else if (mode === "dev") await dev();
else if (mode === "start") await start();
else {
  console.error("usage: bundle-resources.mjs app|stack|pi|sandbox-runtime|dev|start");
  process.exit(2);
}
