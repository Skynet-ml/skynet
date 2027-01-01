import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({
  handlers: new Map<string, (event: unknown, raw?: unknown) => unknown>(),
  keys: new Map<string, () => void>(),
  sources: vi.fn(async (_options: unknown): Promise<unknown[]> => []),
  otherSystem: vi.fn(),
}));

vi.mock("electron", () => ({
  app: { on: vi.fn(), focus: vi.fn() },
  desktopCapturer: { getSources: fake.sources },
  globalShortcut: { register: (keys: string, run: () => void) => Boolean(fake.keys.set(keys, run)), unregister: (keys: string) => void fake.keys.delete(keys) },
  ipcMain: { handle: (channel: string, run: (event: unknown, raw?: unknown) => unknown) => fake.handlers.set(channel, run) },
  nativeImage: { createFromBuffer: () => ({ isEmpty: () => false, getSize: () => ({ width: 800, height: 400 }) }) },
  screen: {},
  shell: { openExternal: fake.otherSystem },
  systemPreferences: { getMediaAccessStatus: fake.otherSystem, isTrustedAccessibilityClient: fake.otherSystem, getAnimationSettings: () => ({ prefersReducedMotion: false }) },
}));
vi.mock("../src/main/platform", async (original) => ({ ...(await original<typeof import("../src/main/platform")>()), isWindows: () => false, isLinux: () => true }));
vi.mock("../src/main/capture-transition", () => ({ CaptureTransition: class { show = fake.otherSystem; land = async () => {}; end = () => {}; } }));
for (const other of ["../src/main/capture-windows", "../src/main/capture-windows-win32"]) {
  vi.doMock(other, () => ({ allowedAfterRestart: fake.otherSystem, captureArea: fake.otherSystem, captureWindow: fake.otherSystem, listScreenWindows: fake.otherSystem, readWindowText: fake.otherSystem, watchBothShifts: fake.otherSystem }));
}

import { isWayland } from "../src/main/platform/wayland";

const { setupScreenCapture } = await import("../src/main/screen-capture-electron");

const page = Object.assign(new EventEmitter(), { send: vi.fn() });
// The same number as the picture that the desktop gives.
const win = Object.assign(new EventEmitter(), { webContents: page, isDestroyed: () => false, isMinimized: () => false, show: vi.fn(), getMediaSourceId: () => "window:1:0", getBounds: () => ({}) });
const call = async (channel: string, raw?: unknown) => fake.handlers.get(channel)!("app", raw);
const source = (id: string, name = "Plan", empty = false) => ({
  id,
  name,
  thumbnail: { isEmpty: () => empty, toPNG: () => Buffer.from(id), resize: () => ({ toDataURL: () => "data:image/png;base64,eA==" }) },
});
const taken = (shot: unknown) => Buffer.from((shot as { bytes: Uint8Array }).bytes).toString();
let stateDir: string;

beforeEach(() => {
  vi.clearAllMocks();
  fake.keys.clear();
  fake.sources.mockResolvedValue([source("window:1:0")]);
  stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-capture-test-"));
  setupScreenCapture({ appWindow: () => win as never, fromAppPage: () => true, stateDir, log: () => {}, restart: () => {} });
});
afterEach(() => {
  expect(fake.otherSystem).not.toHaveBeenCalled();
  fs.rmSync(stateDir, { recursive: true, force: true });
});

it("knows a Wayland session", () => {
  expect(isWayland({ WAYLAND_DISPLAY: "wayland-0" })).toBe(true);
  expect(isWayland({ XDG_SESSION_TYPE: "Wayland" })).toBe(true);
  expect(isWayland({ XDG_SESSION_TYPE: "x11", DISPLAY: ":0" })).toBe(false);
});

it("needs no permission, offers no area, and starts with the keys of T3 Code", async () => {
  expect(await call("capture:state")).toMatchObject({ permission: "ready", area: false, settings: { shortcut: "Control+Shift+Digit2" } });
  expect(await call("capture:take", { kind: "area" })).toEqual({ status: "failed" });
  expect(fake.sources).not.toHaveBeenCalled();
});

it("asks the desktop one time for a window that the user chooses in the web app", async () => {
  expect(await call("capture:windows")).toMatchObject({ status: "ready", windows: [{ id: "window:1:0", app: "Plan" }] });
  const shot = await call("capture:take", { kind: "window", id: "window:1:0" });
  expect(shot).toMatchObject({ status: "taken" });
  expect(taken(shot)).toBe("window:1:0");
  expect(fake.sources).toHaveBeenCalledTimes(1);
});

it("gives an empty list when the user closes the picker, and forgets the picture from before", async () => {
  await call("capture:windows");
  fake.sources.mockResolvedValue([]);
  expect(await call("capture:windows")).toEqual({ status: "ready", windows: [] });
  expect(await call("capture:take", { kind: "window", id: "window:1:0" })).toEqual({ status: "failed" });
});

it("keeps a window without a title, and drops one without a picture", async () => {
  fake.sources.mockResolvedValue([source("window:2:0", ""), source("window:3:0", "Gone", true)]);
  expect(await call("capture:windows")).toMatchObject({ windows: [{ id: "window:2:0", app: "Window" }] });
});

it("opens the picker for the shortcut, and says when the user closes it", async () => {
  expect(await call("capture:save", { enabled: true })).toMatchObject({ ok: true });
  await call("capture:listen", true);
  const now = vi.spyOn(Date, "now").mockReturnValue(1_000_000);
  fake.keys.get("Control+Shift+2")!();
  await vi.waitFor(() => expect(page.send).toHaveBeenCalledTimes(1));
  expect(page.send.mock.calls[0]).toMatchObject(["capture:shot", { status: "taken" }]);
  expect(fake.sources).toHaveBeenCalledWith(expect.objectContaining({ types: ["window", "screen"] }));

  fake.sources.mockResolvedValue([]);
  now.mockReturnValue(1_100_000);
  fake.keys.get("Control+Shift+2")!();
  await vi.waitFor(() => expect(page.send).toHaveBeenCalledTimes(2));
  expect(page.send.mock.calls[1]).toMatchObject(["capture:shot", { status: "cancelled" }]);
  now.mockRestore();
});

it("refuses both Shift keys, and keeps the keys from before", async () => {
  expect(await call("capture:save", { enabled: true, shortcut: "ShiftLeft+ShiftRight" })).toMatchObject({ ok: false, settings: { shortcut: "Control+Shift+Digit2" } });
});
