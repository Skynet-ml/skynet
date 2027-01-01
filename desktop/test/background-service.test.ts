import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { type BackgroundServiceOptions, loginItem, setupBackgroundService } from "../src/main/background-service";

let home: string;
beforeEach(() => void (home = fs.mkdtempSync(path.join(os.tmpdir(), "background-service-"))));
afterEach(() => fs.rmSync(home, { recursive: true, force: true }));

function start(change: Partial<BackgroundServiceOptions> = {}) {
  const handlers = new Map<string, (event: unknown, arg?: unknown) => unknown>();
  const now = { page: true, update: false };
  const restart = vi.fn();
  const agentsDir = path.join(home, "LaunchAgents");
  const options = {
    ipcMain: { handle: (name: string, run: (event: unknown, arg?: unknown) => unknown) => handlers.set(name, run) },
    fromAppPage: () => now.page,
    platform: "darwin",
    packaged: true,
    execPath: "/Applications/Skynet.app/Contents/MacOS/Skynet",
    appId: "com.example.app",
    version: "1.2.3",
    homeDir: home,
    agentsDir,
    windowsUser: "",
    logPath: path.join(home, "background-service.log"),
    updateReady: () => now.update,
    restart,
    log: () => {},
    ...change,
  } as unknown as BackgroundServiceOptions;
  const service = setupBackgroundService(options);
  return {
    now, restart, service, options, agentsDir,
    file: path.join(agentsDir, `${options.appId}.background.plist`),
    state: () => handlers.get("background-service:state")!({}),
    act: (action: unknown) => handlers.get("background-service:act")!({}, action),
  };
}

it("is off until the user turns it on, and off again removes the login item", () => {
  const app = start();
  expect(app.state()).toEqual({ status: "off" });
  expect(app.service.on()).toBe(false);
  expect(fs.existsSync(app.agentsDir)).toBe(false);
  expect(app.act("install")).toEqual({ status: "running", version: "1.2.3", updateReady: false });
  expect(app.service.on()).toBe(true);
  expect(fs.readdirSync(app.agentsDir)).toEqual(["com.example.app.background.plist"]);
  expect(fs.statSync(app.file).mode & 0o777).toBe(0o600);
  // The next start of the app reads the same state.
  expect(start().service.on()).toBe(true);
  expect(app.act("remove")).toEqual({ status: "off" });
  expect(app.service.on()).toBe(false);
  expect(app.act("remove")).toEqual({ status: "off" });
});

it.runIf(process.platform === "darwin")("writes a login item that macOS can read, also for a path with special characters", () => {
  const execPath = "/Applications/A & <B>/Skynet.app/Contents/MacOS/Skynet";
  const file = path.join(home, "item.plist");
  fs.writeFileSync(file, loginItem({ ...start().options, execPath }));
  const item = JSON.parse(execFileSync("/usr/bin/plutil", ["-convert", "json", "-o", "-", file], { encoding: "utf8" })) as unknown;
  expect(item).toEqual({
    Label: "com.example.app.background",
    AssociatedBundleIdentifiers: "com.example.app",
    ProgramArguments: [execPath, "--background-service"],
    WorkingDirectory: home,
    RunAtLoad: true,
    KeepAlive: { SuccessfulExit: false },
    ThrottleInterval: 10,
    ExitTimeOut: 90,
    ProcessType: "Interactive",
    StandardOutPath: path.join(home, "background-service.log"),
    StandardErrorPath: path.join(home, "background-service.log"),
  });
});

it("needs a repair when the app moved, and a quit then stops for real", () => {
  start().act("install");
  const moved = start({ execPath: "/Users/Shared/Skynet.app/Contents/MacOS/Skynet" });
  expect(moved.state()).toEqual({ status: "broken", logPath: moved.options.logPath });
  expect(moved.service.on()).toBe(false);
  expect(moved.act("repair")).toMatchObject({ status: "running" });
  expect(moved.service.on()).toBe(true);
});

it("restarts only while it is on, and says when an update waits", () => {
  const app = start();
  app.act("restart");
  expect(app.restart).not.toHaveBeenCalled();
  app.act("install");
  app.now.update = true;
  expect(app.act("restart")).toMatchObject({ status: "running", updateReady: true });
  expect(app.restart).toHaveBeenCalledOnce();
});

it("keeps the login items of Skynet and Skynet Staging apart", () => {
  const app = start();
  const staging = start({ appId: "com.example.app.staging" });
  app.act("install");
  staging.act("install");
  app.act("remove");
  expect(staging.service.on()).toBe(true);
});

it("answers the app page only, and only known actions", () => {
  const app = start();
  expect(app.act("format-disk")).toBeNull();
  app.now.page = false;
  expect(app.state()).toBeNull();
  expect(app.act("install")).toBeNull();
  expect(fs.existsSync(app.agentsDir)).toBe(false);
});

it.each([
  ["a development copy", { packaged: false }],
  ["another system", { platform: "freebsd" as const }],
  ["a development copy on Windows", { platform: "win32" as const, packaged: false }],
  ["an app that runs from the download", { execPath: "/private/var/folders/x/AppTranslocation/1/d/Skynet.app/Contents/MacOS/Skynet" }],
  ["an app that runs from the disk image", { execPath: "/Volumes/Skynet/Skynet.app/Contents/MacOS/Skynet" }],
])("writes nothing for %s", (_name, change) => {
  const app = start(change);
  expect(app.act("install")).toEqual({ status: "unavailable", reason: "unsupported" });
  expect(app.service.on()).toBe(false);
  expect(fs.existsSync(app.agentsDir)).toBe(false);
});

it("a login item that cannot be read lets the app quit", () => {
  const app = start();
  fs.mkdirSync(app.file, { recursive: true });
  expect(app.service.on()).toBe(false);
  expect(app.state).toThrow();
});
