import { execFile } from "node:child_process";
import { refuseOlder } from "./update-signature";

const TIMEOUT_MS = 30_000;
const LIST_LIMIT = 64 * 1024 * 1024;
const PLIST_LIMIT = 1024 * 1024;

/** Run a program and return its output. Fails after the time or size limit. */
function output(file: string, args: string[], maxBuffer: number, input?: Buffer): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const child = execFile(file, args, { encoding: "buffer", timeout: TIMEOUT_MS, maxBuffer }, (err, stdout) => (err ? reject(err) : resolve(stdout)));
    // The exit code tells what went wrong, and a closed pipe must not stop the app.
    child.stdin?.on("error", () => {});
    child.stdin?.end(input);
  });
}

/** The version that the one app in the zip has. Squirrel looks for the app in all folders, so nothing may be beside it. */
async function bundledVersion(zip: string): Promise<string> {
  const names = (await output("/usr/bin/unzip", ["-Z1", zip], LIST_LIMIT)).toString().split("\n").filter(Boolean);
  const app = /^[A-Za-z0-9][\w .-]*\.app(?=\/)/.exec(names[0] ?? "")?.[0];
  const plist = `${app}/Contents/Info.plist`;
  // macOS does not tell upper and lower case apart in a file name.
  const same = names.filter((name) => name.toLowerCase() === plist.toLowerCase());
  const strange = names.some((name) => !name.startsWith(`${app}/`) || /(^|\/)(\.{0,2})\//.test(name) || name.toLowerCase() === `${app}/contents`.toLowerCase());
  if (!app || strange || same.length !== 1 || same[0] !== plist) throw new Error("the download has not exactly one app");
  const text = await output("/usr/bin/unzip", ["-p", zip, plist], PLIST_LIMIT);
  return (await output("/usr/bin/plutil", ["-extract", "CFBundleShortVersionString", "raw", "-expect", "string", "-o", "-", "-"], PLIST_LIMIT, text)).toString().trim();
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
