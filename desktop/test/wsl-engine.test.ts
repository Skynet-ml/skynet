import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { killActiveCommands } from "../src/main/supervisor";
import { fromWslUnc, isManagedWindows, openWsl, parseDistros, prepareWslEngine, setupWslEngine, toWslUnc, WSL_FAILED_FILE, type Wsl } from "../src/main/wsl-engine";

const LIST = "  NAME            STATE           VERSION\r\n* Ubuntu-24.04    Running         2\r\n  My Distro       Stopped         2\r\n";

let dir: string;
let home: string;
let resources: string;

function program(name: string, body: string): string {
  const file = path.join(dir, "bin", name);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, `#!/bin/sh\n${body}\n`, { mode: 0o755 });
  return file;
}

/** A `wsl.exe` that runs the scripts on this computer, with a home folder and the Linux programs of its own. */
function fakeWsl(list = LIST): string {
  fs.writeFileSync(path.join(dir, "list"), Buffer.from(`\uFEFF${list}`, "utf16le"));
  program("flock", "exit 0");
  program("sha256sum", "shasum -a 256");
  program("wslpath", `[ ! -e "${dir}/no-drives" ] || exit 1; shift 2; printf '%s\\n' "$1"`);
  program("realpath", `shift 2; [ -e "$1" ] || exit 1; printf '%s\\n' "$1"`);
  return program(
    "wsl.exe",
    `echo "$*" >>"${dir}/calls"
if [ "$1" = -l ]; then cat "${dir}/list"; exit 0; fi
[ ! -e "${dir}/asleep" ] || { echo "no answer from the service" >&2; exit 255; }
shift 3
HOME="${home}" PATH="${dir}/bin:$PATH" exec "$@"`,
  );
}

/** An archive with the layout of the Linux engine. */
function archive(version = "one"): string {
  const engine = path.join(dir, version, "engine");
  fs.mkdirSync(path.join(engine, "t3", "dist"), { recursive: true });
  fs.writeFileSync(path.join(engine, "node"), `#!/bin/sh\necho ${version}\n`, { mode: 0o755 });
  fs.writeFileSync(path.join(engine, "engine.mjs"), version);
  fs.writeFileSync(path.join(engine, "t3", "dist", "bin.mjs"), version);
  const file = path.join(resources, "wsl", "wsl-runtime.tar.gz");
  fs.mkdirSync(path.dirname(file), { recursive: true });
  execFileSync("tar", ["-czf", file, "-C", path.join(dir, version), "engine"]);
  fs.writeFileSync(`${file}.sha256`, `${createHash("sha256").update(fs.readFileSync(file)).digest("hex")}\n`);
  return file;
}

const runtimes = () => fs.readdirSync(path.join(home, ".skynet", "wsl-runtime")).filter((name) => name.startsWith("sha256-"));

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet wsl-"));
  home = path.join(dir, "home of user");
  resources = path.join(dir, "resources");
  fs.mkdirSync(home);
});
afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

describe("names", () => {
  it("reads the list of WSL in both encodings", () => {
    const expected = [
      { name: "Ubuntu-24.04", isDefault: true },
      { name: "My Distro", isDefault: false },
    ];
    expect(parseDistros(Buffer.from(`\uFEFF${LIST}`, "utf16le"))).toEqual(expected);
    expect(parseDistros(Buffer.from(LIST, "utf16le"))).toEqual(expected);
    expect(parseDistros(Buffer.from(LIST))).toEqual(expected);
  });

  it("takes no name that wsl.exe could read as an option", () => {
    expect(parseDistros(Buffer.from("  NAME  STATE  VERSION\n  --exec  Running  2\n"))).toEqual([]);
  });

  it("translates a folder in both directions", () => {
    expect(fromWslUnc("\\\\wsl.localhost\\Ubuntu\\home\\u\\app ")).toEqual({ distro: "Ubuntu", linux: "/home/u/app " });
    expect(fromWslUnc("\\\\wsl$\\Ubuntu")).toEqual({ distro: "Ubuntu", linux: "/" });
    expect(fromWslUnc("\\\\server\\share\\app")).toBeNull();
    expect(fromWslUnc("C:\\app")).toBeNull();
    expect(toWslUnc("Ubuntu", "/home/u")).toBe("\\\\wsl.localhost\\Ubuntu\\home\\u");
  });
});

// The fake wsl.exe is a shell script.
describe.skipIf(process.platform === "win32")("the engine in the distribution", () => {
  const prepare = (wsl: Wsl | null, distro: string | null = null) => prepareWslEngine(wsl, distro, resources, null, () => {});

  it("installs the engine one time and names its folder", async () => {
    archive();
    const wsl = openWsl(fakeWsl());
    const first = await prepare(wsl);
    if (!first.ok) throw new Error(first.message);
    expect(first.runtime).toMatchObject({ distro: "Ubuntu-24.04", home });
    expect(first.runtime.path).toContain(path.join(dir, "bin"));
    expect(execFileSync(path.join(first.runtime.root, "node"), { encoding: "utf8" })).toBe("one\n");
    const made = fs.statSync(path.join(first.runtime.root, "engine.mjs")).ino;
    expect(await prepare(wsl)).toEqual(first);
    expect(fs.statSync(path.join(first.runtime.root, "engine.mjs")).ino).toBe(made);
  });

  it("installs a changed engine again", async () => {
    archive();
    const wsl = openWsl(fakeWsl());
    const first = await prepare(wsl);
    if (!first.ok) throw new Error(first.message);
    fs.writeFileSync(path.join(first.runtime.root, "engine.mjs"), "changed");
    expect(await prepare(wsl)).toEqual(first);
    expect(fs.readFileSync(path.join(first.runtime.root, "engine.mjs"), "utf8")).toBe("one");
  });

  it("copies the archive when Linux does not see the drives of Windows", async () => {
    const file = archive();
    fs.writeFileSync(path.join(dir, "no-drives"), "");
    const copied: string[] = [];
    const wsl = openWsl(fakeWsl(), async (_from, distro, to) => {
      copied.push(distro);
      fs.copyFileSync(file, to);
    });
    const installed = await wsl.install("Ubuntu-24.04", "C:\\Skynet\\wsl-runtime.tar.gz", fs.readFileSync(`${file}.sha256`, "utf8").trim());
    expect(copied).toEqual(["Ubuntu-24.04"]);
    expect(fs.existsSync(path.join(installed, "engine.mjs"))).toBe(true);
    expect(fs.readdirSync(path.dirname(installed)).filter((name) => name.startsWith("archive"))).toEqual([]);
  });

  it("refuses an archive with another SHA-256", async () => {
    const file = archive();
    fs.writeFileSync(`${file}.sha256`, "0".repeat(64));
    const start = await prepare(openWsl(fakeWsl()));
    expect(start).toMatchObject({ ok: false, keep: true });
    expect(!start.ok && start.message).toContain("does not match its recorded SHA-256");
    expect(runtimes()).toEqual([]);
  });

  it("removes only the older versions, also in a home folder with a space", async () => {
    const wsl = openWsl(fakeWsl());
    const roots: string[] = [];
    for (const version of ["one", "two", "three"]) {
      archive(version);
      const start = await prepare(wsl);
      if (!start.ok) throw new Error(start.message);
      roots.push(start.runtime.root);
      const age = new Date(Date.now() - (10 - roots.length) * 60_000);
      fs.utimesSync(path.join(start.runtime.root, ".selected"), age, age);
    }
    // macOS has no /proc, so there each version counts as in use and stays.
    await wsl.prune("Ubuntu-24.04", roots[2]!);
    expect(fs.existsSync(roots[2]!) && fs.existsSync(roots[1]!)).toBe(true);
    expect(fs.existsSync(roots[0]!)).toBe(!fs.existsSync("/proc/self"));
    expect(fs.existsSync(home)).toBe(true);
  });

  it("keeps the setting only when WSL can work later", async () => {
    archive();
    expect(await prepare(null)).toMatchObject({ ok: false, keep: true });
    expect(await prepare(openWsl(fakeWsl()), "Debian")).toEqual({ ok: false, keep: false, message: "WSL distro is not installed: Debian" });
    expect(await prepare(openWsl(fakeWsl("  NAME  STATE  VERSION\r\n")))).toMatchObject({ ok: false, keep: false });
    expect(await prepare(openWsl(fakeWsl(LIST.replace("*", " "))))).toMatchObject({ ok: false, keep: false, message: "WSL has no default distribution." });
    const wsl = openWsl(fakeWsl());
    fs.writeFileSync(path.join(dir, "asleep"), "");
    expect(await prepare(wsl)).toMatchObject({ ok: false, keep: true, message: "no answer from the service" });
  });

  it("finds only a folder that is there", async () => {
    const wsl = openWsl(fakeWsl());
    expect(await wsl.folder("Ubuntu-24.04", home)).toBe(home);
    expect(await wsl.folder("Ubuntu-24.04", `${home}/none`)).toBeNull();
    expect(await wsl.folder("Ubuntu-24.04", `${home}\nx`)).toBeNull();
    fs.writeFileSync(path.join(dir, "asleep"), "");
    await expect(wsl.folder("Ubuntu-24.04", home)).rejects.toThrow("no answer");
  });
});

describe.skipIf(process.platform === "win32")("the policy of the Windows computer", () => {
  const TOP = "HKEY_LOCAL_MACHINE\\SOFTWARE\\Policies";
  const KEY = `${TOP}\\T3Tools\\T3Code`;

  /** A `reg.exe` that lists these keys with their lines, and fails for each other key. */
  function registry(keys: Record<string, string[]>): string {
    const cases = Object.entries(keys).map(([key, lines], index) => {
      fs.writeFileSync(path.join(dir, `key${index}`), `\r\n${lines.join("\r\n")}\r\n`);
      return `'${key}') cat "${dir}/key${index}" ;;`;
    });
    return program("reg.exe", `case "$*" in *" /reg:64") ;; *) exit 1 ;; esac\ncase "$2" in\n${cases.join("\n")}\n*) exit 1 ;;\nesac`);
  }
  const check = (keys: Record<string, string[]>, file = path.join(dir, "policy.json")) => isManagedWindows(registry(keys), file);
  const parents = { [TOP]: [`${TOP}\\Microsoft`, `${TOP}\\T3Tools`], [`${TOP}\\T3Tools`]: [KEY] };

  it("finds none when the list of a parent key does not name it", async () => {
    expect(await check({ [TOP]: [`${TOP}\\Microsoft`] })).toBe(false);
    expect(await check({ ...parents, [`${TOP}\\T3Tools`]: [`${TOP}\\T3Tools\\Other`] })).toBe(false);
  });

  it("finds the policy in the registry", async () => {
    expect(await check({ ...parents, [KEY]: [KEY, "    Policy    REG_SZ    {}"] })).toBe(true);
    expect(await check({ ...parents, [KEY]: [`${KEY}\\Clients`, "    desktop    REG_DWORD    0x1"] })).toBe(true);
    expect(await check({ ...parents, [KEY]: [`${KEY}\\Later`] })).toBe(true);
  });

  it("takes the empty keys that Group Policy leaves as no policy", async () => {
    expect(await check({ ...parents, [KEY]: [`${KEY}\\Clients`, `${KEY}\\AllowedDrivers`] })).toBe(false);
  });

  it("gives no answer when the registry or the file cannot be read", async () => {
    await expect(check({})).rejects.toThrow();
    await expect(check({ [TOP]: parents[TOP]! })).rejects.toThrow();
    await expect(check(parents)).rejects.toThrow();
    fs.writeFileSync(path.join(dir, "blocked"), "");
    await expect(check({ [TOP]: [] }, path.join(dir, "blocked", "policy.json"))).rejects.toThrow();
  });

  it("finds the policy file, also a damaged one or a link to nothing", async () => {
    const file = path.join(dir, "policy.json");
    fs.writeFileSync(file, "{");
    expect(await check({ [TOP]: [] }, file)).toBe(true);
    fs.rmSync(file);
    fs.symlinkSync(path.join(dir, "none"), file);
    expect(await check({ [TOP]: [] }, file)).toBe(true);
  });
});

describe.skipIf(process.platform === "win32")("the setting", () => {
  function setup(trusted = true, managed = async () => false, { variant = null, quitting = () => false }: { variant?: string | null; quitting?: () => boolean } = {}) {
    const handlers = new Map<string, (event: unknown, change?: unknown) => Promise<Record<string, unknown> | null>>();
    const restart = vi.fn();
    const tell = vi.fn(async () => {});
    const stateDir = path.join(dir, "local");
    const engine = setupWslEngine({
      ipcMain: { handle: (name: string, handler: never) => void handlers.set(name, handler) },
      fromAppPage: () => trusted,
      stateDir,
      resourcesDir: resources,
      variant,
      quitting,
      find: async () => openWsl(path.join(dir, "bin", "wsl.exe")),
      managed: () => managed(),
      tell,
      restart,
      log: () => {},
    });
    return { engine, restart, tell, stateDir, state: () => handlers.get("wsl-engine:state")!({}), set: (change: unknown) => handlers.get("wsl-engine:set")!({}, change) };
  }

  it("is not offered in an app without the Linux engine", async () => {
    fakeWsl();
    expect(await setup().state()).toMatchObject({ available: false });
  });

  it("is off until the user turns it on, and then restarts the engine in WSL", async () => {
    fakeWsl();
    archive();
    const { engine, restart, state, set } = setup();
    expect(await engine.env()).toEqual({});
    expect(await state()).toMatchObject({ available: true, wslOnly: false, distro: null, running: null });
    await set({ distro: "My Distro" });
    expect(restart).not.toHaveBeenCalled();
    await set({ wslOnly: true });
    expect(restart).toHaveBeenCalledTimes(1);
    expect(await engine.env()).toMatchObject({ SKYNET_ENGINE_WSL_DISTRO: "My Distro", SKYNET_ENGINE_WSL_HOME: home });
    expect(await state()).toMatchObject({ running: "My Distro" });
    await set({ distro: "--exec" });
    expect(restart).toHaveBeenCalledTimes(1);
    engine.close();
  });

  it("gives a picked folder its Linux name and keeps where it really is", async () => {
    fakeWsl();
    archive();
    const { engine, stateDir, set } = setup();
    const project = path.join(home, "app");
    fs.mkdirSync(project);
    // Without the WSL mode nothing changes.
    expect(await engine.remember(project)).toBe(project);
    expect(engine.windowsName("/home/u")).toBe("/home/u");
    await set({ wslOnly: true });
    await engine.env();
    expect(await engine.remember(toWslUnc("ubuntu-24.04", project))).toBe(project);
    await expect(engine.remember(`${project}-none`)).rejects.toThrow("does not see");
    const picked = JSON.parse(fs.readFileSync(path.join(stateDir, "picked-folders.json"), "utf8")) as string[];
    expect(picked.slice(1)).toEqual([toWslUnc("Ubuntu-24.04", `${home}/.skynet/engine/scratch`), toWslUnc("Ubuntu-24.04", project)]);
    expect(engine.windowsName("~/app")).toBe(toWslUnc("Ubuntu-24.04", project));
    expect(engine.windowsName("C:\\app")).toBe("C:\\app");
    engine.close();
  });

  it("names a picked program for the engine, and opens nothing to the chats", async () => {
    fakeWsl();
    archive();
    const { engine, stateDir, set } = setup();
    const target = path.join(home, "tool-1.2");
    const link = path.join(home, "tool");
    fs.writeFileSync(target, "");
    fs.symlinkSync(target, link);
    // Without the WSL mode nothing changes.
    expect(await engine.nameFor(link, "engine")).toBe(link);
    await set({ wslOnly: true });
    await engine.env();
    const opened = fs.readFileSync(path.join(stateDir, "picked-folders.json"), "utf8");
    // The link stays: it still works after an update of the program.
    expect(await engine.nameFor(toWslUnc("ubuntu-24.04", link), "engine")).toBe(link);
    await expect(engine.nameFor(`${link}-none`, "engine")).rejects.toThrow("does not see");
    await expect(engine.nameFor(toWslUnc("Other", link), "engine")).rejects.toThrow("does not see");
    fs.writeFileSync(path.join(dir, "no-drives"), "");
    await expect(engine.nameFor("C:\\tools\\x.exe", "engine")).rejects.toThrow("does not see");
    expect(fs.readFileSync(path.join(stateDir, "picked-folders.json"), "utf8")).toBe(opened);
    engine.close();
  });

  it("keeps the Windows name of a path that this computer reads itself", async () => {
    fakeWsl();
    archive();
    const { engine, stateDir, set } = setup();
    const project = path.join(fs.realpathSync(home), "app");
    fs.mkdirSync(project);
    await set({ wslOnly: true });
    await engine.env();
    expect(await engine.nameFor("C:\\tools\\x.exe", "computer")).toBe("C:\\tools\\x.exe");
    expect(await engine.nameFor(null, "engine")).toBeNull();
    expect(await engine.remember(project, "computer")).toBe(project);
    const entries = JSON.parse(fs.readFileSync(path.join(stateDir, "picked-folders.json"), "utf8")) as string[];
    expect(entries.at(-1)).toBe(project);
    engine.close();
  });

  it("gives each variant of the app its own data folder in Linux", async () => {
    fakeWsl();
    archive();
    const places: unknown[] = [];
    for (const variant of [null, "staging", "two"]) {
      const { engine, set } = setup(true, undefined, { variant });
      await set({ wslOnly: true });
      const data = (await engine.env()).SKYNET_ENGINE_WSL_DATA!;
      expect(fs.statSync(`${data}/scratch`).isDirectory()).toBe(true);
      places.push(data);
      engine.close();
    }
    const skynet = path.join(home, ".skynet");
    expect(places).toEqual([`${skynet}/engine`, `${skynet}/engine-staging`, `${skynet}/engine-two`]);
  });

  it("starts also when another program holds the marker of a failed start", async () => {
    fakeWsl();
    archive();
    const { engine, stateDir, set } = setup();
    // A file system never removes a folder as a file, as Windows never removes a held file.
    fs.mkdirSync(path.join(stateDir, WSL_FAILED_FILE), { recursive: true });
    expect(await engine.env()).toEqual({});
    await set({ wslOnly: true });
    expect(await engine.env()).toMatchObject({ SKYNET_ENGINE_WSL_DISTRO: "Ubuntu-24.04" });
    engine.close();
  });

  it("stops its command at a quit, and then starts and says nothing more", async () => {
    fakeWsl();
    archive();
    let quits = false;
    const { engine, tell, set } = setup(true, undefined, { quitting: () => quits });
    await set({ wslOnly: true });
    const slow = path.join(dir, "slow");
    program("flock", `echo $$ >"${slow}"; exec sleep 60`);
    const env = engine.env();
    await vi.waitFor(() => expect(fs.readFileSync(slow, "utf8")).toMatch(/\d+\n/), { timeout: 8_000 });
    const calls = fs.readFileSync(path.join(dir, "calls"), "utf8");
    quits = true;
    killActiveCommands();
    expect(await env).toEqual({});
    expect(tell).not.toHaveBeenCalled();
    expect(fs.readFileSync(path.join(dir, "calls"), "utf8")).toBe(calls);
    quits = false;
    engine.close();
  }, 15_000);

  it("keeps the newest choice when the answers come in another order", async () => {
    fakeWsl();
    archive();
    const answers: Array<(managed: boolean) => void> = [];
    const { engine, state, set } = setup(true, () => new Promise((resolve) => answers.push(resolve)));
    const on = set({ wslOnly: true });
    const off = set({ wslOnly: false });
    await vi.waitFor(() => expect(answers.length).toBeGreaterThan(0));
    const timer = setInterval(() => answers.splice(0).forEach((answer) => answer(false)), 20);
    await Promise.all([on, off]);
    expect(await state()).toMatchObject({ wslOnly: false });
    clearInterval(timer);
    engine.close();
  });

  it("takes nothing from another page", async () => {
    const { engine, set, stateDir } = setup(false);
    expect(await set({ wslOnly: true })).toBeNull();
    expect(fs.existsSync(path.join(stateDir, "wsl-engine.json"))).toBe(false);
    engine.close();
  });

  const policies: Array<[string, () => Promise<boolean>]> = [
    ["a policy", async () => true],
    ["a policy that cannot be read", async () => Promise.reject(new Error("denied"))],
  ];
  it.each(policies)("does not run on a computer with %s", async (_name, managed) => {
    fakeWsl();
    archive();
    const { engine, restart, stateDir, state, set } = setup(true, managed);
    expect(await state()).toMatchObject({ available: false, managed: true });
    expect(await set({ wslOnly: true })).toBeNull();
    expect(fs.existsSync(path.join(stateDir, "wsl-engine.json"))).toBe(false);
    expect(restart).not.toHaveBeenCalled();
    expect(await engine.env()).toEqual({});
    engine.close();
  });

  it.each(policies)("obeys %s that came after the setting, and can go back to Windows", async (_name, managed) => {
    fakeWsl();
    archive();
    let now: () => Promise<boolean> = async () => false;
    const { engine, restart, tell, state, set } = setup(true, () => now());
    await set({ wslOnly: true });
    expect(await engine.env()).toMatchObject({ SKYNET_ENGINE_WSL_DISTRO: "Ubuntu-24.04" });
    now = managed;
    fs.rmSync(path.join(dir, "calls"));
    expect(await engine.env()).toEqual({});
    expect(engine.runtime()).toBeNull();
    expect(tell).toHaveBeenCalledWith("The WSL engine is unavailable", expect.stringContaining("organization"));
    // Nothing ran in Linux.
    expect(fs.existsSync(path.join(dir, "calls"))).toBe(false);
    expect(await set({ distro: "My Distro" })).toBeNull();
    expect(await state()).toMatchObject({ wslOnly: true, distro: null, available: false, running: null });
    restart.mockClear();
    expect(await set({ wslOnly: false })).toMatchObject({ wslOnly: false });
    expect(restart).toHaveBeenCalledTimes(1);
    engine.close();
  });

  it("goes off when the distribution is gone", async () => {
    fakeWsl();
    archive();
    const { engine, tell, state, set } = setup();
    await set({ wslOnly: true, distro: "Debian" });
    expect(await engine.env()).toEqual({});
    expect(tell).toHaveBeenCalledWith("The WSL engine did not start", expect.stringContaining("Debian"));
    expect(await state()).toMatchObject({ wslOnly: false, distro: null });
    engine.close();
  });

  it("uses Windows for this launch when the backend gives up, and keeps the setting", async () => {
    fakeWsl();
    archive();
    const { engine, restart, tell, stateDir, state, set } = setup();
    await set({ wslOnly: true });
    await engine.env();
    restart.mockClear();
    fs.writeFileSync(path.join(stateDir, WSL_FAILED_FILE), "{}");
    await vi.waitFor(() => expect(restart).toHaveBeenCalledTimes(1), { timeout: 8_000 });
    expect(tell).toHaveBeenCalledWith("The WSL engine is still unavailable", expect.any(String));
    expect(await engine.env()).toEqual({});
    expect(await state()).toMatchObject({ wslOnly: true, running: null });
    engine.close();
  }, 15_000);
});
