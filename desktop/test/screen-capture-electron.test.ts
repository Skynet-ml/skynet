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
  relaunch: vi.fn(),
  quit: vi.fn(),
  size: { width: 100, height: 50 },
  resize: vi.fn(),
  captureWindow: vi.fn(async () => Buffer.from("png")),
}));

vi.mock("electron", () => ({
  app: { on: vi.fn(), focus: vi.fn(), relaunch: fake.relaunch, quit: fake.quit },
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
        return { toPNG: () => Buffer.from("small") };
      },
    }),
  },
  shell: { openExternal: fake.open },
  systemPreferences: { getMediaAccessStatus: () => (fake.granted ? "granted" : "denied") },
}));
// The real module starts macOS programs.
vi.mock("../src/main/capture-windows", () => ({
  allowedAfterRestart: async () => false,
  captureArea: async () => null,
  captureWindow: fake.captureWindow,
  listScreenWindows: async () => ({ front: 20, windows: [{ id: 7, pid: 20, app: "Notes", title: "Plan" }] }),
  watchBothShifts: async () => () => {},
}));

import { setupScreenCapture } from "../src/main/screen-capture-electron";

let stateDir: string;
const page = Object.assign(new EventEmitter(), { send: vi.fn() });
const win = { webContents: page, isDestroyed: () => false, isMinimized: () => false, show: vi.fn(), getMediaSourceId: () => "window:1:0" };
const call = async (channel: string, raw?: unknown, from: unknown = "app") => fake.handlers.get(channel)!(from, raw);

beforeEach(() => {
  vi.clearAllMocks();
  page.removeAllListeners();
  fake.granted = false;
  fake.size = { width: 100, height: 50 };
  stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-capture-test-"));
  setupScreenCapture({ appWindow: () => win as never, fromAppPage: (event) => (event as unknown) === "app", stateDir, log: () => {} });
});
afterEach(() => fs.rmSync(stateDir, { recursive: true, force: true }));

it("refuses every call from another page", async () => {
  fake.granted = true;
  expect(fake.handlers.size).toBe(7);
  for (const channel of fake.handlers.keys()) await expect(call(channel, { kind: "area" }, "other")).rejects.toThrow("not allowed");
  expect(fake.sources).not.toHaveBeenCalled();
  expect(fake.quit).not.toHaveBeenCalled();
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
