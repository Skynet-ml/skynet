import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { realWindows } from "../src/main/capture-windows";
import { acceleratorOf, BOTH_SHIFTS, type CaptureDeps, type CaptureShot, parseSettings, ScreenCapture, windowNumber } from "../src/main/screen-capture";

const tree = { imageSize: { width: 80, height: 60 }, truncated: false, root: { role: "window", name: "Plan", children: [] } };

let stateDir: string;
beforeEach(() => {
  stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-capture-test-"));
});
afterEach(() => fs.rmSync(stateDir, { recursive: true, force: true }));

function setup(over: Partial<CaptureDeps> = {}) {
  const shots: CaptureShot[] = [];
  const keys = new Map<string, () => void>();
  const clock = { now: 10_000 };
  const shifts = { press: () => {}, lose: () => {}, stop: vi.fn() };
  const deps: CaptureDeps = {
    stateDir,
    granted: () => true,
    allowedAfterRestart: async () => false,
    listWindows: async () => ({
      front: 20,
      windows: [
        { id: 5, pid: 10, app: "Skynet", title: "Chat" },
        { id: 7, pid: 20, app: "Notes", title: "Plan" },
      ],
    }),
    previews: async () => [
      { id: "window:5:0", name: "Chat", preview: "data:a" },
      { id: "window:7:0", name: "Plan", preview: "data:b" },
    ],
    ownWindow: () => "window:5:0",
    captureWindow: vi.fn(async (id: number) => Buffer.from(`window ${id}`)),
    captureArea: vi.fn(async () => Buffer.from("area")),
    readText: vi.fn(async () => ({ text: "Buy milk", truncated: false, tree })),
    show: vi.fn(async () => true),
    fit: (png) => ({ bytes: png, type: "png", width: 80, height: 60 }),
    register: (accelerator, run) => {
      if (accelerator === "Control+Alt+T") return false;
      keys.set(accelerator, run);
      return true;
    },
    unregister: (accelerator) => void keys.delete(accelerator),
    watchBothShifts: vi.fn(async (run, lost) => {
      shifts.press = run;
      shifts.lose = lost;
      return shifts.stop;
    }),
    deliver: (shot) => void shots.push(shot),
    log: () => {},
    now: () => clock.now,
    ...over,
  };
  return { capture: new ScreenCapture(deps), deps, shots, keys, clock, shifts };
}

const text = (shot: CaptureShot) => (shot.status === "taken" ? Buffer.from(shot.bytes).toString() : shot.status);

describe("shortcuts", () => {
  it("names the keys for Electron", () => {
    expect(acceleratorOf("Alt+Shift+KeyS")).toBe("Alt+Shift+S");
    expect(acceleratorOf("Meta+Digit4")).toBe("Meta+4");
    expect(acceleratorOf("Control+F5")).toBe("Control+F5");
  });
  it.each(["KeyS", "Shift+KeyS", "Alt+Alt+KeyS", "Alt+constructor", "Alt+", "Hyper+KeyS", ""])("refuses %j", (shortcut) => {
    expect(acceleratorOf(shortcut)).toBeNull();
  });
  it("keeps only valid settings", () => {
    expect(parseSettings({ enabled: "yes", shortcut: "KeyS", sound: "horn", other: 1 })).toEqual({});
    expect(parseSettings({ enabled: true, shortcut: BOTH_SHIFTS, sound: "click" })).toEqual({ enabled: true, shortcut: BOTH_SHIFTS, sound: "click" });
  });
  it("is off until the user turns it on", async () => {
    const { capture, deps } = setup();
    await capture.listen(true);
    expect(capture.current()).toEqual({ enabled: false, shortcut: BOTH_SHIFTS, sound: "whoosh", flash: true, fly: true, text: true });
    expect(deps.watchBothShifts).not.toHaveBeenCalled();
  });
  it("takes the window in front, and saves the choice", async () => {
    const { capture, shots, shifts } = setup();
    await capture.listen(true);
    expect(await capture.save({ enabled: true })).toMatchObject({ ok: true });
    shifts.press();
    await vi.waitFor(() => expect(shots.map(text)).toEqual(["window 7"]));
    expect(setup().capture.current().enabled).toBe(true);
  });
  it("takes one picture for a held key", async () => {
    const { capture, shots, keys, clock } = setup();
    await capture.listen(true);
    await capture.save({ enabled: true, shortcut: "Alt+Shift+KeyS" });
    const press = keys.get("Alt+Shift+S")!;
    press();
    press();
    await vi.waitFor(() => expect(shots).toHaveLength(1));
    clock.now += 500;
    press();
    clock.now += 2_000;
    press();
    await vi.waitFor(() => expect(shots).toHaveLength(2));
  });
  it("keeps the old shortcut when another app holds the new one", async () => {
    const { capture, keys } = setup();
    await capture.listen(true);
    await capture.save({ enabled: true, shortcut: "Alt+Shift+KeyS" });
    expect(await capture.save({ shortcut: "Control+Alt+KeyT" })).toMatchObject({ ok: false, settings: { enabled: true, shortcut: "Alt+Shift+KeyS", sound: "whoosh" } });
    expect([...keys.keys()]).toEqual(["Alt+Shift+S"]);
    expect(setup().capture.current().shortcut).toBe("Alt+Shift+KeyS");
  });
  it("holds no keys while the web app is not there", async () => {
    const { capture, keys } = setup();
    await capture.save({ enabled: true, shortcut: "Alt+Shift+KeyS" });
    expect(keys.size).toBe(0);
    await capture.listen(true);
    expect(keys.size).toBe(1);
    await capture.listen(false);
    expect(keys.size).toBe(0);
  });
  it("tells the web app when the keys stop working", async () => {
    const { capture, shots, shifts } = setup();
    await capture.listen(true);
    await capture.save({ enabled: true });
    shifts.lose();
    expect(shots).toEqual([{ status: "shortcut-failed" }]);
  });
});

describe("permission", () => {
  it.each([
    [false, "no-permission"],
    [true, "needs-restart"],
  ] as const)("captures nothing without it (allowed after a restart: %s)", async (after, status) => {
    const { capture, deps, shots, shifts } = setup({ granted: () => false, allowedAfterRestart: async () => after });
    expect(await capture.take({ kind: "area" })).toEqual({ status });
    expect(await capture.take({ kind: "window", id: "window:7:0" })).toEqual({ status });
    await capture.listen(true);
    await capture.save({ enabled: true });
    shifts.press();
    await vi.waitFor(() => expect(shots).toEqual([{ status }]));
    expect(deps.captureArea).not.toHaveBeenCalled();
    expect(deps.captureWindow).not.toHaveBeenCalled();
  });
});

describe("captures", () => {
  it("lists the windows of other apps by app and title", async () => {
    expect(await setup().capture.windows()).toEqual([{ id: "window:7:0", app: "Notes", title: "Plan", preview: "data:b" }]);
  });
  it("still lists windows when macOS gives no names", async () => {
    const { capture } = setup({ listWindows: async () => Promise.reject(new Error("no")) });
    expect(await capture.windows()).toEqual([{ id: "window:7:0", app: "Plan", title: "", preview: "data:b" }]);
  });
  it("drops the helper windows of an app", () => {
    const windows = [
      { id: 1, pid: 1, app: "A", title: "Page" },
      { id: 2, pid: 1, app: "A", title: "" },
      { id: 3, pid: 2, app: "B", title: "" },
    ];
    expect(realWindows({ front: 1, windows }).windows.map(({ id }) => id)).toEqual([1, 3]);
  });
  it("takes a window or an area", async () => {
    const { capture } = setup();
    expect(text(await capture.take({ kind: "window", id: "window:7:0" }))).toBe("window 7");
    expect(text(await capture.take({ kind: "area" }))).toBe("area");
  });
  it.each(["screen:1:0", "window:-1:0", "window:7:0;rm", 7, null])("refuses the window id %j", async (id) => {
    const { capture, deps } = setup();
    expect(windowNumber(id)).toBeNull();
    expect(await capture.take({ kind: "window", id })).toEqual({ status: "failed" });
    expect(deps.captureWindow).not.toHaveBeenCalled();
  });
  it("tells a cancel from a failure", async () => {
    expect(await setup({ captureArea: async () => null }).capture.take({ kind: "area" })).toEqual({ status: "cancelled" });
    expect(await setup({ fit: () => null }).capture.take({ kind: "area" })).toEqual({ status: "failed" });
    expect(await setup({ captureWindow: async () => Promise.reject(new Error("gone")) }).capture.take({ kind: "window", id: "window:7:0" })).toEqual({ status: "failed" });
  });
  it("tells which window it took, and what the window says", async () => {
    const { capture, shots, shifts, deps } = setup();
    const source = { app: "Notes", title: "Plan", capturedAt: "1970-01-01T00:00:10.000Z", text: { text: "Buy milk", truncated: false }, tree };
    expect(await capture.take({ kind: "window", id: "window:7:0" })).toMatchObject({ source });
    // The places of the elements are for the picture as it goes to the chat.
    expect(deps.readText).toHaveBeenCalledWith(expect.objectContaining({ id: 7 }), expect.objectContaining({ width: 80, height: 60 }));
    expect(deps.show).not.toHaveBeenCalled();
    expect(await capture.take({ kind: "area" })).not.toHaveProperty("source");
    await capture.listen(true);
    await capture.save({ enabled: true });
    shifts.press();
    await vi.waitFor(() => expect(shots).toEqual([expect.objectContaining({ source, flies: true })]));
    expect(deps.show).toHaveBeenCalledWith(expect.objectContaining({ id: 7 }), expect.anything(), { flash: true, fly: true });
  });
  it("reads and shows nothing that the user turned off", async () => {
    const { capture, shots, shifts, deps } = setup();
    await capture.listen(true);
    await capture.save({ enabled: true, text: false, flash: false, fly: false });
    shifts.press();
    await vi.waitFor(() => expect(shots).toHaveLength(1));
    expect(shots[0]).toMatchObject({ source: { app: "Notes" } });
    expect(shots[0]).not.toHaveProperty("flies");
    expect(deps.readText).not.toHaveBeenCalled();
    expect(deps.show).not.toHaveBeenCalled();
  });
  it("keeps the picture when the text and the flight fail", async () => {
    const no = async () => Promise.reject(new Error("no"));
    const { capture, shots, shifts } = setup({ readText: no, show: no });
    await capture.listen(true);
    await capture.save({ enabled: true });
    shifts.press();
    await vi.waitFor(() => expect(shots.map(text)).toEqual(["window 7"]));
    expect(shots[0]).not.toHaveProperty("flies");
    expect((shots[0] as { source: object }).source).not.toHaveProperty("text");
  });
  it("takes one picture at a time", async () => {
    let finish = (_png: Buffer) => {};
    const { capture } = setup({ captureArea: () => new Promise((resolve) => (finish = resolve)) });
    const first = capture.take({ kind: "area" });
    await Promise.resolve();
    expect(await capture.take({ kind: "area" })).toEqual({ status: "cancelled" });
    finish(Buffer.from("x"));
    expect(text(await first)).toBe("x");
  });
});
