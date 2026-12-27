import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type { IpcMainInvokeEvent } from "electron";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { endTurnsWithPage, handlePowerIpc, KeepAwake, loginStart } from "../src/main/remote-power";

let dir: string;
let file: string;
const locks = new Set<number>();
let next = 0;
const blocker = {
  start: vi.fn((_type: string) => {
    locks.add(++next);
    return next;
  }),
  stop: vi.fn((id: number) => locks.delete(id)),
};

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-power-"));
  file = path.join(dir, "remote-power.json");
  locks.clear();
  vi.clearAllMocks();
});
afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

const awakeOn = () => {
  const awake = new KeepAwake(blocker, file);
  awake.setEnabled(true);
  return awake;
};

describe("KeepAwake", () => {
  it("is off by default, and keeps the wish of the person", () => {
    expect(new KeepAwake(blocker, file).enabled).toBe(false);
    awakeOn();
    expect(new KeepAwake(blocker, file).enabled).toBe(true);
    fs.writeFileSync(file, "{");
    expect(new KeepAwake(blocker, file).enabled).toBe(false);
  });

  it("holds one lock from the first turn to the end of the last one", () => {
    const awake = awakeOn();
    expect(locks.size).toBe(0);
    awake.turn("a", true);
    awake.turn("a", true);
    awake.turn("b", true);
    expect(blocker.start.mock.calls).toEqual([["prevent-app-suspension"]]);
    awake.turn("a", false);
    expect(locks.size).toBe(1);
    // A failed or stopped turn reports its end in the same way, and can report it two times.
    awake.turn("b", false);
    awake.turn("b", false);
    expect(locks.size).toBe(0);
    expect(blocker.stop).toHaveBeenCalledOnce();
  });

  it("holds no lock while the setting is off, and follows a change of it during a turn", () => {
    const awake = new KeepAwake(blocker, file);
    awake.turn("a", true);
    expect(locks.size).toBe(0);
    awake.setEnabled(true);
    expect(locks.size).toBe(1);
    awake.setEnabled(false);
    expect(locks.size).toBe(0);
  });

  it("lets the computer sleep also when the disk refuses the setting", () => {
    const awake = awakeOn();
    awake.turn("a", true);
    fs.rmSync(dir, { recursive: true });
    expect(() => awake.setEnabled(false)).toThrow();
    expect(locks.size).toBe(0);
  });

  it.each([
    ["render-process-gone", []],
    ["destroyed", []],
    ["did-navigate", []],
    ["did-fail-load", [{}, -105, "", "", true]],
  ] as const)("ends with the page: %s", (event, args) => {
    const listeners = new Map<string, (...args: unknown[]) => void>();
    const awake = awakeOn();
    endTurnsWithPage({ on: (name: string, run: (...args: unknown[]) => void) => listeners.set(name, run) } as never, awake);
    awake.turn("a", true);
    // A cancelled load and a load in a frame leave the page where it is.
    listeners.get("did-fail-load")?.({}, -3, "", "", true);
    listeners.get("did-fail-load")?.({}, -105, "", "", false);
    expect(locks.size).toBe(1);
    listeners.get(event)?.(...args);
    expect(locks.size).toBe(0);
  });
});

/** The answer of the system, which the person can change outside the app. */
const item = (values: object) => ({ isPackaged: true, getLoginItemSettings: () => values as Electron.LoginItemSettings, setLoginItemSettings: vi.fn() });

describe("loginStart", () => {
  it("shows the state of macOS", () => {
    const state = (status: string) => loginStart(item({ status, openAtLogin: true }), "darwin");
    expect(state("enabled")).toEqual({ supported: true, on: true, blocked: false });
    expect(state("requires-approval")).toEqual({ supported: true, on: false, blocked: true });
    expect(state("not-registered")).toEqual({ supported: true, on: false, blocked: false });
  });

  it("shows on Windows that the Task Manager turned the entry off", () => {
    const state = (openAtLogin: boolean, executableWillLaunchAtLogin: boolean) =>
      loginStart(item({ openAtLogin, executableWillLaunchAtLogin }), "win32");
    expect(state(true, true)).toEqual({ supported: true, on: true, blocked: false });
    expect(state(true, false)).toEqual({ supported: true, on: false, blocked: true });
    expect(state(false, false)).toEqual({ supported: true, on: false, blocked: false });
  });
});

describe("handlePowerIpc", () => {
  const setup = (app: ReturnType<typeof item>) => {
    const handlers = new Map<string, (event: IpcMainInvokeEvent, ...args: unknown[]) => unknown>();
    const awake = new KeepAwake(blocker, file);
    const trusted = {} as IpcMainInvokeEvent;
    handlePowerIpc({ handle: (name, run) => void handlers.set(name, run) }, (event) => event === trusted, awake, app, "darwin");
    return { awake, call: (name: string, args: unknown[], event = trusted) => handlers.get(name)?.(event, ...args) };
  };

  it("answers with the state that the system reports after a change", () => {
    const app = item({ status: "requires-approval" });
    const { call } = setup(app);
    expect(call("remote:start-at-login", [true])).toEqual({ keepAwake: false, login: { supported: true, on: false, blocked: true } });
    expect(app.setLoginItemSettings).toHaveBeenCalledWith({ openAtLogin: true });
    expect(call("remote:keep-awake", [true])).toMatchObject({ keepAwake: true });
  });

  it("refuses another sender and a value of another type", () => {
    const app = item({ status: "enabled" });
    const { call, awake } = setup(app);
    const other = {} as IpcMainInvokeEvent;
    for (const name of ["remote:power", "remote:keep-awake", "remote:start-at-login"]) expect(call(name, [true], other)).toBeNull();
    for (const name of ["remote:keep-awake", "remote:start-at-login"]) expect(call(name, ["yes"])).toBeNull();
    awake.setEnabled(true);
    call("remote:turn", ["a", true], other);
    call("remote:turn", [1, true]);
    expect(locks.size).toBe(0);
    call("remote:turn", ["a", true]);
    expect(locks.size).toBe(1);
    expect(app.setLoginItemSettings).not.toHaveBeenCalled();
  });

  it("registers nothing at login in a development run", () => {
    const app = { ...item({}), isPackaged: false };
    const { call } = setup(app);
    expect(call("remote:start-at-login", [true])).toMatchObject({ login: { supported: false, on: false } });
    expect(app.setLoginItemSettings).not.toHaveBeenCalled();
  });
});
