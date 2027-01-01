#!/usr/bin/env node
// Make the engine bundle: the T3 server, our adapter (engine.mjs) and a separate Node.
//
//   node scripts/engine-bundle.mjs --t3 <checkout> --node <Node folder> [--adapter <folder>] [--out <folder>]
//
// The checkout must be a built T3 at the commit in engine/pin.json. The Node folder is an
// unpacked official Node release for this computer. Nothing is written to the checkout.
// Each bundle is built on its own system: T3's install holds the native files of that system only.
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import * as esbuild from "esbuild";
import { buildGuestPages } from "../../local-engine/guest/build.mjs";
import { foreignBinaries, pruneForeignPrebuilds } from "./prune-prebuilds.mjs";
import { engineMigration } from "./release-database.mjs";

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const DEFAULT_ADAPTER = path.resolve(desktopDir, "..", "local-engine");
export const DEFAULT_OUT = path.join(desktopDir, "stage", "engine");
/** The same name as in src/main/wsl-engine.ts. */
const WSL_ARCHIVE = "wsl-runtime.tar.gz";

/** @returns {{ t3Commit: string, nodeVersion: string, nodeSha256: Record<string, string>, machO: string[] }} The versions that the app ships. */
export function readPin() {
  return JSON.parse(fs.readFileSync(path.join(desktopDir, "engine", "pin.json"), "utf8"));
}

// The package with the native files of each system, under the package that needs it.
const NATIVE_PACKAGES = {
  darwin: {
    "@ff-labs/fff-node": "@ff-labs/fff-bin-darwin-arm64",
    "ffi-rs": "@yuuang/ffi-rs-darwin-arm64",
    koffi: "@koromix/koffi-darwin-arm64",
    "transcribe-cpp": "@transcribe-cpp/darwin-arm64-metal",
    "@cursor/sdk": "@cursor/sdk-darwin-arm64",
  },
  win32: {
    "@ff-labs/fff-node": "@ff-labs/fff-bin-win32-x64",
    "ffi-rs": "@yuuang/ffi-rs-win32-x64-msvc",
    koffi: "@koromix/koffi-win32-x64",
    "transcribe-cpp": "@transcribe-cpp/win32-x64-cpu-vulkan",
    "@cursor/sdk": "@cursor/sdk-win32-x64",
  },
  linux: {
    "@ff-labs/fff-node": "@ff-labs/fff-bin-linux-x64-gnu",
    "ffi-rs": "@yuuang/ffi-rs-linux-x64-gnu",
    koffi: "@koromix/koffi-linux-x64",
    "transcribe-cpp": "@transcribe-cpp/linux-x64-cpu-vulkan",
    "@cursor/sdk": "@cursor/sdk-linux-x64",
  },
};
// The parts of a package that nothing loads: sources, other module formats, and a second copy of the Mac's ONNX library.
const UNUSED = {
  "node-pty": /^(third_party|src)(\/|$)/,
  koffi: /^(doc|lib|vendor|cnoke\.cjs)(\/|$)|^src\/.*(\/abi|\.(cc|hh|inc|def|txt))$/,
  "onnxruntime-node": /^(script|lib)(\/|$)|\/libonnxruntime\.1\.\d+\.\d+\.dylib$/,
  "speech-rule-engine": /^(bin|js|mjs)(\/|$)/,
  // Its command line, its own screens, and the scripts that install a browser on the computer.
  "playwright-core": /^(bin|cli\.js|lib\/(entry|tools|vite))(\/|$)/,
  "@cursor/sdk": /^dist\/(esm|bundled)(\/|$)/,
  zod: /^src(\/|$)/,
};
const ONNX_FOLDER = { darwin: "darwin/arm64", win32: "win32/x64", linux: "linux/x64" };
// T3's resource monitor: Rust's name for each system, and the path where the server looks (T3's ResourceMonitorBinary.ts).
export const MONITORS = {
  darwin: { triple: "aarch64-apple-darwin", file: "darwin-arm64/t3-resource-monitor" },
  win32: { triple: "x86_64-pc-windows-msvc", file: "win32-x64/t3-resource-monitor.exe" },
  linux: { triple: "x86_64-unknown-linux-gnu", file: "linux-x64/t3-resource-monitor" },
};
// T3's programs that take a picture of a window on KDE Plasma and on Hyprland (src/main/capture-linux-helper.ts).
export const CAPTURE_HELPERS = { "kde-snap-shot": "kde-capture/t3-kde-snap-shot", "hyprland-snap-shot": "hyprland-capture/t3-hyprland-snap-shot" };
const LICENCE_FILE = /^(licen[cs]e|copying|notice|thirdpartynotices)|\.licen[cs]e$/i;
const OPEN_LICENCES = new Set(["MIT", "MIT-0", "ISC", "0BSD", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "BlueOak-1.0.0", "CC0-1.0", "Unlicense"]);

const readJson = (file) => JSON.parse(fs.readFileSync(file, "utf8"));
const git = (dir, ...args) => execFileSync("git", ["-C", dir, ...args], { encoding: "utf8" }).trim();

/**
 * Stop unless the folder is an unchanged T3 checkout at the pinned commit.
 * @param {string} t3 The checkout.
 * @param {string} commit The commit that the app ships.
 */
export function checkCheckout(t3, commit) {
  // A folder inside another repository would answer with that repository's commit.
  if (!fs.existsSync(path.join(t3, ".git"))) throw new Error(`${t3} is not the top folder of a T3 checkout`);
  const head = git(t3, "rev-parse", "HEAD");
  if (head !== commit) throw new Error(`T3 checkout is at ${head}, but engine/pin.json has ${commit}`);
  const changed = git(t3, "status", "--porcelain");
  if (changed) throw new Error(`the T3 checkout has local changes:\n${changed}`);
}

/** The UTC time of the checkout's commit. The backend uses it to tell which of two T3 versions is newer. */
export function commitDate(t3) {
  return new Date(git(t3, "show", "-s", "--format=%cI", "HEAD")).toISOString();
}

/** The folder of package `name` as code in `from` finds it. pnpm keeps each package's dependencies beside it. */
function packageDir(from, name) {
  for (let dir = fs.realpathSync(from); ; dir = path.dirname(dir)) {
    const found = path.join(dir, "node_modules", name);
    if (fs.existsSync(path.join(found, "package.json"))) return fs.realpathSync(found);
    if (dir === path.dirname(dir)) throw new Error(`${name} is not installed for ${from}`);
  }
}

/** The folders of a package and of all packages that it needs, for a package whose code is inside the app. */
export function packageTree(from, name, found = new Set()) {
  const dir = packageDir(from, name);
  if (found.has(dir)) return found;
  found.add(dir);
  for (const one of Object.keys(readJson(path.join(dir, "package.json")).dependencies ?? {})) packageTree(dir, one, found);
  return found;
}

/** The packages that T3's server loads from beside its dist, with the folder of each. */
function externalPackages(t3, target) {
  const server = path.join(t3, "apps", "server");
  const packages = {};
  const add = (from, ...names) => {
    for (const name of names) packages[name] = packageDir(from, name);
  };
  add(server, "undici", "@ff-labs/fff-node", "node-pty", "koffi", "transcribe-cpp", "onnxruntime-node", "@breezystack/lamejs", "speech-rule-engine", "playwright-core", "@cursor/sdk");
  add(packages["@ff-labs/fff-node"], "ffi-rs");
  add(packages["node-pty"], "node-addon-api");
  add(packages["onnxruntime-node"], "onnxruntime-common");
  add(packages["speech-rule-engine"], "@xmldom/xmldom", "commander", "wicked-good-xpath");
  add(packages["@cursor/sdk"], "@statsig/js-client", "zod");
  add(packages["@statsig/js-client"], "@statsig/client-core");
  for (const [name, native] of Object.entries(NATIVE_PACKAGES[target])) add(packages[name], native);
  return packages;
}

/** Copy a package without its dependencies, its types and the parts that `target` does not use. */
export function copyPackage(name, from, to, target) {
  fs.cpSync(from, to, {
    recursive: true,
    dereference: true,
    filter: (file) => {
      const relative = path.relative(from, file).split(path.sep).join("/");
      if (relative.split("/").includes("node_modules") || /\.(pdb|map|d\.[cm]?ts)$/.test(relative)) return false;
      if (name === "onnxruntime-node" && /^bin\/napi-v6\/./.test(relative)) {
        const kept = `bin/napi-v6/${ONNX_FOLDER[target]}`;
        if (!`${relative}/`.startsWith(`${kept}/`) && !kept.startsWith(`${relative}/`)) return false;
      }
      return !UNUSED[name]?.test(relative);
    },
  });
}

/** The package folder that holds a source file, or null for T3's and our own source. */
function packageOfSource(file) {
  const normal = file.split(path.sep).join("/");
  const marker = "/node_modules/";
  const at = normal.lastIndexOf(marker);
  if (at < 0) return null;
  const parts = normal.slice(at + marker.length).split("/");
  return normal.slice(0, at + marker.length) + parts.slice(0, parts[0].startsWith("@") ? 2 : 1).join("/");
}

/** The package folders whose code is inside T3's dist. The source maps name each source file. */
function packagesInDist(dist) {
  const found = new Set();
  for (const file of fs.readdirSync(dist, { recursive: true })) {
    if (!file.endsWith(".map")) continue;
    const map = path.join(dist, file);
    for (const source of readJson(map).sources) {
      const dir = packageOfSource(path.resolve(path.dirname(map), source));
      if (dir) found.add(dir);
    }
  }
  if (!found.size) throw new Error(`${dist} has no source maps, so the licence list cannot be made`);
  return found;
}

/**
 * Build one of T3's Rust programs (a folder in native/) and put it at `dest`.
 * Cargo writes to a folder outside the checkout, so the checkout stays unchanged.
 * @returns {{ name: string, version: string, license: string | null, dir: string }[]} The crates inside it.
 */
function buildProgram(t3, name, triple, dest) {
  const manifest = path.join(t3, "native", name, "Cargo.toml");
  const cargo = (args, options) => {
    try {
      return execFileSync("cargo", [...args, "--locked", "--manifest-path", manifest], { maxBuffer: 64 * 1024 * 1024, ...options });
    } catch (error) {
      if (error.code === "ENOENT") throw new Error(`${name} needs Rust: install it, so that \`cargo\` is on the PATH`);
      throw error;
    }
  };
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-cargo-"));
  try {
    cargo(["build", "--release", "--target", triple, "--target-dir", temp], { stdio: "inherit" });
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.copyFileSync(path.join(temp, triple, "release", path.basename(dest)), dest);
    fs.chmodSync(dest, 0o755);
  } finally {
    fs.rmSync(temp, { recursive: true, force: true });
  }
  return cratesOf(JSON.parse(cargo(["metadata", "--format-version", "1", "--filter-platform", triple], { encoding: "utf8" })));
}

/**
 * The crates of a `cargo metadata` answer, without T3's own.
 * @param {{ packages: { name: string, version: string, license: string | null, manifest_path: string, source: string | null }[] }} metadata
 */
export function cratesOf({ packages }) {
  return packages
    .filter(({ source }) => source !== null)
    .map(({ name, version, license, manifest_path }) => ({ name, version, license, dir: path.dirname(manifest_path) }));
}

/** Whether the user may choose a known open licence. Crates write "MIT OR Apache-2.0", and old ones "MIT/Apache-2.0". */
export function isOpenLicence(license) {
  return typeof license === "string" && license.split(/ OR |\//).some((one) => OPEN_LICENCES.has(one.trim()));
}

/**
 * Write the licence texts of all shipped code, and list what a person must still settle.
 * @returns {string[]} One line for each missing licence text or licence that is not a known open one.
 */
export function writeLicences(out, t3, node, packageDirs, crates) {
  const dir = path.join(out, "licenses");
  fs.mkdirSync(dir);
  fs.copyFileSync(path.join(t3, "LICENSE"), path.join(dir, "T3-LICENSE.txt"));
  fs.copyFileSync(path.join(node, "LICENSE"), path.join(dir, "node-LICENSE.txt"));
  const notices = new Map();
  const open = new Set();
  if (crates.length) open.add("Rust standard library, inside the programs of T3: add its licence text (MIT OR Apache-2.0)");
  const parts = [...packageDirs].map((dir) => ({ ...readJson(path.join(dir, "package.json")), dir }));
  for (const { name, version, license, dir: from } of [...parts, ...crates]) {
    const id = `${name}@${version}`;
    const texts = ["", "licenses", ...(name === "playwright-core" ? ["lib"] : [])]
      .filter((sub) => fs.existsSync(path.join(from, sub)))
      .flatMap((sub) => fs.readdirSync(path.join(from, sub)).map((file) => path.join(sub, file)))
      .filter((file) => LICENCE_FILE.test(path.basename(file)) && fs.statSync(path.join(from, file)).isFile());
    if (!texts.length) open.add(`${id}: no licence text in the package (${license ?? "no licence named"})`);
    if (!isOpenLicence(license)) open.add(`${id}: a person must read its terms (${license ?? "no licence named"})`);
    const body = texts.map((file) => fs.readFileSync(path.join(from, file), "utf8").trim()).join("\n\n");
    notices.set(id, `${id}\nLicence: ${license ?? "not named"}\n\n${body || "The package has no licence text."}`);
  }
  const sorted = [...notices.keys()].sort().map((id) => notices.get(id));
  fs.writeFileSync(path.join(dir, "packages.txt"), `${sorted.join(`\n\n${"-".repeat(72)}\n\n`)}\n`);
  const missing = [...open].sort();
  fs.writeFileSync(path.join(dir, "OPEN-POINTS.txt"), missing.length ? `${missing.join("\n")}\n` : "None\n");
  return missing;
}

/** Every Mach-O file under `root`, relative to it. Each one needs a signature in the Mac app. */
export function machOFiles(root) {
  const head = Buffer.alloc(4);
  return fs.readdirSync(root, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => path.join(entry.parentPath, entry.name))
    .filter((file) => {
      const fd = fs.openSync(file, "r");
      try {
        return fs.readSync(fd, head, 0, 4, 0) === 4 && [0xfeedfacf, 0xfeedface, 0xbebafeca, 0xbfbafeca].includes(head.readUInt32LE(0));
      } finally {
        fs.closeSync(fd);
      }
    })
    .map((file) => path.relative(root, file).split(path.sep).join("/"))
    .sort();
}

/**
 * Build the bundle.
 * @param {{ t3: string, node: string, adapter?: string, out?: string, target?: "darwin" | "win32" | "linux" }} options
 * @returns {Promise<{ out: string, openPoints: string[] }>}
 */
export async function buildEngineBundle({ t3, node, adapter = DEFAULT_ADAPTER, out = DEFAULT_OUT, target = process.platform }) {
  if (!NATIVE_PACKAGES[target]) throw new Error(`no engine bundle for ${target}`);
  const pin = readPin();
  t3 = fs.realpathSync(t3);
  checkCheckout(t3, pin.t3Commit);
  const dist = path.join(t3, "apps", "server", "dist");
  if (!fs.existsSync(path.join(dist, "bin.mjs"))) throw new Error(`${dist} is not built: run "pnpm run build:bundle" in apps/server`);
  // The adapter uses T3's own schemas, so it must be built against the same checkout as the server.
  const linked = path.join(adapter, "node_modules", ".t3-checkout");
  if (!fs.existsSync(linked) || fs.realpathSync(fs.readFileSync(linked, "utf8").trim()) !== t3) {
    throw new Error(`${adapter} is not linked to ${t3}: run "sh scripts/link-t3.sh ${t3}" there`);
  }
  const nodeName = target === "win32" ? "node.exe" : "node";
  const nodeFile = path.join(node, target === "win32" ? "" : "bin", nodeName);
  const version = execFileSync(nodeFile, ["--version"], { encoding: "utf8" }).trim();
  if (version !== `v${pin.nodeVersion}`) throw new Error(`${nodeFile} is ${version}, but engine/pin.json has v${pin.nodeVersion}`);

  fs.rmSync(out, { recursive: true, force: true });
  fs.mkdirSync(path.join(out, "t3"), { recursive: true });
  fs.copyFileSync(nodeFile, path.join(out, nodeName));
  fs.chmodSync(path.join(out, nodeName), 0o755);

  const { metafile } = await esbuild.build({
    entryPoints: [path.join(adapter, "src", "main.ts")],
    outfile: path.join(out, "engine.mjs"),
    absWorkingDir: adapter,
    bundle: true,
    minify: true,
    platform: "node",
    format: "esm",
    target: "node26",
    metafile: true,
    logLevel: "warning",
    // Some bundled packages still call require().
    banner: { js: 'import { createRequire as __cr } from "node:module"; const require = __cr(import.meta.url);' },
  });

  fs.cpSync(dist, path.join(out, "t3", "dist"), { recursive: true, filter: (file) => !file.endsWith(".map") });
  // T3's server sends these files for each address that is not one of its own routes.
  const pages = await buildGuestPages(esbuild, path.join(out, "t3", "dist", "client"));
  const { triple, file: monitor } = MONITORS[target];
  const crates = buildProgram(t3, "resource-monitor", triple, path.join(out, "t3", "dist", "resource-monitor", monitor));
  if (target === "linux") {
    for (const [name, file] of Object.entries(CAPTURE_HELPERS)) crates.push(...buildProgram(t3, name, triple, path.join(out, file)));
    // The protocol files of Hyprland have their own licence text inside.
    fs.cpSync(path.join(t3, "native", "hyprland-snap-shot", "protocols"), path.join(out, "hyprland-capture", "protocols"), { recursive: true });
  }
  const packages = externalPackages(t3, target);
  for (const [name, from] of Object.entries(packages)) copyPackage(name, from, path.join(out, "t3", "node_modules", name), target);
  pruneForeignPrebuilds(path.join(out, "t3", "node_modules"), target);
  if (target === "darwin") fs.chmodSync(path.join(out, "t3/node_modules/node-pty/prebuilds/darwin-arm64/spawn-helper"), 0o755);

  const inEngine = [...Object.keys(metafile.inputs), ...pages].map((file) => packageOfSource(fs.realpathSync(path.resolve(adapter, file)))).filter(Boolean);
  const shipped = new Set([...packagesInDist(dist), ...inEngine, ...Object.values(packages), ...packageTree(desktopDir, "dbus-next"), ...(target === "win32" ? packageTree(desktopDir, "ffi-rs") : [])]);
  const openPoints = writeLicences(out, t3, node, shipped, crates);

  const foreign = foreignBinaries(out, target);
  if (foreign.length) throw new Error(`the bundle has native files for another system: ${foreign.join(", ")}`);
  if (target === "darwin") {
    const found = machOFiles(out);
    if (JSON.stringify(found) !== JSON.stringify([...pin.machO].sort())) {
      throw new Error(`the native files changed. Update machO in engine/pin.json after you check them:\n${found.join("\n")}`);
    }
  }
  fs.writeFileSync(path.join(out, "engine.json"), `${JSON.stringify({ t3Commit: pin.t3Commit, t3CommitDate: commitDate(t3), databaseMigration: engineMigration(t3), nodeVersion: pin.nodeVersion, target }, null, 2)}\n`);
  return { out, openPoints };
}

/**
 * Use a bundle that another job made, so that this job runs none of T3's build code.
 * @param {string} from The finished bundle.
 * @param {string} [out] Where the app build reads it.
 * @param {NodeJS.Platform} [target] The system that the app is for.
 */
export function useEngineBundle(from, out = DEFAULT_OUT, target = process.platform) {
  checkMade(from, target);
  fs.rmSync(out, { recursive: true, force: true });
  fs.cpSync(from, out, { recursive: true });
}

/**
 * Put the Linux engine, which another job packed, in the Windows app. The app unpacks it in the
 * Linux system that the user picks, so Windows never runs or unpacks it.
 * @param {string} from The folder with wsl-runtime.tar.gz, its .sha256 file and the engine.json of the bundle.
 * @param {string} [out] Where the app looks for the archive.
 */
export function useWslEngine(from, out = path.join(desktopDir, "stage", "wsl")) {
  checkMade(from, "linux");
  const archive = path.join(from, WSL_ARCHIVE);
  const want = fs.readFileSync(`${archive}.sha256`, "utf8").trim();
  const got = createHash("sha256").update(fs.readFileSync(archive)).digest("hex");
  if (got !== want) throw new Error(`${archive} has the wrong checksum: ${got}, expected ${want}`);
  fs.rmSync(out, { recursive: true, force: true });
  fs.mkdirSync(out, { recursive: true });
  for (const name of [WSL_ARCHIVE, `${WSL_ARCHIVE}.sha256`]) fs.copyFileSync(path.join(from, name), path.join(out, name));
}

function checkMade(from, target) {
  const pin = readPin();
  const made = readJson(path.join(from, "engine.json"));
  for (const [key, want] of Object.entries({ t3Commit: pin.t3Commit, nodeVersion: pin.nodeVersion, target })) {
    if (made[key] !== want) throw new Error(`the engine bundle in ${from} has ${key} ${made[key]}, but this build needs ${want}`);
  }
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { values } = parseArgs({ options: { t3: { type: "string" }, node: { type: "string" }, adapter: { type: "string" }, out: { type: "string" } } });
  if (!values.t3 || !values.node) {
    console.error("usage: engine-bundle.mjs --t3 <T3 checkout> --node <Node folder> [--adapter <folder>] [--out <folder>]");
    process.exit(2);
  }
  const absolute = Object.fromEntries(Object.entries(values).map(([key, value]) => [key, path.resolve(value)]));
  try {
    const { out, openPoints } = await buildEngineBundle(absolute);
    console.log(`engine bundle: ${out}`);
    if (openPoints.length) console.log(`open licence points:\n  ${openPoints.join("\n  ")}`);
  } catch (error) {
    console.error(`engine bundle failed: ${error.message}`);
    process.exit(1);
  }
}
