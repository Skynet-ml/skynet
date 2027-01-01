import { execFile, spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { installedProgram } from "./platform/linux";

/** How this copy of the app was installed. It is also the name of its feed (backend/core/api/routers/desktop_updates.py). */
export type InstallerPackage = "win32" | "linux-appimage" | "linux-deb";

export const INSTALLER_FILES: Record<InstallerPackage, string> = {
  win32: "update.exe",
  "linux-appimage": "update.AppImage",
  "linux-deb": "update.deb",
};

/** Run a program to its end. Rejects when it fails or does not exist. */
export type Run = (file: string, args: string[], timeoutMs?: number) => Promise<void>;
/** Start a program that lives longer than this app. Rejects when it does not start. */
export type Start = (file: string, args: string[]) => Promise<void>;

const DPKG_LIMIT_MS = 2000;

const run: Run = (file, args, timeoutMs = 0) =>
  new Promise((resolve, reject) => {
    execFile(file, args, { timeout: timeoutMs }, (err) => (err ? reject(err) : resolve()));
  });

const start: Start = (file, args) =>
  new Promise((resolve, reject) => {
    const child = spawn(file, args, { detached: true, stdio: "ignore" });
    child.once("error", reject);
    child.once("spawn", () => {
      child.unref();
      resolve();
    });
  });

/**
 * How this copy was installed, by T3's rules, or null when it cannot update
 * itself: an unpacked AppImage, or a copy from another package manager.
 */
export async function installerPackage(
  platform: NodeJS.Platform,
  env: NodeJS.ProcessEnv = process.env,
  execPath: string = process.execPath,
  runCommand: Run = run,
): Promise<InstallerPackage | null> {
  if (platform === "win32") return "win32";
  if (env.APPIMAGE && path.posix.isAbsolute(env.APPIMAGE)) return "linux-appimage";
  // dpkg reads the name as a pattern.
  const owned = await runCommand("dpkg", ["--search", execPath.replace(/[\\*?[]/g, "\\$&")], DPKG_LIMIT_MS).then(
    () => true,
    () => false,
  );
  return owned ? "linux-deb" : null;
}

/** Fail unless the file is the one that the feed describes. Only the feed vouches for it: the installers are not signed. */
export async function checkDigest(file: string, sha512: string): Promise<void> {
  const hash = crypto.createHash("sha512");
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk as Buffer);
  if (hash.digest("base64") !== sha512) throw new Error("the downloaded file is not the file of the release");
}

/**
 * Put the new AppImage in the place of the old one, and return its path. As in
 * T3, a file name with a version gets the new name, and another name stays.
 */
export function replaceAppImage(file: string, current: string, name: string): string {
  const target = /\d+\.\d+\.\d+/.test(path.posix.basename(current)) ? path.posix.join(path.posix.dirname(current), name) : current;
  // The copy comes first, so that a full disk leaves the old app in place. The rename also works while the old one runs.
  const fresh = `${target}.update`;
  try {
    fs.copyFileSync(file, fresh);
    fs.chmodSync(fresh, 0o755);
    fs.renameSync(fresh, target);
  } catch (err) {
    fs.rmSync(fresh, { force: true });
    throw err;
  }
  if (target !== current) fs.rmSync(current, { force: true });
  return target;
}

/** Install the .deb. The system asks for the password, and apt then adds packages that are missing. */
async function installDeb(file: string, runCommand: Run): Promise<void> {
  const asRoot = (args: string[]): Promise<void> => runCommand("pkexec", ["--disable-internal-agent", ...args]);
  try {
    await asRoot(["dpkg", "-i", file]);
  } catch (err) {
    // pkexec: 126 is a refused password and 127 is no permission. A second question would not help.
    const code = (err as { code?: unknown }).code;
    if (code === 126 || code === 127 || code === "ENOENT") throw err;
    await asRoot(["apt-get", "install", "-f", "-y"]);
  }
}

/** Start the NSIS installer. It waits for this app to end, and then opens the new one. */
async function startNsis(file: string, resourcesDir: string, startProgram: Start): Promise<void> {
  const args = ["--updated", "/S", "--force-run"];
  try {
    await startProgram(file, args);
  } catch (err) {
    const code = (err as NodeJS.ErrnoException).code;
    const elevate = path.join(resourcesDir, "elevate.exe");
    if ((code !== "EACCES" && code !== "UNKNOWN") || !fs.existsSync(elevate)) throw err;
    await startProgram(elevate, [file, ...args]);
  }
}

/**
 * Install the downloaded file while the app quits, after its services stop.
 *
 * Returns:
 *   The program that this app must start again, or null when the installer starts the new app itself.
 */
export async function installFile(
  kind: InstallerPackage,
  file: string,
  version: string,
  opts: { resourcesDir: string; env?: NodeJS.ProcessEnv; execPath?: string; run?: Run; start?: Start },
): Promise<string | null> {
  const current = installedProgram(opts.env, opts.execPath);
  if (kind === "win32") {
    await startNsis(file, opts.resourcesDir, opts.start ?? start);
    return null;
  }
  if (kind === "linux-appimage") return replaceAppImage(file, current, `Skynet-${version}-linux-x86_64.AppImage`);
  await installDeb(file, opts.run ?? run);
  return current;
}
