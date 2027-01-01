import { execFileSync, execSync } from "node:child_process";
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
  handleCopyIpc,
  quarantineFile,
  safeCopyName,
} from "../src/main/copy-file";
import { PICKED_FOLDERS_FILE } from "../src/main/folders";

let tmp: string;
let state: string;
let folder: string;
let dir: string;
// A fake clipboard: these tests never touch the real one.
const attributes = (file: string) => execFileSync("/usr/bin/xattr", ["-l", file], { encoding: "utf8" });
// Stands in for the macOS mark, so the other rules also run on Linux.
const marked = async () => {};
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
  it.runIf(process.platform === "win32")("[Windows] is one encoded file URI with the drive", () => {
    expect(fileClipboardData("C:\\a b\\ש#1.txt")).toEqual({ "text/uri-list": "file:///C:/a%20b/%D7%A9%231.txt" });
  });

  it.skipIf(process.platform === "win32")("is one encoded file URI", () => {
    expect(fileClipboardData("/a b/ש#1.txt", "darwin")).toEqual({ "text/uri-list": "file:///a%20b/%D7%A9%231.txt" });
  });

  it.skipIf(process.platform === "win32")("adds the type that Thunar reads on Linux", () => {
    expect(Object.values(fileClipboardData("/a/1.txt", "linux"))).toEqual(["file:///a/1.txt", "copy\nfile:///a/1.txt"]);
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
    // Windows lets only some users create a file link. Without them the checks below read missing files.
    const links = process.platform !== "win32";
    if (links) fs.symlinkSync(outside, path.join(folder, "link.txt"));
    fs.writeFileSync(path.join(folder, ".env.local"), "KEY=1");
    if (links) fs.symlinkSync(path.join(folder, ".env.local"), path.join(folder, "plain.txt"));
    fs.mkdirSync(path.join(folder, ".git"));
    fs.writeFileSync(path.join(folder, ".git", "config"), "x");
    for (const file of ["../outside.txt", outside, "link.txt", "src", "gone.ts", ".env.local", "plain.txt", ".git/config", "a\0b", "", null, 1]) {
      expect(await copyPickedFile(state, folder, file, copy)).toBe(false);
    }
    expect(await copyPickedFile(state, tmp, "outside.txt", copy)).toBe(false);
    expect(copy).not.toHaveBeenCalled();
  });

  it("checks the private parts from the picked folder, not from the folder the page names", async () => {
    const put = (...parts: string[]) => {
      const file = path.join(folder, ...parts);
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(file, "secret");
    };
    put(".git", "config");
    put(".git", "hooks", "run");
    put("sub", ".env.d", "keys.txt");
    put(".Trashes", "old.txt");
    fs.symlinkSync(path.join(folder, ".git"), path.join(folder, "plain"), "junction");
    for (const [root, file] of [
      [".git", "config"],
      [".git/hooks", "run"],
      ["src/../.git", "config"],
      ["sub/.env.d", "keys.txt"],
      [".Trashes", "old.txt"],
      ["plain", "config"],
    ] as const) {
      expect(await copyPickedFile(state, `${folder}/${root}`, file, copy), root).toBe(false);
    }
    expect(copy).not.toHaveBeenCalled();
    expect(await copyPickedFile(state, path.join(folder, "src"), "my file.ts", copy)).toBe(true);
  });

  it("refuses a private file under its Windows short name", async () => {
    // Windows keeps the name that the caller gave, and only the native call returns the name on the disk.
    const long = (name: string) => name.replace(/GIT~1/i, ".git").replace(/ENV~1/i, ".env").replace(/REPO~1/i, "repository");
    const realpath = vi.spyOn(fs, "realpathSync").mockImplementation(((name: string) => name) as never);
    Object.assign(fs.realpathSync, { native: long });
    const stat = vi.spyOn(fs, "statSync").mockReturnValue({ isFile: () => true } as never);
    try {
      for (const pick of ["D:\\", "D:\\REPO~1"]) {
        fs.writeFileSync(path.join(state, PICKED_FOLDERS_FILE), JSON.stringify([pick]));
        for (const file of [".env", "ENV~1", "GIT~1\\config", ".git::$INDEX_ALLOCATION\\config", ".env::$DATA"]) {
          expect(await copyPickedFile(state, pick, file, copy, "win32"), file).toBe(false);
        }
        expect(await copyPickedFile(state, path.win32.join(pick, "GIT~1"), "config", copy, "win32")).toBe(false);
        expect(copy).not.toHaveBeenCalled();
        expect(await copyPickedFile(state, pick, "src\\a.ts", copy, "win32")).toBe(true);
        copy.mockClear();
      }
      // A disk that puts the file elsewhere is refused, not trusted.
      Object.assign(fs.realpathSync, { native: (name: string) => name.replace("D:\\REPO~1\\src", "E:\\src") });
      expect(await copyPickedFile(state, "D:\\REPO~1", "src\\a.ts", copy, "win32")).toBe(false);
    } finally {
      realpath.mockRestore();
      stat.mockRestore();
    }
  });

  it.runIf(process.platform === "win32")("[Windows] refuses a private file under its second names", async () => {
    fs.mkdirSync(path.join(folder, ".git"));
    fs.writeFileSync(path.join(folder, ".git", "config"), "secret");
    fs.writeFileSync(path.join(folder, ".env"), "secret");
    for (const file of [".git::$INDEX_ALLOCATION\\config", ".env::$DATA", ".git.\\config", ".env "]) {
      expect(await copyPickedFile(state, folder, file, copy), file).toBe(false);
    }
    expect(await copyPickedFile(state, `${folder}\\.git::$INDEX_ALLOCATION`, "config", copy)).toBe(false);
    expect(copy).not.toHaveBeenCalled();
  });

  it.runIf(process.platform === "win32")("[Windows] refuses a private file under its real short name", async (ctx) => {
    fs.mkdirSync(path.join(folder, ".git"));
    fs.writeFileSync(path.join(folder, ".git", "config"), "secret");
    fs.writeFileSync(path.join(folder, ".env"), "secret");
    const short = (name: string) =>
      path.basename(execSync(`for %I in ("${path.join(folder, name)}") do @echo %~sI`, { encoding: "utf8" }).trim());
    const [git, env] = [short(".git"), short(".env")];
    if (git === ".git" || env === ".env") ctx.skip("this drive makes no short names");
    expect(fs.readFileSync(path.join(folder, git, "config"), "utf8")).toBe("secret");
    expect(await copyPickedFile(state, folder, `${git}\\config`, copy)).toBe(false);
    expect(await copyPickedFile(state, path.join(folder, git), "config", copy)).toBe(false);
    expect(await copyPickedFile(state, folder, env, copy)).toBe(false);
    expect(copy).not.toHaveBeenCalled();
  });

  it("copies a file that only .gitignore leaves out, as a click on its link opens it today", async () => {
    fs.writeFileSync(path.join(folder, ".gitignore"), "build/\n");
    fs.mkdirSync(path.join(folder, "build"));
    fs.writeFileSync(path.join(folder, "build", "report.md"), "output");
    fs.writeFileSync(path.join(folder, "build", ".env"), "secret");
    expect(await copyPickedFile(state, folder, "build/report.md", copy)).toBe(true);
    expect(await copyPickedFile(state, path.join(folder, "build"), "report.md", copy)).toBe(true);
    expect(await copyPickedFile(state, path.join(folder, "build"), ".env", copy)).toBe(false);
    expect(copy).toHaveBeenCalledTimes(2);
  });

  it.runIf(process.platform === "darwin")("leaves the attributes of the user's own file as they are", async () => {
    const file = path.join(folder, "src", "my file.ts");
    const before = attributes(file);
    expect(await copyPickedFile(state, folder, file, copy)).toBe(true);
    expect(attributes(file)).toBe(before);
    expect(before).not.toContain("com.apple.quarantine");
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

  it("drops what Windows cannot store, and refuses its device names", () => {
    expect(safeCopyName('a<b>"c"|d?*.txt', "win32")).toBe("abcd.txt");
    expect(safeCopyName("a.txt:evil.exe", "win32")).toBe("a.txtevil.exe");
    for (const bad of ["CON", "nul.txt", "c?on", "COM1.log"]) expect(safeCopyName(bad, "win32"), bad).toBeNull();
    expect(safeCopyName("nul.txt", "darwin")).toBe("nul.txt");
  });

  it("leaves no space or dot at the end of a shortened name on Windows", () => {
    const long = `${"a".repeat(198)}. ${"b".repeat(20)}`;
    expect(safeCopyName(`${"a".repeat(199)} ${"b".repeat(20)}`, "win32")).toBe("a".repeat(199));
    expect(safeCopyName(`${"a".repeat(199)} ${"b".repeat(20)}`, "darwin")).toBe(`${"a".repeat(199)} `);
    expect(safeCopyName(long, "win32")).not.toMatch(/[. ]$/);
  });

  it("shortens a long name and keeps its ending", () => {
    const name = safeCopyName(`${"ש".repeat(300)}.txt`)!;
    expect(name.endsWith(".txt")).toBe(true);
    expect(Buffer.byteLength(name)).toBeLessThanOrEqual(200);
  });
});

describe("copyReceivedFile", () => {
  it("writes the bytes to the app's own private folder and copies that file", async () => {
    expect(await copyReceivedFile(dir, "../logo.png", new Uint8Array([1, 2]), copy, marked)).toBe(true);
    const target = copy.mock.calls[0]![0];
    expect(path.basename(target)).toBe("logo.png");
    expect(path.dirname(path.dirname(target))).toBe(dir);
    expect([...fs.readFileSync(target)]).toEqual([1, 2]);
    if (process.platform === "win32") return; // Windows has no such modes; the profile folder is private.
    expect(fs.statSync(target).mode & 0o777).toBe(0o600);
    expect(fs.statSync(dir).mode & 0o777).toBe(0o700);
  });

  it.runIf(process.platform === "darwin")("marks the file as quarantined before the copy, so Gatekeeper checks it", async () => {
    let atCopy = "";
    copy.mockImplementation(async (file) => {
      atCopy = attributes(file);
    });
    expect(await copyReceivedFile(dir, "run me;$(x).command", new Uint8Array([1]), copy)).toBe(true);
    expect(atCopy).toMatch(/^com\.apple\.quarantine: 0081;[0-9a-f]{8};Skynet;[0-9A-F-]{36}$/m);
  });

  it("marks the file as a download from the internet on Windows", async () => {
    const file = path.join(tmp, "a.txt");
    await quarantineFile(file, "win32");
    // On a Mac this is a plain file with that name; on Windows it is a stream of a.txt.
    expect(fs.readFileSync(`${file}:Zone.Identifier`, "utf8")).toBe("[ZoneTransfer]\r\nZoneId=3\r\n");
  });

  it.runIf(process.platform === "win32")("[Windows] marks the file before the copy", async () => {
    let atCopy = "";
    copy.mockImplementation(async (file) => void (atCopy = fs.readFileSync(`${file}:Zone.Identifier`, "utf8")));
    expect(await copyReceivedFile(dir, "run me.cmd", new Uint8Array([1]), copy)).toBe(true);
    expect(atCopy).toContain("ZoneId=3");
    expect([...fs.readFileSync(copy.mock.calls[0]![0])]).toEqual([1]);
  });

  it("copies nothing and keeps no file when the mark fails", async () => {
    const fail = async () => {
      throw new Error("no xattr");
    };
    expect(await copyReceivedFile(dir, "a.txt", new Uint8Array(1), copy, fail)).toBe(false);
    expect(copy).not.toHaveBeenCalled();
    expect(fs.readdirSync(dir)).toEqual([]);
  });

  it("keeps every remote name inside the app's folder", async () => {
    for (const name of ["../../a.txt", "/etc/a.txt", "..\\..\\a.txt", "a/../../a.txt", ".../a.txt"]) {
      expect(await copyReceivedFile(dir, name, new Uint8Array(1), copy, marked)).toBe(true);
      const target = copy.mock.calls.at(-1)![0];
      expect(path.dirname(path.dirname(fs.realpathSync(target)))).toBe(dir);
    }
    expect(fs.readdirSync(tmp).sort()).toEqual(["copied-files", "repo", "state"]);
    expect(fs.readdirSync(dir)).toHaveLength(1);
  });

  it("keeps only the newest file, and clears all of them", async () => {
    await copyReceivedFile(dir, "a.txt", new Uint8Array([1]), copy, marked);
    await copyReceivedFile(dir, "a.txt", new Uint8Array([2]), copy, marked);
    expect(fs.existsSync(copy.mock.calls[0]![0])).toBe(false);
    expect([...fs.readFileSync(copy.mock.calls[1]![0])]).toEqual([2]);
    clearCopiedFiles(dir);
    expect(fs.existsSync(dir)).toBe(false);
    clearCopiedFiles(dir);
  });

  it.skipIf(process.platform === "win32" || process.getuid?.() === 0)("keeps the new file when an old folder cannot be deleted", async () => {
    await copyReceivedFile(dir, "a.txt", new Uint8Array([1]), copy, marked);
    const old = path.dirname(copy.mock.calls[0]![0]);
    fs.chmodSync(old, 0o500);
    try {
      expect(await copyReceivedFile(dir, "b.txt", new Uint8Array([2]), copy, marked)).toBe(true);
      expect(fs.existsSync(copy.mock.calls[1]![0])).toBe(true);
    } finally {
      fs.chmodSync(old, 0o700);
    }
  });

  it("refuses a file over the limit, other data and a bad name", async () => {
    expect(await copyReceivedFile(dir, "a", new Uint8Array(COPY_FILE_MAX_BYTES + 1), copy, marked)).toBe(false);
    expect(await copyReceivedFile(dir, "a", "file:///etc/passwd", copy, marked)).toBe(false);
    expect(await copyReceivedFile(dir, "..", new Uint8Array(1), copy, marked)).toBe(false);
    expect(copy).not.toHaveBeenCalled();
    expect(fs.existsSync(dir)).toBe(false);
  });

  it("leaves no file behind when the clipboard fails", async () => {
    copy.mockRejectedValue(new Error("busy"));
    expect(await copyReceivedFile(dir, "a.txt", new Uint8Array(1), copy, marked)).toBe(false);
    expect(fs.readdirSync(dir)).toEqual([]);
  });
});

describe("handleCopyIpc", () => {
  const page = { from: "the app page" };
  const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
  const bytes = new Uint8Array([1]);
  /** The path the fake clipboard names. */
  let named: string | null;
  /** How long the mark of a file takes, by its name. */
  let slow: Record<string, number>;
  let stop: () => Promise<void>;
  let call: (channel: string, event: unknown, ...args: unknown[]) => Promise<unknown>;

  beforeEach(() => {
    named = null;
    slow = {};
    copy.mockImplementation(async (file) => void (named = file));
    const handlers = new Map<string, (event: unknown, ...args: unknown[]) => unknown>();
    const ipc = { handle: (channel: string, handler: (event: unknown) => unknown) => handlers.set(channel, handler) };
    stop = handleCopyIpc(ipc as never, (event) => (event as unknown) === page, {
      stateDir: state,
      dir,
      copy,
      mark: (file) => sleep(slow[path.basename(file)] ?? 0),
    });
    call = async (channel, event, ...args) => handlers.get(channel)!(event, ...args);
  });

  it("refuses a call that does not come from the app page", async () => {
    for (const other of [{}, null, { ...page }]) {
      expect(await call("files:copy", other, folder, "src/my file.ts")).toBe(false);
      expect(await call("files:copy-received", other, "a.txt", bytes)).toBe(false);
    }
    expect(copy).not.toHaveBeenCalled();
    expect(fs.existsSync(dir)).toBe(false);
    expect(await call("files:copy", page, folder, "src/my file.ts")).toBe(true);
    expect(await call("files:copy-received", page, "a.txt", bytes)).toBe(true);
  });

  it("puts the newest of two overlapping files on the clipboard, and keeps that file", async () => {
    for (const times of [{ "a.txt": 60, "b.txt": 5 }, { "a.txt": 20, "b.txt": 40 }]) {
      slow = times;
      const done = [call("files:copy-received", page, "a.txt", bytes), call("files:copy-received", page, "b.txt", bytes)];
      expect(await Promise.all(done)).toEqual([true, true]);
      expect(path.basename(named!)).toBe("b.txt");
      expect(fs.existsSync(named!)).toBe(true);
    }
  });

  it("keeps the order of a remote file and a file of the picked folder", async () => {
    slow = { "a.txt": 40 };
    const received = () => call("files:copy-received", page, "a.txt", bytes);
    const picked = () => call("files:copy", page, folder, "src/my file.ts");
    await Promise.all([received(), picked()]);
    expect(path.basename(named!)).toBe("my file.ts");
    await Promise.all([picked(), received()]);
    expect(path.basename(named!)).toBe("a.txt");
    expect(fs.existsSync(named!)).toBe(true);
  });

  it("copies the next file after one that fails, and a failure keeps the older file", async () => {
    await call("files:copy-received", page, "a.txt", bytes);
    copy.mockRejectedValueOnce(new Error("busy"));
    const done = [call("files:copy-received", page, "b.txt", bytes)];
    expect(await Promise.all(done)).toEqual([false]);
    expect(path.basename(named!)).toBe("a.txt");
    expect(fs.existsSync(named!)).toBe(true);
    expect(await call("files:copy-received", page, "c.txt", bytes)).toBe(true);
  });

  it("puts no path on the clipboard when the app quits during a copy, and then cleans up", async () => {
    slow = { "a.txt": 30 };
    const running = call("files:copy-received", page, "a.txt", bytes);
    await sleep(5);
    const stopped = stop();
    expect(await call("files:copy-received", page, "b.txt", bytes)).toBe(false);
    expect(await call("files:copy", page, folder, "src/my file.ts")).toBe(false);
    await stopped;
    expect(await running).toBe(false);
    expect(named).toBeNull();
    expect(fs.existsSync(dir)).toBe(false);
  });

  it("waits at quit for a clipboard write that runs, before it deletes the file", async () => {
    let there = false;
    // A busy computer can start the write late, and a stop before the write refuses the copy.
    const writes = new Promise<void>((began) => {
      copy.mockImplementation(async (file) => {
        began();
        await sleep(30);
        there = fs.existsSync(file);
      });
    });
    const running = call("files:copy-received", page, "a.txt", bytes);
    await writes;
    await stop();
    expect(there).toBe(true);
    expect(await running).toBe(true);
    expect(fs.existsSync(dir)).toBe(false);
  });
});
