// electron-builder runs this after it makes an app folder and before it makes the installers.
// It does work for the Linux app only. The rules come from T3's scripts/linux-after-pack.ts.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

// The glibc of the Ubuntu 24.04 that builds the app. A file that needs a newer one is a mistake.
const GLIBC_CEILING = "2.39";

/** Order two versions such as "2.9" and "2.39" by number. */
function compareVersions(left, right) {
  const [a, b] = [left, right].map((version) => version.split(".").map(Number));
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) - (b[i] ?? 0);
  }
  return 0;
}

/**
 * Find the newest glibc that a program needs.
 * @param {string} output The output of `readelf --wide --version-info`.
 * @returns {string | undefined} The version, or undefined when the program needs no glibc.
 */
export function glibcNeed(output) {
  let inNeeds = false;
  let newest;
  for (const line of output.split("\n")) {
    if (line.startsWith("Version ")) inNeeds = line.startsWith("Version needs section ");
    const name = inNeeds ? /\bName:\s+(GLIBC_\S+)/.exec(line)?.[1] : undefined;
    // The loader only warns when a WEAK version is missing.
    if (!name || /\bFlags:[^:]*\bWEAK\b/.test(line)) continue;
    // This name came with glibc 2.36.
    const version = name === "GLIBC_ABI_DT_RELR" ? "2.36" : /^GLIBC_(\d+(?:\.\d+)+)$/.exec(name)?.[1];
    if (!version) throw new Error(`unknown glibc version: ${name}`);
    if (!newest || compareVersions(version, newest) > 0) newest = version;
  }
  return newest;
}

/** List the files under a folder, and take the write permission of other users off each entry. */
export function closeToOthers(entry) {
  const stat = fs.lstatSync(entry);
  if (stat.isSymbolicLink()) return [];
  // Electron's Linux archive can have files that each user can write, and the installers keep the permissions.
  if (stat.mode & 0o022) fs.chmodSync(entry, stat.mode & 0o7755);
  if (!stat.isDirectory()) return stat.isFile() ? [entry] : [];
  return fs.readdirSync(entry).flatMap((name) => closeToOthers(path.join(entry, name)));
}

/** Tell whether a file is a Linux program or library. */
function isElf(file) {
  const fd = fs.openSync(file, "r");
  try {
    const head = Buffer.alloc(4);
    fs.readSync(fd, head, 0, 4, 0);
    return head.readUInt32BE(0) === 0x7f454c46;
  } finally {
    fs.closeSync(fd);
  }
}

/** Read what a program needs, with the tool of the build computer. */
function readelf(file) {
  return execFileSync("readelf", ["--wide", "--version-info", file], {
    encoding: "utf8",
    env: { ...process.env, LC_ALL: "C" },
    maxBuffer: 16 * 1024 * 1024,
  });
}

/** Close the app folder to other users, and tell the .deb which glibc the app needs. */
export default async function afterPack(context, read = readelf) {
  if (context.electronPlatformName !== "linux") return;
  let newest;
  for (const file of closeToOthers(context.appOutDir).filter(isElf)) {
    const need = glibcNeed(read(file));
    if (need && compareVersions(need, GLIBC_CEILING) > 0) throw new Error(`${file} needs glibc ${need}, and the app permits ${GLIBC_CEILING}`);
    if (need && (!newest || compareVersions(need, newest) > 0)) newest = need;
  }
  if (!newest) throw new Error(`no Linux program in ${context.appOutDir}`);
  for (const target of context.targets.filter(({ name }) => name === "deb")) {
    if (!Array.isArray(target.options?.depends)) throw new Error("electron-builder.yml has no deb.depends");
    target.options.depends = [...target.options.depends.filter((item) => !item.startsWith("libc6 ")), `libc6 (>= ${newest})`];
  }
}
