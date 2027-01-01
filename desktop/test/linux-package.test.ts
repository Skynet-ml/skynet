import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import afterPack, { closeToOthers, glibcNeed } from "../scripts/linux-after-pack.mjs";
import { linuxDesktopName } from "../src/main/platform/linux";

const desktop = path.join(__dirname, "..");
let root: string;
beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-linux-"));
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

const needs = (...lines: string[]) => ["Version definition section '.gnu.version_d' contains 1 entry:", "  Name: GLIBC_9.9  Flags: BASE", "Version needs section '.gnu.version_r' contains 1 entry:", ...lines].join("\n");

describe("glibcNeed", () => {
  it("gives the newest version by number, and ignores definitions and weak needs", () => {
    const text = needs("  0x0010:   Name: GLIBC_2.9  Flags: none  Version: 4", "  0x0020:   Name: GLIBC_2.17  Flags: none  Version: 3", "  0x0030:   Name: GLIBC_2.38  Flags: WEAK  Version: 2");
    expect(glibcNeed(text)).toBe("2.17");
    expect(glibcNeed(needs("  0x0010:   Name: GLIBC_ABI_DT_RELR  Flags: none"))).toBe("2.36");
    expect(glibcNeed("")).toBeUndefined();
  });

  it("stops at a name that it does not know", () => {
    expect(() => glibcNeed(needs("  Name: GLIBC_PRIVATE  Flags: none"))).toThrow(/GLIBC_PRIVATE/);
  });
});

describe("afterPack", () => {
  const context = (platform: string, depends = ["git", "libc6 (>= 2.1)"]) => ({
    appOutDir: root,
    electronPlatformName: platform,
    targets: [{ name: "AppImage" }, { name: "deb", options: { depends } }],
  });
  const read = (version: string) => () => needs(`  Name: GLIBC_${version}  Flags: none`);

  it("does nothing for the Mac and Windows apps", async () => {
    fs.writeFileSync(path.join(root, "file"), "");
    fs.chmodSync(path.join(root, "file"), 0o666);
    for (const platform of ["darwin", "win32"]) {
      const ctx = context(platform);
      await afterPack(ctx, () => expect.fail("read a file"));
      expect(ctx.targets[1].options?.depends).toEqual(["git", "libc6 (>= 2.1)"]);
    }
    expect(fs.statSync(path.join(root, "file")).mode & 0o777).toBe(0o666);
  });

  it("puts the glibc of the programs in the .deb, one time", async () => {
    fs.writeFileSync(path.join(root, "program"), Buffer.from([0x7f, 0x45, 0x4c, 0x46]));
    fs.writeFileSync(path.join(root, "text"), "x");
    const ctx = context("linux");
    await afterPack(ctx, read("2.34"));
    expect(ctx.targets[1].options?.depends).toEqual(["git", "libc6 (>= 2.34)"]);
    await expect(afterPack(ctx, read("2.40"))).rejects.toThrow(/2\.40/);
  });

  it("stops when the folder has no Linux program", async () => {
    await expect(afterPack(context("linux"), read("2.34"))).rejects.toThrow(/no Linux program/);
  });
});

it.runIf(process.platform !== "win32")("takes the write permission of other users away, and does not follow links", () => {
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-outside-"));
  fs.writeFileSync(path.join(outside, "kept"), "");
  fs.chmodSync(path.join(outside, "kept"), 0o666);
  fs.symlinkSync(outside, path.join(root, "link"));
  fs.mkdirSync(path.join(root, "bin"));
  fs.writeFileSync(path.join(root, "bin", "skynet"), "");
  fs.chmodSync(path.join(root, "bin", "skynet"), 0o777);
  expect(closeToOthers(root)).toEqual([path.join(root, "bin", "skynet")]);
  expect(fs.statSync(path.join(root, "bin", "skynet")).mode & 0o777).toBe(0o755);
  expect(fs.statSync(path.join(outside, "kept")).mode & 0o777).toBe(0o666);
  fs.rmSync(outside, { recursive: true, force: true });
});

it("gives the program the name that the app tells the desktop", () => {
  const config = fs.readFileSync(path.join(desktop, "electron-builder.yml"), "utf8");
  const name = linuxDesktopName("production").replace(/\.desktop$/, "");
  expect(config).toMatch(new RegExp(`^  executableName: ${name}$`, "m"));
  expect(config).toMatch(new RegExp(`^      StartupWMClass: ${name}$`, "m"));
});
