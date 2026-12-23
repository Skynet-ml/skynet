import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  clearCopiedFiles,
  COPY_FILE_MAX_BYTES,
  copyPickedFile,
  copyReceivedFile,
  fileClipboardData,
  safeCopyName,
} from "../src/main/copy-file";
import { PICKED_FOLDERS_FILE } from "../src/main/folders";

let tmp: string;
let state: string;
let folder: string;
let dir: string;
// A fake clipboard: these tests never touch the real one.
let copy: ReturnType<typeof vi.fn<(file: string) => Promise<void>>>;

beforeEach(() => {
  tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "skynet-copy-")));
  state = path.join(tmp, "state");
  folder = path.join(tmp, "repo");
  dir = path.join(tmp, "copied-files");
  fs.mkdirSync(state);
  fs.mkdirSync(path.join(folder, "src"), { recursive: true });
  fs.writeFileSync(path.join(folder, "src", "my file.ts"), "x");
  fs.writeFileSync(path.join(state, PICKED_FOLDERS_FILE), JSON.stringify([folder]));
  copy = vi.fn(async () => {});
});

afterEach(() => {
  fs.rmSync(tmp, { recursive: true, force: true });
});

describe("fileClipboardData", () => {
  it("is one encoded file URI", () => {
    expect(fileClipboardData("/a b/ש#1.txt")).toEqual({ "text/uri-list": "file:///a%20b/%D7%A9%231.txt" });
  });
});

describe("copyPickedFile", () => {
  it("copies a file of a picked folder, by a relative or a full path", async () => {
    const file = path.join(folder, "src", "my file.ts");
    expect(await copyPickedFile(state, folder, "src/my file.ts", copy)).toBe(true);
    expect(await copyPickedFile(state, folder, file, copy)).toBe(true);
    expect(copy.mock.calls).toEqual([[file], [file]]);
  });

  it("refuses files outside the folder, links out, folders, missing files and private files", async () => {
    const outside = path.join(tmp, "outside.txt");
    fs.writeFileSync(outside, "secret");
    fs.symlinkSync(outside, path.join(folder, "link.txt"));
    fs.writeFileSync(path.join(folder, ".env.local"), "KEY=1");
    fs.symlinkSync(path.join(folder, ".env.local"), path.join(folder, "plain.txt"));
    fs.mkdirSync(path.join(folder, ".git"));
    fs.writeFileSync(path.join(folder, ".git", "config"), "x");
    for (const file of ["../outside.txt", outside, "link.txt", "src", "gone.ts", ".env.local", "plain.txt", ".git/config", "a\0b", "", null, 1]) {
      expect(await copyPickedFile(state, folder, file, copy)).toBe(false);
    }
    expect(await copyPickedFile(state, tmp, "outside.txt", copy)).toBe(false);
    expect(copy).not.toHaveBeenCalled();
  });

  it("reports a clipboard failure", async () => {
    copy.mockRejectedValue(new Error("busy"));
    expect(await copyPickedFile(state, folder, "src/my file.ts", copy)).toBe(false);
  });
});

describe("safeCopyName", () => {
  it("keeps a plain name and drops folders, controls and direction marks", () => {
    expect(safeCopyName("report v2.pdf")).toBe("report v2.pdf");
    expect(safeCopyName("דוח.md")).toBe("דוח.md");
    expect(safeCopyName("../../etc/passwd")).toBe("passwd");
    expect(safeCopyName("C:\\x\\a.txt")).toBe("a.txt");
    expect(safeCopyName("a\u202egnp.exe\n")).toBe("agnp.exe");
    expect(safeCopyName(".env")).toBe("env");
    for (const bad of ["", "..", "a/", " . ", null, 4]) expect(safeCopyName(bad)).toBeNull();
  });

  it("shortens a long name and keeps its ending", () => {
    const name = safeCopyName(`${"ש".repeat(300)}.txt`)!;
    expect(name.endsWith(".txt")).toBe(true);
    expect(Buffer.byteLength(name)).toBeLessThanOrEqual(200);
  });
});

describe("copyReceivedFile", () => {
  it("writes the bytes to the app's own private folder and copies that file", async () => {
    expect(await copyReceivedFile(dir, "../logo.png", new Uint8Array([1, 2]), copy)).toBe(true);
    const target = copy.mock.calls[0]![0];
    expect(path.basename(target)).toBe("logo.png");
    expect(path.dirname(path.dirname(target))).toBe(dir);
    expect([...fs.readFileSync(target)]).toEqual([1, 2]);
    expect(fs.statSync(target).mode & 0o777).toBe(0o600);
    expect(fs.statSync(dir).mode & 0o777).toBe(0o700);
  });

  it("keeps only the newest file, and clears all of them", async () => {
    await copyReceivedFile(dir, "a.txt", new Uint8Array([1]), copy);
    await copyReceivedFile(dir, "a.txt", new Uint8Array([2]), copy);
    expect(fs.existsSync(copy.mock.calls[0]![0])).toBe(false);
    expect([...fs.readFileSync(copy.mock.calls[1]![0])]).toEqual([2]);
    clearCopiedFiles(dir);
    expect(fs.existsSync(dir)).toBe(false);
    clearCopiedFiles(dir);
  });

  it("refuses a file over the limit, other data and a bad name", async () => {
    expect(await copyReceivedFile(dir, "a", new Uint8Array(COPY_FILE_MAX_BYTES + 1), copy)).toBe(false);
    expect(await copyReceivedFile(dir, "a", "file:///etc/passwd", copy)).toBe(false);
    expect(await copyReceivedFile(dir, "..", new Uint8Array(1), copy)).toBe(false);
    expect(copy).not.toHaveBeenCalled();
    expect(fs.existsSync(dir)).toBe(false);
  });

  it("leaves no file behind when the clipboard fails", async () => {
    copy.mockRejectedValue(new Error("busy"));
    expect(await copyReceivedFile(dir, "a.txt", new Uint8Array(1), copy)).toBe(false);
    expect(fs.readdirSync(dir)).toEqual([]);
  });
});
