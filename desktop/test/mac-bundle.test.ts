import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { checkMacBundle } from "../src/main/mac-bundle";

let dir = "";
beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-bundle-"));
});
afterEach(() => {
  const left = fs.readdirSync(dir).filter((name) => name.startsWith("check-"));
  fs.rmSync(dir, { recursive: true, force: true });
  expect(left).toEqual([]);
});

const plist = (version: string | null) =>
  `<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>CFBundleName</key><string>x</string>${version === null ? "" : `<key>CFBundleShortVersionString</key><string>${version}</string>`}</dict></plist>\n`;

/** A zip of these files, made as electron-builder makes the one of a release. */
function zip(files: Record<string, string>): string {
  const root = path.join(dir, "root");
  for (const [name, text] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
    fs.writeFileSync(path.join(root, name), text);
  }
  const file = path.join(dir, "update.zip");
  execFileSync("/usr/bin/zip", ["-q", "-r", "-y", file, "."], { cwd: root });
  return file;
}
const MAIN = "Skynet Staging.app/Contents/Info.plist";
const HELPER = "Skynet Staging.app/Contents/Frameworks/Helper.app/Contents/Info.plist";

// ditto and plutil are programs of macOS only.
describe.runIf(process.platform === "darwin")("checkMacBundle", () => {
  it.each([
    ["1.2.4", "1.2.3"],
    ["1.3.0-preview.20270102.1", "1.3.0-preview.20270101.2"],
    ["1.3.0-preview.20270102.1", "1.2.3"],
    // A user who leaves the preview channel can get an older stable build.
    ["1.2.3", "1.3.0-preview.20270101.1"],
  ])("accepts version %s over %s, and does not read a helper", async (version, running) => {
    await expect(checkMacBundle(zip({ [MAIN]: plist(version), [HELPER]: plist("0.0.1") }), version, running)).resolves.toBeUndefined();
  });

  it("refuses an older app under a new name", async () => {
    await expect(checkMacBundle(zip({ [MAIN]: plist("1.2.2") }), "1.2.4", "1.2.3")).rejects.toThrow("the download has version 1.2.2 and not 1.2.4");
    await expect(checkMacBundle(path.join(dir, "update.zip"), "1.2.2", "1.2.3")).rejects.toThrow("not newer");
  });

  it.each<[string, Record<string, string>, string?]>([
    ["no Info.plist of the app", { [HELPER]: plist("1.2.4"), "Skynet Staging.app/Contents/MacOS/x": "" }, "not exactly one app"],
    ["no version", { [MAIN]: plist(null) }],
    ["a plist that is not one", { [MAIN]: "no plist" }],
    ["a plist that is too large", { [MAIN]: plist("1.2.4") + " ".repeat(2 * 1024 * 1024) }, "too large"],
    ["two apps", { [MAIN]: plist("1.2.4"), "Old.app/Contents/Info.plist": plist("1.2.2") }, "not exactly one app"],
    ["an app in a folder beside it", { [MAIN]: plist("1.2.4"), "sub/Old.app/Contents/Info.plist": plist("1.2.2") }, "not exactly one app"],
  ])("refuses a download with %s", async (_name, files, reason) => {
    await expect(checkMacBundle(zip(files), "1.2.4", "1.2.3")).rejects.toThrow(reason);
  });

  it("reads what ditto extracts when the local header and the central list name different apps", async () => {
    const file = zip({ "New.app/Contents/Info.plist": plist("1.2.4") });
    const bytes = fs.readFileSync(file);
    const central = bytes.indexOf("PK\x01\x02", 0, "latin1");
    for (let at = bytes.indexOf("New.app"); at < central; at = bytes.indexOf("New.app", at + 1)) bytes.write("Old.txt", at);
    fs.writeFileSync(file, bytes);
    expect(execFileSync("/usr/bin/unzip", ["-Z1", file]).toString()).toContain("New.app/Contents/Info.plist");
    await expect(checkMacBundle(file, "1.2.4", "1.2.3")).rejects.toThrow("not exactly one app");
  });

  it("refuses an app whose Contents is a link, and a file that is no zip", async () => {
    fs.mkdirSync(path.join(dir, "root", "A.app"), { recursive: true });
    fs.symlinkSync("Other", path.join(dir, "root", "A.app", "Contents"));
    await expect(checkMacBundle(zip({ "A.app/Other/Info.plist": plist("1.2.4") }), "1.2.4", "1.2.3")).rejects.toThrow("not exactly one app");
    fs.writeFileSync(path.join(dir, "bad.zip"), "bad");
    await expect(checkMacBundle(path.join(dir, "bad.zip"), "1.2.4", "1.2.3")).rejects.toThrow();
  });
});
