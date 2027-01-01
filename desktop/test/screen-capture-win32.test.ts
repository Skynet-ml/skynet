import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({
  handlers: new Map<string, (event: unknown, raw?: unknown) => unknown>(),
  sources: vi.fn(async (_options: unknown): Promise<unknown[]> => []),
  show: vi.fn(async (..._args: unknown[]) => true),
  readText: vi.fn(async (..._args: unknown[]) => ({ text: "Buy milk", truncated: false })),
  macOnly: vi.fn(),
  press: () => {},
}));

vi.mock("electron", () => ({
  app: { on: vi.fn(), focus: vi.fn() },
  desktopCapturer: { getSources: fake.sources },
  globalShortcut: { register: vi.fn(), unregister: vi.fn() },
  ipcMain: { handle: (channel: string, run: (event: unknown, raw?: unknown) => unknown) => fake.handlers.set(channel, run) },
  nativeImage: { createFromBuffer: () => ({ isEmpty: () => false, getSize: () => ({ width: 800, height: 400 }) }) },
  // A screen at 200%.
  screen: { screenToDipRect: (_win: unknown, { x, y, width, height }: Electron.Rectangle) => ({ x: x / 2, y: y / 2, width: width / 2, height: height / 2 }) },
  shell: { openExternal: fake.macOnly },
  systemPreferences: { getMediaAccessStatus: fake.macOnly, isTrustedAccessibilityClient: fake.macOnly, getAnimationSettings: () => ({ prefersReducedMotion: false }) },
}));
vi.mock("../src/main/platform", async (original) => ({ ...(await original<typeof import("../src/main/platform")>()), isWindows: () => true }));
vi.mock("../src/main/capture-transition", () => ({ CaptureTransition: class { show = fake.show; land = async () => {}; end = () => {}; } }));
vi.mock("../src/main/capture-windows", () => ({ allowedAfterRestart: fake.macOnly, captureArea: fake.macOnly, captureWindow: fake.macOnly, listScreenWindows: fake.macOnly, watchBothShifts: fake.macOnly }));
vi.mock("../src/main/capture-windows-win32", () => ({
  listScreenWindows: async () => ({ front: 20, windows: [{ id: 70, pid: 20, app: "Notepad", title: "Plan", bounds: { x: 200, y: 100, width: 800, height: 400 } }] }),
  readWindowText: fake.readText,
  watchBothShifts: async (run: () => void) => {
    fake.press = run;
    return () => {};
  },
}));

import { setupScreenCapture } from "../src/main/screen-capture-electron";

const page = Object.assign(new EventEmitter(), { send: vi.fn() });
const win = Object.assign(new EventEmitter(), { webContents: page, isDestroyed: () => false, isMinimized: () => false, show: vi.fn(), getMediaSourceId: () => "window:1:0", getBounds: () => ({ x: 0, y: 0, width: 800, height: 600 }) });
const call = async (channel: string, raw?: unknown) => fake.handlers.get(channel)!("app", raw);
const source = (id: string) => ({ id, name: "Plan", thumbnail: { isEmpty: () => false, toDataURL: () => "data:image/png;base64,eA==", toPNG: () => Buffer.from(id) } });
let stateDir: string;

beforeEach(() => {
  vi.clearAllMocks();
  fake.sources.mockResolvedValue([source("window:9:0"), source("window:70:0")]);
  stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-capture-test-"));
  setupScreenCapture({ appWindow: () => win as never, fromAppPage: () => true, stateDir, log: () => {}, linuxApp: { id: "skynet", resources: "/app", dataHome: "/data" }, restart: () => {} });
});
afterEach(() => fs.rmSync(stateDir, { recursive: true, force: true }));

it("needs no permission on Windows, and offers no area", async () => {
  expect(await call("capture:state")).toMatchObject({ permission: "ready", textAllowed: true, area: false });
  expect(await call("capture:windows")).toMatchObject({ status: "ready", windows: [{ id: "window:70:0", app: "Notepad", title: "Plan" }] });
  expect(await call("capture:take", { kind: "area" })).toEqual({ status: "failed" });
  expect(fake.macOnly).not.toHaveBeenCalled();
});

it("takes the chosen window through Electron, with its text", async () => {
  const shot = (await call("capture:take", { kind: "window", id: "window:70:0" })) as { bytes: Uint8Array };
  expect(shot).toMatchObject({ status: "taken", source: { app: "Notepad", title: "Plan", text: { text: "Buy milk" } } });
  expect(Buffer.from(shot.bytes).toString()).toBe("window:70:0");
  expect(fake.readText.mock.calls[0]![1]).toEqual({ bounds: { x: 200, y: 100, width: 800, height: 400 }, imageSize: { width: 800, height: 400 } });
  fake.sources.mockResolvedValue([]);
  expect(await call("capture:take", { kind: "window", id: "window:70:0" })).toEqual({ status: "failed" });
});

it("takes the window in front with both Shift keys, and shows it in scaled pixels", async () => {
  await call("capture:save", { enabled: true });
  await call("capture:listen", true);
  fake.press();
  await vi.waitFor(() => expect(page.send).toHaveBeenCalled());
  expect(page.send.mock.calls[0]).toMatchObject(["capture:shot", { status: "taken", flies: true, source: { app: "Notepad" } }]);
  expect(fake.show.mock.calls[0]![0]).toEqual({ x: 100, y: 50, width: 400, height: 200 });
});
