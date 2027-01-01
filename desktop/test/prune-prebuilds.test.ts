import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { foreignBinaries, pruneForeignPrebuilds } from "../scripts/prune-prebuilds.mjs";

// The Windows and Linux rules. test/pi.test.ts has the tests for the Mac rules.
let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-prune-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

function write(name: string, bytes: Buffer | string): void {
  fs.mkdirSync(path.dirname(path.join(dir, name)), { recursive: true });
  fs.writeFileSync(path.join(dir, name), bytes);
}

/** Make the start of a Windows program for one CPU, with its PE header at `offset`. */
function pe(machine: number, offset = 128): Buffer {
  const bytes = Buffer.alloc(offset + 64);
  bytes.write("MZ", 0, "latin1");
  bytes.writeUInt32LE(offset, 60);
  bytes.write("PE\0\0", offset, "latin1");
  bytes.writeUInt16LE(machine, offset + 4);
  return bytes;
}

/** Make the start of a file from its first 32-bit words, in big-endian order. */
function words(...values: number[]): Buffer {
  const bytes = Buffer.alloc(64);
  values.forEach((value, i) => bytes.writeUInt32BE(value, i * 4));
  return bytes;
}

/** Make the start of a Linux program for one CPU. */
function elf(machine: number): Buffer {
  const bytes = words(0x7f454c46, 0x02010100);
  bytes.writeUInt16LE(machine, 18);
  return bytes;
}

describe("pruneForeignPrebuilds for Windows", () => {
  it("keeps only the win32-x64 build", () => {
    write("tui/package.json", "{}");
    const builds = ["darwin-arm64", "darwin-x64+arm64", "linux-x64", "win32-arm64", "win32-ia32", "win32-x64"];
    for (const build of builds) write(`tui/prebuilds/${build}/native.node`, "");
    pruneForeignPrebuilds(dir, "win32");
    expect(fs.readdirSync(path.join(dir, "tui", "prebuilds"))).toEqual(["win32-x64"]);
  });

  it("fails when a package has no x64 Windows build", () => {
    write("mac-only/package.json", "{}");
    write("mac-only/prebuilds/darwin-arm64/native.node", "");
    write("mac-only/prebuilds/win32-arm64/native.node", "");
    expect(() => pruneForeignPrebuilds(dir, "win32")).toThrow(/mac-only has no x64 Windows build/);
  });
});

describe("pruneForeignPrebuilds for Linux", () => {
  it("keeps only the linux-x64 build", () => {
    write("tui/package.json", "{}");
    for (const build of ["darwin-arm64", "linux-arm64", "linux-x64", "win32-x64"]) write(`tui/prebuilds/${build}/native.node`, "");
    pruneForeignPrebuilds(dir, "linux");
    expect(fs.readdirSync(path.join(dir, "tui", "prebuilds"))).toEqual(["linux-x64"]);
  });

  it("fails when a package has no x64 Linux build", () => {
    write("mac-only/package.json", "{}");
    write("mac-only/prebuilds/darwin-arm64/native.node", "");
    expect(() => pruneForeignPrebuilds(dir, "linux")).toThrow(/mac-only has no x64 Linux build/);
  });
});

describe("foreignBinaries for Linux", () => {
  it("passes x64 Linux programs, and files that are not programs", () => {
    write("x64.so", elf(0x3e));
    write("java.class", words(0xcafebabe, 0x00000041));
    write("notes.txt", "MZ is also how this text starts, and it is long enough to have a word at byte 60.");
    write("empty", "");
    expect(foreignBinaries(dir, "linux")).toEqual([]);
  });

  it("flags Linux files of another CPU, and every Mac and Windows file", () => {
    write("arm64.so", elf(0xb7));
    write("mac.node", words(0xcffaedfe, 0x07000001));
    write("mac-universal.node", words(0xcafebabe, 2, 0x0100000c));
    write("win-x64.exe", pe(0x8664));
    write("late-header.exe", pe(0x8664, 1024));
    expect(foreignBinaries(dir, "linux").sort()).toEqual(["arm64.so", "late-header.exe", "mac-universal.node", "mac.node", "win-x64.exe"]);
  });
});

describe("foreignBinaries for Windows", () => {
  it("passes the programs that x64 Windows runs, and files that are not programs", () => {
    write("x64.exe", pe(0x8664));
    write("x86.exe", pe(0x014c));
    write("java.class", words(0xcafebabe, 0x00000041));
    write("module.so", words(0x0061736d, 0x01000000));
    write("notes.txt", "MZ is also how this text starts, and it is long enough to have a word at byte 60.");
    write("empty", "");
    expect(foreignBinaries(dir, "win32")).toEqual([]);
  });

  it("flags Linux files, every Mac file and Windows files of another CPU", () => {
    write("linux.node", words(0x7f454c46, 0x02010100));
    write("mac-arm64.node", words(0xcffaedfe, 0x0c000001));
    write("mac-universal.node", words(0xcafebabe, 2, 0x0100000c));
    write("win-arm64.exe", pe(0xaa64));
    write("late-header.exe", pe(0xaa64, 1024));
    expect(foreignBinaries(dir, "win32").sort()).toEqual([
      "late-header.exe",
      "linux.node",
      "mac-arm64.node",
      "mac-universal.node",
      "win-arm64.exe",
    ]);
  });
});
