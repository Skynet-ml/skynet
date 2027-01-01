import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createFolderIn,
  isAppPageSender,
  isSafeToOpen,
  isValidFolderName,
  MAX_PICKED_FOLDERS,
  openPickedFile,
  PICKED_FOLDERS_FILE,
  pickSettingsPath,
  recordPickedFolder,
  rememberPickedFolder,
  resolvePickedFile,
  resolvePickedFolder,
  resolveWithPickedRoot,
  revealPickedFolder,
  startFolder,
  type FolderSender,
} from "../src/main/folders";

describe("isValidFolderName", () => {
  it("accepts a plain name", () => {
    for (const name of ["my-harness", "Harness 2", "a.b", "תיקייה", "x".repeat(255)]) {
      expect(isValidFolderName(name)).toBe(true);
    }
  });

  it("refuses empty names, separators, .. and other values", () => {
    for (const name of ["", " ", " lead", "trail ", ".", "..", "a..b", "../x", "a/b", "/abs", "a\\b", "a\0b", "x".repeat(256), "ת".repeat(128), null, undefined, 1, ["a"]]) {
      expect(isValidFolderName(name)).toBe(false);
    }
  });

  it("refuses the reserved names and characters of Windows only on Windows", () => {
    for (const name of ["CON", "con", "nul.txt", "COM1", "lpt9.log", "aux .txt", "a:b", "a?", 'a"b', "a|b", "a<b", "tab\there", "dot."]) {
      expect(isValidFolderName(name, "win32"), name).toBe(false);
      expect(isValidFolderName(name, "darwin"), name).toBe(true);
    }
    for (const name of ["console", "com10", "my-harness", "תיקייה", "a.b"]) expect(isValidFolderName(name, "win32"), name).toBe(true);
  });
});

describe("createFolderIn", () => {
  let tmp: string;
  let root: string;

  beforeEach(() => {
    tmp = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-folders-"));
    root = path.join(tmp, "Documents", "Skynet");
  });

  afterEach(() => {
    fs.rmSync(tmp, { recursive: true, force: true });
  });

  it("creates the root and an empty folder, and returns its absolute path", () => {
    const created = createFolderIn(root, "harness");
    expect(created).toBe(path.join(root, "harness"));
    expect(fs.statSync(created!).isDirectory()).toBe(true);
    expect(fs.readdirSync(created!)).toEqual([]);
  });

  it("refuses an existing folder or file", () => {
    expect(createFolderIn(root, "harness")).not.toBeNull();
    fs.writeFileSync(path.join(root, "harness", "keep.txt"), "x");
    expect(createFolderIn(root, "harness")).toBeNull();
    expect(fs.readdirSync(path.join(root, "harness"))).toEqual(["keep.txt"]);
    fs.writeFileSync(path.join(root, "file"), "x");
    expect(createFolderIn(root, "file")).toBeNull();
  });

  it("refuses an invalid name and creates nothing outside the root", () => {
    for (const name of ["", "..", "../escape", "a/b"]) expect(createFolderIn(root, name)).toBeNull();
    expect(fs.existsSync(path.join(tmp, "Documents", "escape"))).toBe(false);
    expect(fs.existsSync(path.join(root, "a"))).toBe(false);
  });
});

describe("isAppPageSender", () => {
  const frontendUrl = "http://127.0.0.1:43123";
  const appPage: FolderSender = { fromAppWindow: true, fromMainFrame: true, frameUrl: "http://127.0.0.1:43123/optimizations/new" };

  it("accepts the main frame of the app window on the local web app origin", () => {
    expect(isAppPageSender(appPage, frontendUrl)).toBe(true);
  });

  it("refuses another window or an iframe", () => {
    expect(isAppPageSender({ ...appPage, fromAppWindow: false }, frontendUrl)).toBe(false);
    expect(isAppPageSender({ ...appPage, fromMainFrame: false }, frontendUrl)).toBe(false);
  });

  it("refuses other origins, the onboarding page and a missing URL", () => {
    for (const frameUrl of [
      "http://127.0.0.1:43124/",
      "http://localhost:43123/",
      "https://127.0.0.1:43123/",
      "https://skynetml.com/",
      "file:///Applications/Skynet.app/index.html",
      "not a url",
      "",
      undefined,
    ]) {
      expect(isAppPageSender({ ...appPage, frameUrl }, frontendUrl)).toBe(false);
    }
  });

  it("refuses every call before the web app runs", () => {
    expect(isAppPageSender(appPage, null)).toBe(false);
  });
});

describe("recordPickedFolder", () => {
  let tmp: string;
  let stateDir: string;
  const read = (): string[] => JSON.parse(fs.readFileSync(path.join(stateDir, PICKED_FOLDERS_FILE), "utf8"));
  const folder = (name: string): string => {
    const dir = path.join(tmp, name);
    fs.mkdirSync(dir, { recursive: true });
    return dir;
  };

  beforeEach(() => {
    tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "skynet-picked-")));
    stateDir = path.join(tmp, "state");
  });

  afterEach(() => {
    fs.rmSync(tmp, { recursive: true, force: true });
  });

  it("creates the list and adds each folder once, newest last", () => {
    const a = folder("a");
    const b = folder("b");
    recordPickedFolder(stateDir, a);
    recordPickedFolder(stateDir, b);
    recordPickedFolder(stateDir, a);
    expect(read()).toEqual([b, a]);
    expect(fs.readdirSync(stateDir)).toEqual([PICKED_FOLDERS_FILE]);
  });

  it("stores the resolved path of a linked folder", () => {
    const real = folder("real");
    const link = path.join(tmp, "link");
    // A junction is the folder link that Windows lets every user create. Other systems ignore the word.
    fs.symlinkSync(real, link, "junction");
    recordPickedFolder(stateDir, link);
    expect(read()).toEqual([real]);
  });

  it("keeps only the last 200 folders, and the list survives a restart", () => {
    const dirs = Array.from({ length: MAX_PICKED_FOLDERS + 5 }, (_, i) => folder(`f${i}`));
    for (const dir of dirs) recordPickedFolder(stateDir, dir);
    expect(MAX_PICKED_FOLDERS).toBe(200);
    expect(read()).toEqual(dirs.slice(-MAX_PICKED_FOLDERS));
    // Each call reads the list from disk, as a new app process does.
    recordPickedFolder(stateDir, folder("after-restart"));
    expect(read()).toHaveLength(MAX_PICKED_FOLDERS);
    expect(read().at(-1)).toBe(path.join(tmp, "after-restart"));
    expect(read()[0]).toBe(dirs[6]);
  });

  it("starts again from a damaged list", () => {
    fs.mkdirSync(stateDir, { recursive: true });
    fs.writeFileSync(path.join(stateDir, PICKED_FOLDERS_FILE), "{not json");
    const a = folder("a");
    recordPickedFolder(stateDir, a);
    expect(read()).toEqual([a]);
  });
});

describe("rememberPickedFolder", () => {
  let tmp: string;

  beforeEach(() => {
    tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "skynet-remember-")));
  });

  afterEach(() => {
    fs.rmSync(tmp, { recursive: true, force: true });
  });

  it("records a picked or created folder and returns it", () => {
    const stateDir = path.join(tmp, "state");
    const created = createFolderIn(path.join(tmp, "Skynet"), "my-app");
    const log = vi.fn();
    expect(rememberPickedFolder(stateDir, created, log)).toBe(created);
    expect(JSON.parse(fs.readFileSync(path.join(stateDir, PICKED_FOLDERS_FILE), "utf8"))).toEqual([created]);
    expect(log).not.toHaveBeenCalled();
  });

  it("returns nothing and records nothing for a cancelled pick", () => {
    const stateDir = path.join(tmp, "state");
    expect(rememberPickedFolder(stateDir, null, vi.fn())).toBeNull();
    expect(fs.existsSync(stateDir)).toBe(false);
  });

  it("still returns a created folder when the record fails, and logs the error", () => {
    // A file where the state folder must be makes the record fail.
    const stateDir = path.join(tmp, "state");
    fs.writeFileSync(stateDir, "");
    const created = createFolderIn(path.join(tmp, "Skynet"), "my-app");
    const log = vi.fn();
    expect(rememberPickedFolder(stateDir, created, log)).toBe(created);
    expect(log).toHaveBeenCalledOnce();
  });
});

describe("resolvePickedFile", () => {
  let state: string;
  let root: string;
  beforeEach(() => {
    state = fs.mkdtempSync(path.join(os.tmpdir(), "state-"));
    root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "repo-")));
    fs.mkdirSync(path.join(root, "src"));
    fs.writeFileSync(path.join(root, "src", "app.ts"), "x");
    fs.writeFileSync(path.join(path.dirname(root), "outside.txt"), "x");
    recordPickedFolder(state, root);
  });
  afterEach(() => {
    fs.rmSync(state, { recursive: true, force: true });
    fs.rmSync(root, { recursive: true, force: true });
    fs.rmSync(path.join(path.dirname(root), "outside.txt"), { force: true });
  });

  it("resolves a relative or absolute file in a picked folder", () => {
    const file = path.join(root, "src", "app.ts");
    expect(resolvePickedFile(state, root, "src/app.ts")).toBe(file);
    expect(resolvePickedFile(state, root, file)).toBe(file);
    expect(resolvePickedFile(state, path.join(root, "src"), "app.ts")).toBe(file);
  });

  it("refuses a folder the user did not pick, an escape, a link out, a folder and a missing file", () => {
    // Windows lets only some users create a file link. Without the link the check below reads a missing file.
    if (process.platform !== "win32") fs.symlinkSync(path.join(path.dirname(root), "outside.txt"), path.join(root, "link.txt"));
    expect(resolvePickedFile(state, path.dirname(root), "outside.txt")).toBeNull();
    expect(resolvePickedFile(state, root, "../outside.txt")).toBeNull();
    expect(resolvePickedFile(state, root, "link.txt")).toBeNull();
    expect(resolvePickedFile(state, root, "src")).toBeNull();
    expect(resolvePickedFile(state, root, "src/none.ts")).toBeNull();
    expect(resolvePickedFile(state, "src", "app.ts")).toBeNull();
    expect(resolvePickedFile(state, root, 1)).toBeNull();
  });

  it("reads a ~/ path from the home folder and still keeps it inside the picked folder", () => {
    const home = vi.spyOn(os, "homedir").mockReturnValue(path.dirname(root));
    try {
      expect(resolvePickedFile(state, root, `~/${path.basename(root)}/src/app.ts`)).toBe(
        fs.realpathSync(path.join(root, "src", "app.ts")),
      );
      expect(resolvePickedFile(state, root, "~/outside.txt")).toBeNull();
    } finally {
      home.mockRestore();
    }
  });

  it("never looks at a path on another computer that the user did not pick (Windows)", () => {
    const realpath = vi.spyOn(fs, "realpathSync");
    try {
      for (const file of ["\\\\host\\share\\a.md", "//host/share/a.md", "\\\\?\\C:\\a.md"]) {
        expect(resolveWithPickedRoot(state, root, file, "win32")).toBeNull();
      }
      expect(resolveWithPickedRoot(state, "//host/share", "a.md", "win32")).toBeNull();
      expect(realpath).not.toHaveBeenCalled();
    } finally {
      realpath.mockRestore();
    }
  });

  it("finds files in a picked drive or share root (Windows rules)", async () => {
    const realpath = vi.spyOn(fs, "realpathSync").mockImplementation(((name: string) => name) as never);
    const stat = vi.spyOn(fs, "statSync").mockReturnValue({ isFile: () => true, isDirectory: () => true } as never);
    const shell = { showItemInFolder: () => {} };
    try {
      for (const [pick, folder, file, target] of [
        ["D:\\", "D:\\", "a.md", "D:\\a.md"],
        ["D:\\", "D:\\proj", "src/a.md", "D:\\proj\\src\\a.md"],
        ["\\\\srv\\share\\", "\\\\srv\\share\\", "a.md", "\\\\srv\\share\\a.md"],
        ["\\\\srv\\share\\", "\\\\srv\\share", "a.md", "\\\\srv\\share\\a.md"],
        ["\\\\srv\\share\\", "\\\\srv\\share\\proj", "a.md", "\\\\srv\\share\\proj\\a.md"],
        ["D:\\proj", "D:\\proj", "D:\\proj\\a.md", "D:\\proj\\a.md"],
      ] as const) {
        fs.writeFileSync(path.join(state, PICKED_FOLDERS_FILE), JSON.stringify([pick]));
        expect(resolveWithPickedRoot(state, folder, file, "win32"), folder).toEqual({ target, pickedRoot: pick });
        expect(await revealPickedFolder(state, folder, shell, "win32"), folder).toBe(true);
      }
      for (const [pick, folder, file] of [
        ["D:\\proj", "D:\\proj2", "a.md"],
        ["D:\\proj", "D:\\proj", "..\\proj2\\a.md"],
        ["D:\\", "C:\\", "a.md"],
        ["D:\\", "D:\\", "C:\\a.md"],
        ["\\\\srv\\share\\", "\\\\srv\\share2\\", "a.md"],
      ] as const) {
        fs.writeFileSync(path.join(state, PICKED_FOLDERS_FILE), JSON.stringify([pick]));
        expect(resolveWithPickedRoot(state, folder, file, "win32"), `${folder} ${file}`).toBeNull();
      }
    } finally {
      realpath.mockRestore();
      stat.mockRestore();
    }
  });

  it("refuses a name with a stream, which is a second name of a file or folder on Windows", async () => {
    const shell = { showItemInFolder: () => {} };
    expect(resolveWithPickedRoot(state, root, "src/app.ts::$DATA", "win32")).toBeNull();
    expect(resolveWithPickedRoot(state, `${root}\\src::$INDEX_ALLOCATION`, "app.ts", "win32")).toBeNull();
    const realpath = vi.spyOn(fs, "realpathSync");
    try {
      expect(await revealPickedFolder(state, `${root}\\src::$INDEX_ALLOCATION`, shell, "win32")).toBe(false);
      expect(realpath).not.toHaveBeenCalled();
    } finally {
      realpath.mockRestore();
    }
  });

  it.runIf(process.platform === "win32")("[Windows] finds a file and shows a folder when the user picked the whole drive", async () => {
    const drive = path.parse(root).root;
    recordPickedFolder(state, drive);
    const file = path.join(root, "src", "app.ts");
    expect(resolveWithPickedRoot(state, drive, file)).toEqual({ target: file, pickedRoot: drive });
    expect(resolveWithPickedRoot(state, root, "src/app.ts")).toEqual({ target: file, pickedRoot: drive });
    expect(await revealPickedFolder(state, root, { showItemInFolder: () => {} })).toBe(true);
  });

  it.runIf(process.platform === "win32")("[Windows] finds a file when the user picked a share root", (ctx) => {
    // The administrator share of this computer. An account without administrator rights cannot open it.
    const share = `\\\\localhost\\${root[0]}$\\`;
    if (!fs.existsSync(share)) ctx.skip(`${share} is not open to this account`);
    recordPickedFolder(state, share);
    const file = path.join(share, root.slice(3), "src", "app.ts");
    expect(resolveWithPickedRoot(state, share, file)?.target).toBe(file);
  });

  it("refuses an absolute file outside the folder, and a folder that links out", () => {
    expect(resolvePickedFile(state, root, path.join(path.dirname(root), "outside.txt"))).toBeNull();
    expect(resolvePickedFile(state, root, "/etc/hosts")).toBeNull();
    fs.symlinkSync(path.dirname(root), path.join(root, "up"), "junction");
    expect(resolvePickedFile(state, path.join(root, "up"), "outside.txt")).toBeNull();
  });
});

describe("isSafeToOpen", () => {
  it("opens only document types that are not executable", () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "open-"));
    const write = (name: string, mode = 0o644) => {
      const file = path.join(dir, name);
      fs.writeFileSync(file, "x", { mode });
      fs.chmodSync(file, mode);
      return file;
    };
    expect(isSafeToOpen(write("notes.md"))).toBe(true);
    expect(isSafeToOpen(write("run.command"))).toBe(false);
    expect(isSafeToOpen(write("Run.SH"))).toBe(false);
    expect(isSafeToOpen(write("tool", 0o755))).toBe(false);
    expect(isSafeToOpen(write("chart.PNG"))).toBe(true);
    expect(isSafeToOpen(write("run.py"))).toBe(false);
    expect(isSafeToOpen(write("page.html"))).toBe(false);
    expect(isSafeToOpen(write("share.smbloc"))).toBe(false);
    expect(isSafeToOpen(write("Makefile"))).toBe(false);
    // Windows has no executable bit.
    if (process.platform !== "win32") expect(isSafeToOpen(write("data.csv", 0o755))).toBe(false);
    fs.rmSync(dir, { recursive: true, force: true });
  });
});

describe("openPickedFile", () => {
  let state: string;
  let root: string;
  const calls: string[] = [];
  const shell = {
    showItemInFolder: (file: string) => void calls.push(`reveal ${path.basename(file)}`),
    openPath: async (file: string) => {
      calls.push(`open ${path.basename(file)}`);
      return path.basename(file) === "broken.md" ? "no app" : "";
    },
  };
  beforeEach(() => {
    calls.length = 0;
    state = fs.mkdtempSync(path.join(os.tmpdir(), "state-"));
    root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "repo-")));
    for (const name of ["notes.md", "run.command", "broken.md"]) fs.writeFileSync(path.join(root, name), "x");
    recordPickedFolder(state, root);
  });
  afterEach(() => {
    fs.rmSync(state, { recursive: true, force: true });
    fs.rmSync(root, { recursive: true, force: true });
  });

  it("opens a document, and only shows it in Finder when asked to", async () => {
    expect(await openPickedFile(state, root, "notes.md", false, shell)).toBe(true);
    expect(await openPickedFile(state, root, "notes.md", true, shell)).toBe(true);
    expect(calls).toEqual(["open notes.md", "reveal notes.md"]);
  });

  it("only shows a runnable file in Finder, and never opens it", async () => {
    expect(await openPickedFile(state, root, "run.command", false, shell)).toBe(true);
    expect(calls).toEqual(["reveal run.command"]);
  });

  it("refuses a file outside the picked folder and reports a failed open", async () => {
    expect(await openPickedFile(state, path.dirname(root), "notes.md", false, shell)).toBe(false);
    expect(calls).toEqual([]);
    expect(await openPickedFile(state, root, "broken.md", false, shell)).toBe(false);
  });
});

describe("revealPickedFolder", () => {
  let state: string;
  let root: string;
  const shown: string[] = [];
  const shell = {
    // A bundle that is opened starts its app, so the call must never be openPath.
    openPath: async () => {
      throw new Error("opened");
    },
    showItemInFolder: (dir: string) => void shown.push(dir),
  };
  beforeEach(() => {
    shown.length = 0;
    state = fs.mkdtempSync(path.join(os.tmpdir(), "state-"));
    root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "repo-")));
    fs.mkdirSync(path.join(root, "sub"));
    fs.mkdirSync(path.join(root, "Foo.app"));
    fs.writeFileSync(path.join(root, "notes.md"), "x");
    recordPickedFolder(state, root);
  });
  afterEach(() => {
    fs.rmSync(state, { recursive: true, force: true });
    fs.rmSync(root, { recursive: true, force: true });
  });

  it("shows a picked folder, a folder below it or an app bundle, and opens none", async () => {
    const folders = [root, path.join(root, "sub"), path.join(root, "Foo.app")];
    for (const folder of folders) expect(await revealPickedFolder(state, folder, shell)).toBe(true);
    expect(shown).toEqual(folders);
  });

  it("never looks at a folder on another computer that the user did not pick (Windows)", async () => {
    const realpath = vi.spyOn(fs, "realpathSync");
    try {
      for (const folder of ["\\\\host\\share", "//host/share", "\\\\?\\C:\\repo"]) {
        expect(await revealPickedFolder(state, folder, shell, "win32")).toBe(false);
      }
      expect(realpath).not.toHaveBeenCalled();
    } finally {
      realpath.mockRestore();
    }
  });

  it("refuses a folder that is not picked, a file, a missing path and other values", async () => {
    for (const folder of [path.dirname(root), path.join(root, "notes.md"), path.join(root, "gone"), "relative", 1, null]) {
      expect(await revealPickedFolder(state, folder, shell)).toBe(false);
    }
    expect(shown).toEqual([]);
  });
});

describe("pickSettingsPath", () => {
  const dialog = (canceled: boolean, ...filePaths: string[]) => vi.fn(async () => ({ canceled, filePaths }));

  it("opens no dialog for a call that is not from the app page", async () => {
    const show = dialog(false, "/picked/folder");
    const iframe = { fromAppWindow: true, fromMainFrame: false, frameUrl: "http://localhost:3000/" };
    expect(await pickSettingsPath(isAppPageSender(iframe, "http://localhost:3000"), "folder", show)).toBeNull();
    expect(show).not.toHaveBeenCalled();
  });

  it("asks for a file or a folder, and keeps links as links", async () => {
    const show = dialog(false, "/opt/homebrew/bin/claude");
    expect(await pickSettingsPath(true, "file", show)).toBe("/opt/homebrew/bin/claude");
    expect(show).toHaveBeenLastCalledWith({ properties: ["openFile", "showHiddenFiles", "noResolveAliases"] });
    await pickSettingsPath(true, "folder", show);
    expect(show).toHaveBeenLastCalledWith({ properties: ["openDirectory", "showHiddenFiles", "noResolveAliases"] });
  });

  it("returns null when the user cancels", async () => {
    expect(await pickSettingsPath(true, "file", dialog(true))).toBeNull();
  });
});

describe("the scratch folder of the chat engine", () => {
  let data: string;
  let state: string;
  let chat: string;
  beforeEach(() => {
    data = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "data-")));
    state = path.join(data, "local");
    chat = path.join(data, "engine", "scratch", "2027-01-01-chat");
    fs.mkdirSync(chat, { recursive: true });
    fs.mkdirSync(state);
    fs.mkdirSync(path.join(data, "engine", "userdata"));
    fs.writeFileSync(path.join(data, "engine", "userdata", "settings.json"), "{}");
    fs.writeFileSync(path.join(chat, "note.md"), "x");
  });
  afterEach(() => fs.rmSync(data, { recursive: true, force: true }));

  it("opens without a pick", () => {
    expect(resolvePickedFolder(state, chat)).toBe(chat);
    expect(resolvePickedFile(state, chat, "note.md")).toBe(path.join(chat, "note.md"));
  });

  it("opens nothing beside it", () => {
    fs.mkdirSync(path.join(data, "engine", "scratch-other"));
    for (const folder of [data, state, path.join(data, "engine"), path.join(data, "engine", "userdata"), path.join(data, "engine", "scratch-other")])
      expect(resolvePickedFolder(state, folder), folder).toBeNull();
    expect(resolvePickedFile(state, chat, "../../userdata/settings.json")).toBeNull();
  });

  it("stays closed when a link leads out of it", () => {
    fs.symlinkSync(path.join(data, "engine", "userdata"), path.join(chat, "out"));
    expect(resolvePickedFolder(state, path.join(chat, "out"))).toBeNull();
    fs.rmSync(path.join(data, "engine", "scratch"), { recursive: true });
    fs.symlinkSync(path.join(data, "engine", "userdata"), path.join(data, "engine", "scratch"));
    expect(resolvePickedFolder(state, path.join(data, "engine", "scratch"))).toBeNull();
  });
});

describe("startFolder", () => {
  it("opens the picker in a folder of WSL", () => {
    for (const folder of ["\\\\wsl.localhost\\Ubuntu\\home\\me", "\\\\WSL$\\Ubuntu-24.04"]) {
      expect(startFolder(folder)).toEqual({ defaultPath: folder });
    }
  });

  it("ignores each other path, so the page cannot make Windows call another computer", () => {
    for (const folder of [undefined, null, 1, "", "C:\\code", "\\\\server\\share", "\\\\wsl.localhost.example\\x", "\\\\wsl.localhost\\", "/home/me"]) {
      expect(startFolder(folder)).toEqual({});
    }
  });
});
