import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({
  handlers: new Map<string, (event: unknown, raw?: unknown) => unknown>(),
  granted: false,
  sources: vi.fn(async (_options: unknown): Promise<unknown[]> => []),
  register: vi.fn((_accelerator: string, _run: () => void) => true),
  unregister: vi.fn(),
  open: vi.fn(async () => {}),
  restart: vi.fn(),
  beforeQuit: vi.fn(),
  size: { width: 100, height: 50 },
  resize: vi.fn(),
  captureWindow: vi.fn(async () => Buffer.from("png")),
  textAllowed: vi.fn((_ask: boolean) => false),
  readText: vi.fn(async () => ({ text: "Buy milk", truncated: false })),
  reducedMotion: false,
  overlays: [] as Array<{ options: Record<string, unknown>; urls: string[]; ran: string[]; gone: boolean }>,
}));

vi.mock("electron", () => ({
  BrowserWindow: class {
    record;
    webContents;
    constructor(options: Record<string, unknown>) {
      const record = { options, urls: [] as string[], ran: [] as string[], gone: false };
      this.record = record;
      this.webContents = { executeJavaScript: async (code: string) => void record.ran.push(code) };
      fake.overlays.push(record);
    }
    loadURL = async (url: string) => void this.record.urls.push(url);
    isDestroyed = () => this.record.gone;
    destroy = () => void (this.record.gone = true);
    showInactive = () => {};
    setAlwaysOnTop = () => {};
    setIgnoreMouseEvents = () => {};
  },
  screen: { getAllDisplays: () => [{ bounds: { x: 0, y: 0, width: 1000, height: 800 } }, { bounds: { x: 1000, y: 0, width: 1000, height: 800 } }] },
  app: { on: fake.beforeQuit, focus: vi.fn() },
  desktopCapturer: { getSources: fake.sources },
  globalShortcut: { register: fake.register, unregister: fake.unregister },
  ipcMain: { handle: (channel: string, run: (event: unknown, raw?: unknown) => unknown) => fake.handlers.set(channel, run) },
  nativeImage: {
    createFromBuffer: () => ({
      isEmpty: () => false,
      getSize: () => fake.size,
      toJPEG: (quality: number) => Buffer.alloc(quality > 80 ? 4 * 1024 * 1024 : 10),
      resize: (size: unknown) => {
        fake.resize(size);
        return { toPNG: () => Buffer.from("small"), getSize: () => size };
      },
    }),
  },
  shell: { openExternal: fake.open },
  systemPreferences: { getMediaAccessStatus: () => (fake.granted ? "granted" : "denied"),
    isTrustedAccessibilityClient: fake.textAllowed,
    getAnimationSettings: () => ({ prefersReducedMotion: fake.reducedMotion }),
  },
}));
// The real module starts macOS programs.
vi.mock("../src/main/capture-windows", () => ({
  allowedAfterRestart: async () => false,
  captureArea: async () => null,
  captureWindow: fake.captureWindow,
  listScreenWindows: async () => ({ front: 20, windows: [{ id: 7, pid: 20, app: "Notes", title: "Plan", bounds: { x: 100, y: 100, width: 400, height: 200 } }] }),
  watchBothShifts: async () => () => {},
}));

// The Windows parts have their own test.
vi.mock("../src/main/capture-windows-win32", () => ({}));
vi.mock("../src/main/window-text", () => ({ readWindowText: fake.readText }));

import { crossedDisplays, flightMs } from "../src/main/capture-transition";
import { setupScreenCapture } from "../src/main/screen-capture-electron";

let stateDir: string;
const page = Object.assign(new EventEmitter(), { send: vi.fn(), getZoomFactor: () => 2 });
const win = Object.assign(new EventEmitter(), { webContents: page, isDestroyed: () => false, isMinimized: () => false, show: vi.fn(), getMediaSourceId: () => "window:1:0", getBounds: () => ({ x: 1100, y: 100, width: 800, height: 600 }), getContentBounds: () => ({ x: 1100, y: 130, width: 800, height: 570 }) });
const call = async (channel: string, raw?: unknown, from: unknown = "app") => fake.handlers.get(channel)!(from, raw);

beforeEach(() => {
  vi.clearAllMocks();
  page.removeAllListeners();
  win.removeAllListeners();
  fake.granted = false;
  fake.reducedMotion = false;
  fake.overlays.length = 0;
  fake.size = { width: 100, height: 50 };
  stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-capture-test-"));
  setupScreenCapture({ appWindow: () => win as never, fromAppPage: (event) => (event as unknown) === "app", stateDir, log: () => {}, linuxApp: { id: "skynet", resources: "/app", dataHome: "/data" }, restart: fake.restart });
});
afterEach(() => fs.rmSync(stateDir, { recursive: true, force: true }));

it("refuses every call from another page", async () => {
  fake.granted = true;
  expect(fake.handlers.size).toBe(10);
  for (const channel of fake.handlers.keys()) await expect(call(channel, { kind: "area" }, "other")).rejects.toThrow("not allowed");
  expect(fake.sources).not.toHaveBeenCalled();
  expect(fake.restart).not.toHaveBeenCalled();
});

it("does not touch the capture API without the permission", async () => {
  expect(await call("capture:state")).toMatchObject({ permission: "no-permission" });
  expect(await call("capture:windows")).toEqual({ status: "no-permission" });
  expect(await call("capture:take", { kind: "window", id: "window:7:0" })).toEqual({ status: "no-permission" });
  expect(fake.sources).not.toHaveBeenCalled();
});

it("opens the macOS setting only on request", async () => {
  await call("capture:open-permission");
  expect(fake.open).toHaveBeenCalledWith("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture");
});

it("makes a large picture smaller and keeps its shape", async () => {
  fake.granted = true;
  fake.size = { width: 5120, height: 1440 };
  const shot = (await call("capture:take", { kind: "window", id: "window:7:0" })) as { bytes: Uint8Array };
  expect(fake.resize).toHaveBeenCalledWith(expect.objectContaining({ width: 2560, height: 720 }));
  expect(Buffer.from(shot.bytes).toString()).toBe("small");
});

it("sends a JPEG when the PNG is larger than a chat message takes", async () => {
  fake.granted = true;
  fake.size = { width: 100, height: 50 };
  fake.captureWindow.mockResolvedValueOnce(Buffer.alloc(4 * 1024 * 1024));
  const shot = await call("capture:take", { kind: "window", id: "window:7:0" });
  expect(shot).toMatchObject({ status: "taken", type: "image/jpeg", name: expect.stringMatching(/\.jpg$/) });
  expect((shot as { bytes: Uint8Array }).bytes).toHaveLength(10);
});

it("shows the app with the shortcut's picture, and drops the keys when the page leaves", async () => {
  fake.granted = true;
  await call("capture:listen", true);
  await call("capture:save", { enabled: true, shortcut: "Alt+Shift+KeyS" });
  fake.register.mock.calls[0]![1]();
  await vi.waitFor(() => expect(page.send).toHaveBeenCalledWith("capture:shot", expect.objectContaining({ status: "taken" })));
  expect(win.show).toHaveBeenCalled();
  page.emit("did-start-navigation", { isMainFrame: true, isSameDocument: true });
  await new Promise((resolve) => setImmediate(resolve));
  expect(fake.unregister).not.toHaveBeenCalled();
  page.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
  await vi.waitFor(() => expect(fake.unregister).toHaveBeenCalledWith("Alt+Shift+S"));
});

/** Press the shortcut and wait for its picture. */
async function press() {
  fake.granted = true;
  await call("capture:listen", true);
  await call("capture:save", { enabled: true, shortcut: "Alt+Shift+KeyS" });
  fake.register.mock.calls[0]![1]();
  await vi.waitFor(() => expect(page.send).toHaveBeenCalled());
  return page.send.mock.calls[0]![1] as { flies?: boolean; source?: { text?: unknown } };
}

it("holds the picture over its window, and moves it to the message box", async () => {
  expect(await press()).toMatchObject({ flies: true, source: { app: "Notes", title: "Plan" } });
  // The window is on the first display and the app on the second.
  expect(fake.overlays).toHaveLength(2);
  expect(fake.overlays[0]!.options).toMatchObject({ focusable: false, transparent: true });
  expect(fake.overlays.map(({ gone }) => gone)).toEqual([false, false]);
  await call("capture:land", { x: 10, y: 20, width: 30, height: 40 });
  // The page is at 200%, and starts 100 points into the second display.
  expect(fake.overlays[1]!.ran.at(-1)).toContain('fly({"x":120,"y":170,"width":60,"height":80}');
  expect(fake.overlays.map(({ gone }) => gone)).toEqual([true, true]);
});

it("gives the page its picture after the load, because Chromium refuses a page address above 2 MB", async () => {
  await press();
  for (const { urls, ran } of fake.overlays) {
    expect(urls).toHaveLength(1);
    expect(urls[0]).not.toContain(encodeURIComponent("data:image"));
    expect(ran[0]).toMatch(/^show\("data:image/);
  }
});

it.each([null, { x: "1", y: 0, width: 1, height: 1 }, { x: 0, y: 0, width: 0, height: 9 }])("takes the picture away for the place %j", async (place) => {
  await press();
  await call("capture:land", place);
  expect(fake.overlays.every(({ gone, ran }) => gone && !ran.some((code) => code.startsWith("fly")))).toBe(true);
});

it("moves nothing when the user asked macOS for less motion", async () => {
  fake.reducedMotion = true;
  expect(await press()).not.toHaveProperty("flies");
  expect(fake.overlays).toHaveLength(0);
});

it("reads the text only with the permission, and asks only on request", async () => {
  expect((await press()).source).not.toHaveProperty("text");
  expect(fake.readText).not.toHaveBeenCalled();
  expect(fake.textAllowed).not.toHaveBeenCalledWith(true);
  expect(await call("capture:state")).toMatchObject({ textAllowed: false });
  await call("capture:open-text-permission");
  expect(fake.textAllowed).toHaveBeenCalledWith(true);
  expect(fake.open).toHaveBeenCalledWith("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility");
  fake.textAllowed.mockReturnValue(true);
  expect(await call("capture:take", { kind: "window", id: "window:7:0" })).toMatchObject({ source: { text: { text: "Buy milk", truncated: false } } });
  expect(fake.readText).toHaveBeenCalledWith(20, "Plan", { bounds: { x: 100, y: 100, width: 400, height: 200 }, imageSize: { width: 100, height: 50 } });
  fake.textAllowed.mockReturnValue(false);
});

it("gives a longer way more time, within limits", () => {
  const at = (x: number) => ({ x, y: 0, width: 10, height: 10 });
  expect(flightMs(at(0), at(0))).toBe(280);
  expect(flightMs(at(0), at(1000))).toBeGreaterThan(flightMs(at(0), at(100)));
  expect(flightMs(at(0), at(100_000))).toBe(680);
  const displays = [0, 1000, 2000].map((x) => ({ x, y: 0, width: 1000, height: 800 }));
  expect(crossedDisplays(displays, at(0), at(1500))).toHaveLength(2);
});

it("holds the shortcut again when the window comes back after a quit into the background", async () => {
  fake.granted = true;
  await call("capture:save", { enabled: true, shortcut: "Alt+Shift+KeyS" });
  await call("capture:listen", true);
  await vi.waitFor(() => expect(fake.register).toHaveBeenCalled());
  fake.register.mockClear();
  fake.unregister.mockClear();
  (fake.beforeQuit.mock.calls.at(-1)![1] as () => void)();
  await vi.waitFor(() => expect(fake.unregister).toHaveBeenCalledOnce());
  win.emit("show");
  await vi.waitFor(() => expect(fake.register).toHaveBeenCalledOnce());
  await call("capture:listen", false);
  win.emit("show");
  await new Promise((done) => setTimeout(done, 10));
  expect(fake.register).toHaveBeenCalledOnce();
});
