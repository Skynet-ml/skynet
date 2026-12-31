import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { checkCheckout, commitDate, cratesOf, isOpenLicence, machOFiles, readPin } from "../scripts/engine-bundle.mjs";

let root: string;
beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-bundle-"));
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

const git = (...args: string[]) =>
  execFileSync("git", ["-C", root, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", ...args], { encoding: "utf8" }).trim();

describe("checkCheckout", () => {
  it("accepts only an unchanged checkout at the pinned commit", () => {
    git("init", "-q");
    fs.writeFileSync(path.join(root, "file"), "one");
    git("add", ".");
    git("commit", "-qm", "one");
    const head = git("rev-parse", "HEAD");
    expect(() => checkCheckout(root, head)).not.toThrow();
    expect(() => checkCheckout(root, readPin().t3Commit)).toThrow(/checkout is at/);
    fs.writeFileSync(path.join(root, "file"), "two");
    expect(() => checkCheckout(root, head)).toThrow(/local changes/);
  });

  it("refuses a folder that is not the top of a checkout", () => {
    expect(() => checkCheckout(root, readPin().t3Commit)).toThrow(/not the top folder/);
  });
});

it("gives the commit's time in UTC, so that texts sort by time", () => {
  git("init", "-q");
  execFileSync("git", ["-C", root, "-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "commit", "-qm", "one", "--allow-empty"], {
    env: { ...process.env, GIT_COMMITTER_DATE: "2026-01-01T23:30:00-08:00" },
  });
  expect(commitDate(root)).toBe("2026-01-02T07:30:00.000Z");
});

describe("machOFiles", () => {
  it("finds native Mac files by their content", () => {
    fs.mkdirSync(path.join(root, "a"));
    fs.writeFileSync(path.join(root, "a/lib.node"), Buffer.from([0xcf, 0xfa, 0xed, 0xfe, 0]));
    fs.writeFileSync(path.join(root, "a/lib.js"), "text");
    fs.writeFileSync(path.join(root, "empty"), "");
    expect(machOFiles(root)).toEqual(["a/lib.node"]);
  });
});

it("lists the crates of the resource monitor, without T3's own", () => {
  const source = "registry+https://example.com/index";
  expect(
    cratesOf({
      packages: [
        { name: "t3-resource-monitor", version: "0.1.0", license: "MIT", manifest_path: "/t3/Cargo.toml", source: null },
        { name: "serde", version: "1.0.228", license: "MIT OR Apache-2.0", manifest_path: "/crates/serde/Cargo.toml", source },
      ],
    }),
  ).toEqual([{ name: "serde", version: "1.0.228", license: "MIT OR Apache-2.0", dir: "/crates/serde" }]);
});

it("knows an open licence also when a crate gives a choice", () => {
  for (const open of ["MIT", "MIT OR Apache-2.0", "MIT/Apache-2.0", "Unlicense OR MIT"]) expect(isOpenLicence(open), open).toBe(true);
  for (const closed of [null, undefined, "GPL-3.0", "SEE LICENSE IN README.md", "MIT AND GPL-3.0"]) expect(isOpenLicence(closed), String(closed)).toBe(false);
});

it("pins six Mac files and a full commit", () => {
  expect(readPin().machO).toHaveLength(6);
  expect(readPin().t3Commit).toMatch(/^[0-9a-f]{40}$/);
});
