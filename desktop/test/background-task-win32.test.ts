import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

/** A Task Scheduler in memory. */
const fake = vi.hoisted(() => ({
  tasks: new Map<string, string>(),
  refuses: false,
  damaged: false,
  calls: [] as string[][],
  read: (_file: string) => "",
}));

vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFile: (program: string, args: string[], _options: unknown, done: (err: unknown, stdout: string) => void) => {
    expect(program).toMatch(/\\System32\\schtasks\.exe$/);
    fake.calls.push(args);
    const name = args[args.indexOf("/TN") + 1]!;
    const exit = (code: number, stdout = "") => done(code === 0 ? null : Object.assign(new Error("schtasks"), { code }), stdout);
    if (args[0] === "/Create") {
      if (fake.refuses || fake.damaged) return exit(1);
      fake.tasks.set(name, fake.read(args[args.indexOf("/XML") + 1]!));
      return exit(0);
    }
    if (args[0] === "/Delete") {
      if (fake.refuses) return exit(1);
      if (fake.damaged) return (fake.damaged = false), exit(0);
      return exit(fake.tasks.delete(name) ? 0 : 1);
    }
    const task = fake.tasks.get(name);
    // Windows gives this number with or without its sign.
    if (task === undefined) return exit(args.includes("/HRESULT") ? 0x80070002 | 0 : 1);
    return exit(0, task);
  },
}));

import { type BackgroundServiceOptions, setupBackgroundService } from "../src/main/background-service";

const TASK = "com.example.app.background-DESK-ann";
let home: string;
beforeEach(() => {
  home = fs.mkdtempSync(path.join(os.tmpdir(), "background-task-"));
  Object.assign(fake, { refuses: false, damaged: false, read: (file: string) => fs.readFileSync(file).subarray(2).toString("utf16le") });
  fake.tasks.clear();
  fake.calls.length = 0;
});
afterEach(() => fs.rmSync(home, { recursive: true, force: true }));

function start(change: Partial<BackgroundServiceOptions> = {}) {
  const handlers = new Map<string, (event: unknown, arg?: unknown) => unknown>();
  const restart = vi.fn();
  const service = setupBackgroundService({
    ipcMain: Object.assign(new EventEmitter(), { handle: (name: string, run: (event: unknown, arg?: unknown) => unknown) => handlers.set(name, run) }),
    fromAppPage: () => true,
    platform: "win32",
    packaged: true,
    execPath: "C:\\Programs\\A & B\\Skynet.exe",
    appId: "com.example.app",
    version: "1.2.3",
    homeDir: "C:\\Home",
    agentsDir: home,
    windowsUser: "DESK\\ann",
    logPath: "desktop.log",
    updateReady: () => false,
    restart,
    log: () => {},
    ...change,
  } as unknown as BackgroundServiceOptions);
  return { service, restart, state: async () => handlers.get("background-service:state")!({}), act: async (action: string) => handlers.get("background-service:act")!({}, action) };
}
const RUNNING = { status: "running", version: "1.2.3", updateReady: false };
const BROKEN = { status: "broken", logPath: "desktop.log" };

it("gives Windows a task for this user, and off takes it away", async () => {
  const app = start();
  expect(await app.state()).toEqual({ status: "off" });
  expect(fake.calls).toEqual([]);
  expect(await app.act("install")).toEqual(RUNNING);
  expect(app.service.on()).toBe(true);
  const task = fake.tasks.get(TASK)!;
  expect(task).toContain("<Command>C:\\Programs\\A &amp; B\\Skynet.exe</Command>");
  expect(task).toContain("<Arguments>--background-service</Arguments>");
  expect(task).toContain("<UserId>DESK\\ann</UserId>");
  expect(task).toContain("<RunLevel>LeastPrivilege</RunLevel>");
  // A start now would be a second copy beside this one.
  expect(fake.calls.some(([verb]) => verb === "/Run")).toBe(false);
  await app.act("restart");
  expect(app.restart).toHaveBeenCalledOnce();
  expect(await app.act("remove")).toEqual({ status: "off" });
  expect(fake.tasks.size).toBe(0);
  expect(app.service.on()).toBe(false);
});

it("needs a repair when the task is gone, off or of another place", async () => {
  const app = start();
  await app.act("install");
  const task = fake.tasks.get(TASK)!;
  fake.tasks.set(TASK, task.replace("  </Settings>", "    <Enabled>false</Enabled>\n  </Settings>"));
  expect(await app.state()).toEqual(BROKEN);
  fake.tasks.clear();
  expect(await app.state()).toEqual(BROKEN);
  expect(await app.act("repair")).toEqual(RUNNING);
  expect(await start({ execPath: "D:\\Skynet.exe" }).state()).toEqual(BROKEN);
});

it("says so when Windows refuses the task, and replaces a damaged one", async () => {
  const app = start();
  fake.refuses = true;
  expect(await app.act("install")).toEqual(BROKEN);
  fake.refuses = false;
  fake.damaged = true;
  expect(await app.act("repair")).toEqual(RUNNING);
  fake.refuses = true;
  await expect(app.act("remove")).rejects.toThrow("did not remove");
  expect(await app.state()).toEqual(RUNNING);
});

it("turns off also when the user already deleted the task", async () => {
  const app = start();
  await app.act("install");
  fake.tasks.clear();
  expect(await app.act("remove")).toEqual({ status: "off" });
});
