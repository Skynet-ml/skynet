import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { executableName, installedNames, isWindows } from "../src/main/platform";
import { cliFolders, dataFolder, runtimeFolder } from "../src/main/platform/paths";
import { killTree, pythonCommand, startOptions, startTimeOf } from "../src/main/platform/process-control";
import { windowsPath } from "../src/main/platform/shell-env";

const SRC = path.join(__dirname, "..", "src");

describe("process.platform", () => {
  // Window, menu and key rules that were here before platform/. Do not add a file: use platform/ instead.
  const ALLOWED = [
    "main/agent-browser-electron.ts",
    "main/agent-browser.ts",
    "main/agent-computer-electron.ts",
    "main/index.ts",
    "preload/index.ts",
  ];

  it("is read only in platform/ and in the files that already read it", () => {
    const readers = fs
      .readdirSync(SRC, { recursive: true, encoding: "utf8" })
      .map((file) => file.replaceAll("\\", "/"))
      .filter((file) => /\.[cm]?[jt]sx?$/.test(file) && !file.startsWith("main/platform/"))
      .filter((file) => /process\s*\.\s*platform|os\s*\.\s*platform\s*\(/.test(fs.readFileSync(path.join(SRC, file), "utf8")));
    expect(readers.sort()).toEqual(ALLOWED);
  });
});

describe("platform names", () => {
  it("adds .exe only on Windows", () => {
    expect([isWindows("win32"), isWindows("darwin")]).toEqual([true, false]);
    expect([executableName("uv", "win32"), executableName("uv", "darwin")]).toEqual(["uv.exe", "uv"]);
    expect(installedNames("claude", "win32")).toEqual(["claude.exe", "claude.cmd"]);
    expect(installedNames("claude", "darwin")).toEqual(["claude"]);
  });
});

describe("platform folders", () => {
  const home = "C:\\Users\\x";
  const roaming = `${home}\\AppData\\Roaming\\Skynet`;

  it("keeps the large files out of the roaming profile on Windows", () => {
    expect(runtimeFolder(roaming, { LOCALAPPDATA: "D:\\Local" }, "win32", home)).toBe("D:\\Local\\Skynet");
    expect(runtimeFolder(roaming, {}, "win32", home)).toBe(`${home}\\AppData\\Local\\Skynet`);
    expect(runtimeFolder("/Users/x/Library/Application Support/Skynet", {}, "darwin")).toBe("/Users/x/Library/Application Support/Skynet");
  });

  it("puts all data in the folder of the override", () => {
    const env = { SKYNET_DESKTOP_DATA_DIR: "D:\\data", LOCALAPPDATA: "D:\\Local" };
    expect(dataFolder(roaming, env)).toBe("D:\\data");
    expect(dataFolder(roaming, {})).toBe(roaming);
    expect(runtimeFolder("D:\\data", env, "win32", home)).toBe("D:\\data");
  });

  it("lists the CLI folders of each system", () => {
    expect(cliFolders("/Users/x", {}, "darwin")).toEqual(["/Users/x/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"]);
    expect(cliFolders(home, {}, "win32")).toEqual([
      `${home}\\.local\\bin`,
      `${home}\\AppData\\Roaming\\npm`,
      `${home}\\AppData\\Local\\Microsoft\\WinGet\\Links`,
    ]);
  });

  it("reads PATH in any case on Windows and adds each CLI folder once", () => {
    const own = `C:\\Windows\\System32;${home}\\.local\\bin`;
    expect(windowsPath({ Path: own }, home).split(";")).toEqual([
      "C:\\Windows\\System32",
      `${home}\\.local\\bin`,
      `${home}\\AppData\\Roaming\\npm`,
      `${home}\\AppData\\Local\\Microsoft\\WinGet\\Links`,
    ]);
  });
});

describe("process control", () => {
  it("uses a process group on a Mac and a hidden window on Windows", () => {
    expect(startOptions("darwin")).toEqual({ detached: true });
    expect(startOptions("win32")).toEqual({ detached: false, windowsHide: true });
  });

  it("starts Python as before on a Mac", () => {
    expect(pythonCommand("main.py", "darwin")).toEqual(["python", "main.py"]);
    const [python, flag, wrapper, script] = pythonCommand("main.py", "win32");
    expect([python, flag, script]).toEqual(["python", "-c", "main.py"]);
    // A quote would need an escape on the Windows command line.
    expect(wrapper).not.toContain('"');
  });

  it("throws for a process that does not exist, and finds no start time", async () => {
    expect(() => killTree(2 ** 22 + 7, "SIGKILL")).toThrow();
    expect(await startTimeOf(2 ** 22 + 7)).toBeNull();
  }, 60_000);

  // `ps` counts from the clock of now, so a step of the clock would change its answer for the same process.
  it("reads a start time on Linux that a step of the clock does not change", async () => {
    const proc = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-proc-"));
    try {
      fs.mkdirSync(path.join(proc, "42"));
      fs.writeFileSync(path.join(proc, "42", "stat"), `42 (a) b) S ${Array.from({ length: 18 }, () => "0").join(" ")} 1234 0\n`);
      fs.mkdirSync(path.join(proc, "sys/kernel/random"), { recursive: true });
      fs.writeFileSync(path.join(proc, "sys/kernel/random/boot_id"), "boot-1\n");
      expect(await startTimeOf(42, "linux", proc)).toBe("boot-1 1234");
      expect(await startTimeOf(43, "linux", proc)).toBeNull();
    } finally {
      fs.rmSync(proc, { recursive: true, force: true });
    }
  });

  it("does not block the app while it reads a start time", async () => {
    let turns = 0;
    const timer = setInterval(() => turns++, 1);
    await startTimeOf(process.pid);
    clearInterval(timer);
    expect(turns).toBeGreaterThan(0);
  }, 60_000);
});
