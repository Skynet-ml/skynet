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

/** Fail unless the file is the one of the signed digest (update-signature.ts). */
export async function checkDigest(file: string, sha512: string): Promise<void> {
  const hash = crypto.createHash("sha512");
  for await (const chunk of fs.createReadStream(file)) hash.update(chunk as Buffer);
  if (hash.digest("base64") !== sha512) throw new Error("the downloaded file is not the file of the release");
}

/**
 * Put the new AppImage in the place of the old one, and return its path. As in
 * T3, a file name with a version gets the new name, and another name stays.
 */
async function replaceAppImage(file: string, sha512: string, current: string, name: string): Promise<string> {
  const target = /\d+\.\d+\.\d+/.test(path.posix.basename(current)) ? path.posix.join(path.posix.dirname(current), name) : current;
  // The copy comes first, so that a full disk leaves the old app in place. The rename also works while the old one runs.
  const fresh = `${target}.update`;
  try {
    fs.copyFileSync(file, fresh);
    await checkDigest(fresh, sha512);
    fs.chmodSync(fresh, 0o755);
    fs.renameSync(fresh, target);
  } catch (err) {
    fs.rmSync(fresh, { force: true });
    throw err;
  }
  if (target !== current) fs.rmSync(current, { force: true });
  return target;
}

const NOT_THE_RELEASE = 65;

// Runs as root with the file in $1 and its digest in $2. Programs of the user can
// change the file until now, so root checks and installs a copy that only root can change.
const INSTALL_CHECKED_COPY = `umask 077
dir=$(mktemp -d /var/tmp/skynet-update.XXXXXX) || exit ${NOT_THE_RELEASE}
trap 'rm -rf -- "$dir"' EXIT
cp -- "$1" "$dir/update.deb" || exit ${NOT_THE_RELEASE}
sum=$(sha512sum < "$dir/update.deb")
[ "\${sum%% *}" = "$2" ] || exit ${NOT_THE_RELEASE}
dpkg -i "$dir/update.deb"`;

// apt also ends well when it keeps the old version or removes the package. The name and the version come from the file itself.
const IS_INSTALLED = `package=$(dpkg-deb -f "$1" Package) && version=$(dpkg-deb -f "$1" Version) || exit 1
[ "$(dpkg-query -W '-f=\${db:Status-Status} \${Version}' "$package")" = "installed $version" ]`;

/** Install the .deb. The system asks for the password, and apt then adds packages that are missing. */
async function installDeb(file: string, sha512: string, runCommand: Run): Promise<void> {
  const asRoot = (args: string[]): Promise<void> => runCommand("pkexec", ["--disable-internal-agent", ...args]);
  try {
    await asRoot(["/bin/sh", "-c", INSTALL_CHECKED_COPY, "sh", file, Buffer.from(sha512, "base64").toString("hex")]);
  } catch (err) {
    // pkexec: 126 is a refused password and 127 is no permission. A second question would not help.
    const code = (err as { code?: unknown }).code;
    if (code === NOT_THE_RELEASE) throw new Error("the downloaded file changed, or the system could not copy it");
    if (code === 126 || code === 127 || code === "ENOENT") throw err;
    await asRoot(["apt-get", "install", "-f", "-y"]);
    await runCommand("/bin/sh", ["-c", IS_INSTALLED, "sh", file]).catch(() => {
      throw new Error("the system did not install the new version");
    });
  }
}

/** Start the NSIS installer. It waits for this app to end, and then opens the new one. */
async function startNsis(file: string, sha512: string, resourcesDir: string, startProgram: Start): Promise<void> {
  const args = ["--updated", "/S", "--force-run"];
  await checkDigest(file, sha512);
  try {
    await startProgram(file, args);
  } catch (err) {
    const code = (err as NodeJS.ErrnoException).code;
    const elevate = path.join(resourcesDir, "elevate.exe");
    if ((code !== "EACCES" && code !== "UNKNOWN") || !fs.existsSync(elevate)) throw err;
    await checkDigest(file, sha512);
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
  sha512: string,
  opts: { resourcesDir: string; env?: NodeJS.ProcessEnv; execPath?: string; run?: Run; start?: Start },
): Promise<string | null> {
  const current = installedProgram(opts.env, opts.execPath);
  if (kind === "win32") {
    await startNsis(file, sha512, opts.resourcesDir, opts.start ?? start);
    return null;
  }
  if (kind === "linux-appimage") return replaceAppImage(file, sha512, current, `Skynet-${version}-linux-x86_64.AppImage`);
  await installDeb(file, sha512, opts.run ?? run);
  return current;
}
