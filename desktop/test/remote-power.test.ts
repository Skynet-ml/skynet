import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type { IpcMainInvokeEvent } from "electron";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { endTurnsWithPage, handlePowerIpc, KeepAwake, loginStart, RemoteTurns } from "../src/main/remote-power";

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

const GRACE = 60_000;
/** The space between two turns is over. */
const graceEnds = () => vi.advanceTimersByTime(GRACE);

describe("KeepAwake", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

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
    graceEnds();
    expect(locks.size).toBe(0);
    expect(blocker.stop).toHaveBeenCalledOnce();
  });

  it("holds the same lock over the space between two turns, and each end gets a full minute", () => {
    const awake = awakeOn();
    awake.turn("a", true);
    awake.turn("a", false);
    vi.advanceTimersByTime(GRACE - 1);
    expect(locks.size).toBe(1);
    // A queued message starts the next turn.
    awake.turn("a", true);
    vi.advanceTimersByTime(10 * GRACE);
    expect(locks.size).toBe(1);
    awake.turn("a", false);
    vi.advanceTimersByTime(GRACE - 1);
    // A second report of the end does not start the minute again.
    awake.turn("a", false);
    expect(locks.size).toBe(1);
    vi.advanceTimersByTime(1);
    expect(locks.size).toBe(0);
    expect(blocker.start).toHaveBeenCalledOnce();
  });

  it("takes no lock for the end of a turn", () => {
    awakeOn().turn("a", false);
    graceEnds();
    expect(blocker.start).not.toHaveBeenCalled();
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
    expect(() => awake.setEnabled(true)).toThrow();
    expect(awake.enabled).toBe(false);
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
    graceEnds();
    expect(locks.size).toBe(1);
    listeners.get(event)?.(...args);
    graceEnds();
    expect(locks.size).toBe(0);
  });
});

describe("RemoteTurns", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  const setup = (first: unknown) => {
    const awake = awakeOn();
    const backend = { answer: first };
    const read = vi.fn(async () => {
      if (backend.answer instanceof Error) throw backend.answer;
      return backend.answer as { enabled: boolean } | null;
    });
    return { awake, backend, read, turns: new RemoteTurns(read, awake) };
  };
  const running = { enabled: true, turn_running: true };
  const quiet = { enabled: true, turn_running: false };
  const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

  it("holds the lock for a turn that no window follows, and asks again each 15 seconds", async () => {
    const { turns, backend, read } = setup(running);
    turns.poke();
    await wait(0);
    expect(locks.size).toBe(1);
    await wait(14_000);
    expect(read).toHaveBeenCalledOnce();
    backend.answer = quiet;
    await wait(1_000);
    expect(read).toHaveBeenCalledTimes(2);
    await wait(GRACE - 1);
    expect(locks.size).toBe(1);
    await wait(1);
    expect(locks.size).toBe(0);
  });

  it("holds the lock until neither the window nor the backend says that a turn runs", async () => {
    const { turns, awake, backend } = setup(running);
    turns.poke();
    await wait(0);
    awake.turn("a", true);
    backend.answer = quiet;
    await wait(15_000 + GRACE);
    expect(locks.size).toBe(1);
    backend.answer = running;
    await wait(15_000);
    awake.turn("a", false);
    // The page reloads, and the turn of the phone goes on.
    awake.endAll();
    await wait(GRACE);
    expect(locks.size).toBe(1);
    backend.answer = quiet;
    await wait(15_000 + GRACE);
    expect(locks.size).toBe(0);
    expect(blocker.start).toHaveBeenCalledOnce();
  });

  it("ends the lock when the backend gives no answer for a minute, and takes it again after an answer", async () => {
    const { turns, awake, backend } = setup(running);
    turns.poke();
    await wait(0);
    awake.turn("a", true);
    backend.answer = new Error("no answer");
    await wait(59_000);
    expect(locks.size).toBe(1);
    await wait(1_000);
    expect(locks.size).toBe(0);
    backend.answer = running;
    await wait(15_000);
    expect(locks.size).toBe(1);
  });

  it.each([
    ["phone control is off", { enabled: false, turn_running: true }],
    ["the backend does not know the field", { enabled: true }],
    ["the backend has no phone control", {}],
    ["the backend does not run", null],
  ])("asks one time and changes nothing while %s", async (_name, answer) => {
    const { turns, awake, read } = setup(answer);
    awake.turn("a", true);
    turns.poke();
    await wait(200_000);
    expect(read).toHaveBeenCalledOnce();
    expect(locks.size).toBe(1);
    awake.turn("a", false);
    await wait(GRACE);
    expect(locks.size).toBe(0);
  });

  it("asks nothing while the setting is off, and stops when it goes off", async () => {
    const { turns, awake, read } = setup(running);
    turns.poke();
    await wait(0);
    awake.setEnabled(false);
    turns.poke();
    await wait(200_000);
    expect(read).toHaveBeenCalledOnce();
    expect(locks.size).toBe(0);
  });

  it("asks at once after a wake, and an answer from before it does not count", async () => {
    const answers: ((value: { enabled: boolean; turn_running: boolean }) => void)[] = [];
    const turns = new RemoteTurns(() => new Promise((resolve) => answers.push(resolve)), awakeOn());
    turns.poke();
    turns.poke();
    expect(answers).toHaveLength(2);
    answers[1](quiet);
    answers[0](running);
    await wait(0);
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
    const poke = vi.fn();
    handlePowerIpc({ handle: (name, run) => void handlers.set(name, run) }, (event) => event === trusted, awake, { poke }, app, "darwin");
    return { awake, poke, call: (name: string, args: unknown[], event = trusted) => handlers.get(name)?.(event, ...args) };
  };

  it("answers with the state that the system reports after a change", () => {
    const app = item({ status: "requires-approval" });
    const { call, poke } = setup(app);
    expect(call("remote:start-at-login", [true])).toEqual({ keepAwake: false, login: { supported: true, on: false, blocked: true } });
    expect(app.setLoginItemSettings).toHaveBeenCalledWith({ openAtLogin: true });
    expect(poke).not.toHaveBeenCalled();
    expect(call("remote:keep-awake", [true])).toMatchObject({ keepAwake: true });
    expect(poke).toHaveBeenCalledOnce();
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
    // A cloud chat works on the server, so this computer can sleep.
    call("remote:turn", ["hosted:a", true]);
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
