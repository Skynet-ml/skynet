import { execFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { refuseOlder } from "./update-signature";

const EXTRACT_TIMEOUT_MS = 5 * 60_000;
const READ_TIMEOUT_MS = 30_000;
const PLIST_LIMIT = 1024 * 1024;

/** Run a program and return its output. Fails after the time limit. */
function output(file: string, args: string[], timeout: number, env = process.env): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(file, args, { timeout, env }, (err, stdout) => (err ? reject(err) : resolve(stdout)));
  });
}

/**
 * The version that the one app in the zip has. Squirrel looks for the app in all folders, so nothing may be beside it.
 *
 * Squirrel extracts with this same command and variable (SQRLZipArchiver.m).
 * Another zip reader can see other files in a zip that is made for that.
 */
async function bundledVersion(zip: string): Promise<string> {
  const dir = fs.mkdtempSync(path.join(path.dirname(zip), "check-"));
  try {
    await output("/usr/bin/ditto", ["-xk", zip, dir], EXTRACT_TIMEOUT_MS, { ...process.env, DITTOABORT: "1" });
    const [app, ...others] = fs.readdirSync(dir, { withFileTypes: true });
    const contents = path.join(dir, app?.name ?? "", "Contents");
    const plist = path.join(contents, "Info.plist");
    const info = fs.lstatSync(plist, { throwIfNoEntry: false });
    // A link could lead to the version of another app.
    if (others.length || !app?.isDirectory() || !app.name.endsWith(".app") || !fs.lstatSync(contents).isDirectory() || !info?.isFile()) {
      throw new Error("the download has not exactly one app");
    }
    if (info.size > PLIST_LIMIT) throw new Error("the Info.plist of the download is too large");
    return (await output("/usr/bin/plutil", ["-extract", "CFBundleShortVersionString", "raw", "-expect", "string", "-o", "-", plist], READ_TIMEOUT_MS)).trim();
  } finally {
    await fs.promises.rm(dir, { recursive: true, force: true });
  }
}

/**
 * Fail unless the app in the downloaded zip has the version that the feed names.
 *
 * Squirrel checks only the signature, and an old release also has a good one.
 * electron-builder writes the version of a release, also of a preview, to the
 * Info.plist without a change. Electron's ElectronSquirrelPreventDowngrades is
 * no answer: it also stops the change from a preview to an older stable build.
 */
export async function checkMacBundle(zip: string, version: string, running: string): Promise<void> {
  const bundled = await bundledVersion(zip);
  if (bundled !== version) throw new Error(`the download has version ${bundled} and not ${version}`);
  refuseOlder(running, bundled);
}
