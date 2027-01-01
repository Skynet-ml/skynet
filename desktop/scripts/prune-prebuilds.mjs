// Delete the native prebuilds that the app cannot load: the arm64 Mac app (SKY-1343), the x64 Windows app (SKY-1477) or the x64 Linux app.
// A separate module, so the tests can import it without running a bundle step.
import fs from "node:fs";
import path from "node:path";

/** @typedef {"darwin" | "win32" | "linux"} Target The app: "darwin" is the arm64 Mac app. The other two are x64 apps. */

const APP_NAMES = { darwin: "arm64 Mac", win32: "x64 Windows", linux: "x64 Linux" };

/**
 * On the Mac, keep a prebuild folder only if it is a Mac build that holds arm64,
 * such as `darwin-arm64` or the universal `darwin-x64+arm64`. electron-builder
 * signs each Mach-O file in the app, and a Linux or Windows binary in Resources
 * can fail signing or notarization. On Windows, keep only `win32-x64`, and on Linux only `linux-x64`.
 * @param {string} name Name of a folder inside a `prebuilds` folder.
 * @param {Target} target The app that gets the files.
 * @returns {boolean} True when the app can load this build.
 */
function runsOnTheApp(name, target) {
  if (target !== "darwin") return name === `${target}-x64`;
  return name.startsWith("darwin-") && name.includes("arm64");
}

/**
 * Return the package that holds a `prebuilds` folder: the nearest folder above it with a package.json.
 * @param {string} prebuilds A `prebuilds` folder.
 * @param {string} root The folder that the search started from; the search stops there.
 * @returns {string} The package folder, or `root` when no package.json is found.
 */
function packageOf(prebuilds, root) {
  for (let dir = path.dirname(prebuilds); dir.startsWith(root) && dir !== root; dir = path.dirname(dir)) {
    if (fs.existsSync(path.join(dir, "package.json"))) return dir;
  }
  return root;
}

/**
 * Delete every prebuild that the app cannot load, under each `prebuilds` folder in `root`.
 * A package can keep one `prebuilds` folder for each OS (pi-tui has
 * native/linux/prebuilds), so the check for a build that the app can load is per package.
 * @param {string} root Folder to search for `prebuilds` folders.
 * @param {Target} [target] The app that gets the files.
 * @throws {Error} When a package keeps no build, because the app would then fail at run time.
 */
export function pruneForeignPrebuilds(root, target = "darwin") {
  /** @type {Map<string, string[]>} Package folder to the prebuilds that it keeps. */
  const kept = new Map();
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (!entry.isDirectory()) continue;
      const child = path.join(dir, entry.name);
      if (entry.name !== "prebuilds") {
        walk(child);
        continue;
      }
      const pkg = packageOf(child, root);
      if (!kept.has(pkg)) kept.set(pkg, []);
      for (const build of fs.readdirSync(child)) {
        if (runsOnTheApp(build, target)) kept.get(pkg).push(build);
        else fs.rmSync(path.join(child, build), { recursive: true, force: true });
      }
    }
  };
  walk(root);
  for (const [pkg, builds] of kept) {
    if (builds.length === 0) throw new Error(`${pkg} has no ${APP_NAMES[target]} build`);
  }
}

const CPU_ARM64 = 0x0100000c;
const ELF = 0x7f454c46;
const ELF_X64 = 0x3e;
// x64 Windows also runs 32-bit programs, and Git for Windows has one.
const PE_MACHINES_ON_X64 = [0x8664, 0x014c];

/** Tell whether a file header is a Mach-O or a universal file, of any CPU. */
function isMacBinary(head) {
  const magic = head.readUInt32BE(0);
  if ([0xfeedface, 0xfeedfacf, 0xcefaedfe, 0xcffaedfe].includes(magic)) return true;
  if (magic !== 0xcafebabe && magic !== 0xcafebabf) return false;
  // The same check for Java class files as in isForeignBinary.
  const slices = head.readUInt32BE(4);
  return slices > 0 && slices <= 20;
}

/** Return the CPU of a Windows program, or null when the header is not one. */
function peMachine(head) {
  if (head.readUInt16BE(0) !== 0x4d5a || head.length < 64) return null;
  // The word at byte 60 gives the place of the PE header. "PE\0\0" starts it, and the CPU comes next.
  const pe = head.readUInt32LE(60);
  if (pe + 6 > head.length || head.readUInt32BE(pe) !== 0x50450000) return null;
  return head.readUInt16LE(pe + 4);
}

/**
 * Tell whether a file header is a native binary that the x64 Windows app cannot run.
 * @param {Buffer} head The first bytes of the file.
 * @returns {boolean} True for ELF, for every Mach-O or universal file, and for a Windows file of another CPU.
 */
function isForeignOnWindows(head) {
  if (head.length < 8) return false;
  if (head.readUInt32BE(0) === ELF || isMacBinary(head)) return true;
  const machine = peMachine(head);
  return machine !== null && !PE_MACHINES_ON_X64.includes(machine);
}

/**
 * Tell whether a file header is a native binary that the x64 Linux app cannot run.
 * @param {Buffer} head The first bytes of the file.
 * @returns {boolean} True for every Mac or Windows program, and for an ELF file of another CPU.
 */
function isForeignOnLinux(head) {
  if (head.length < 20) return false;
  if (head.readUInt32BE(0) === ELF) return head.readUInt16LE(18) !== ELF_X64;
  return isMacBinary(head) || peMachine(head) !== null;
}

/**
 * Tell whether a file header is a native binary that the arm64 Mac app cannot load.
 * Magic bytes decide, not the extension: some WebAssembly modules end in `.so`.
 * @param {Buffer} head The first bytes of the file.
 * @returns {boolean} True for ELF, for a Mach-O file of another CPU, and for a 32-bit or 64-bit universal file with no arm64 slice.
 */
function isForeignBinary(head) {
  if (head.length < 8) return false;
  if (head.readUInt32BE(0) === ELF) return true;
  const magic = head.readUInt32LE(0);
  if (magic === 0xfeedfacf) return head.readUInt32LE(4) !== CPU_ARM64;
  if (magic === 0xfeedface || magic === 0xcefaedfe || magic === 0xcffaedfe) return true;
  const fat = head.readUInt32BE(0);
  if (fat === 0xcafebabe || fat === 0xcafebabf) {
    // Java class files share the 32-bit magic; their next word is a version above 40, never a small slice count.
    const slices = head.readUInt32BE(4);
    if (slices === 0 || slices > 20) return false;
    const entry = fat === 0xcafebabe ? 20 : 32;
    for (let i = 0; i < slices && 8 + entry * i + 4 <= head.length; i++) {
      if (head.readUInt32BE(8 + entry * i) === CPU_ARM64) return false;
    }
    return true;
  }
  return false;
}

/**
 * List the native binaries under `root` that the app cannot load.
 * @param {string} root Folder to search.
 * @param {Target} [target] The app that gets the files.
 * @returns {string[]} The paths of the foreign binaries, relative to `root`.
 * @throws {Error} When a file cannot be read; the message names the file.
 */
export function foreignBinaries(root, target = "darwin") {
  const isForeign = { darwin: isForeignBinary, win32: isForeignOnWindows, linux: isForeignOnLinux }[target];
  const found = [];
  // A PE header can start after the first 512 bytes.
  const head = Buffer.alloc(target === "darwin" ? 512 : 4096);
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const file = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(file);
      if (!entry.isFile()) continue;
      let size;
      try {
        const fd = fs.openSync(file, "r");
        try {
          size = fs.readSync(fd, head, 0, head.length, 0);
        } finally {
          fs.closeSync(fd);
        }
      } catch (error) {
        throw new Error(`cannot read ${path.relative(root, file)}: ${error.message}`, { cause: error });
      }
      if (isForeign(head.subarray(0, size))) found.push(path.relative(root, file));
    }
  };
  walk(root);
  return found;
}
