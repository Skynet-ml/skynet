// Delete the native prebuilds that the arm64 Mac app cannot load (SKY-1343).
// A separate module, so the tests can import it without running a bundle step.
import fs from "node:fs";
import path from "node:path";

/**
 * Keep a prebuild folder only if it is a Mac build that holds arm64, such as
 * `darwin-arm64` or the universal `darwin-x64+arm64`. electron-builder signs
 * each Mach-O file in the app, and a Linux or Windows binary in Resources can
 * fail signing or notarization.
 * @param {string} name Name of a folder inside a `prebuilds` folder.
 * @returns {boolean} True when the app can load this build.
 */
function runsOnTheApp(name) {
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
 * native/linux/prebuilds), so the check for an arm64 Mac build is per package.
 * @param {string} root Folder to search for `prebuilds` folders.
 * @throws {Error} When a package keeps no arm64 Mac build, because the app would then fail at run time.
 */
export function pruneForeignPrebuilds(root) {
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
      for (const target of fs.readdirSync(child)) {
        if (runsOnTheApp(target)) kept.get(pkg).push(target);
        else fs.rmSync(path.join(child, target), { recursive: true, force: true });
      }
    }
  };
  walk(root);
  for (const [pkg, targets] of kept) {
    if (targets.length === 0) throw new Error(`${pkg} has no arm64 Mac build`);
  }
}

const CPU_ARM64 = 0x0100000c;

/**
 * Tell whether a file header is a native binary that the arm64 Mac app cannot load.
 * Magic bytes decide, not the extension: some WebAssembly modules end in `.so`.
 * @param {Buffer} head The first bytes of the file.
 * @returns {boolean} True for ELF, for a Mach-O file of another CPU, and for a 32-bit or 64-bit universal file with no arm64 slice.
 */
function isForeignBinary(head) {
  if (head.length < 8) return false;
  if (head.readUInt32BE(0) === 0x7f454c46) return true;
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
 * List the ELF and Mach-O files under `root` that the arm64 Mac app cannot load.
 * @param {string} root Folder to search.
 * @returns {string[]} The paths of the foreign binaries, relative to `root`.
 * @throws {Error} When a file cannot be read; the message names the file.
 */
export function foreignBinaries(root) {
  const found = [];
  const head = Buffer.alloc(512);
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
      if (isForeignBinary(head.subarray(0, size))) found.push(path.relative(root, file));
    }
  };
  walk(root);
  return found;
}
