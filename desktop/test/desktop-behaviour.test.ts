import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { type DesktopBehaviourOptions, setupDesktopBehaviour } from "../src/main/desktop-behaviour";

let stateDir: string;
beforeEach(() => void (stateDir = fs.mkdtempSync(path.join(os.tmpdir(), "behaviour-"))));
afterEach(() => fs.rmSync(stateDir, { recursive: true, force: true }));

function start(change: Partial<DesktopBehaviourOptions> = {}) {
  const handlers = new Map<string, (event: unknown, arg?: unknown) => unknown>();
  const events = new Map<string, (...args: unknown[]) => void>();
  const now = { page: true, webApp: true, fullScreen: false };
  const window = {
    hide: vi.fn(),
    show: vi.fn(),
    focus: vi.fn(),
    restore: vi.fn(),
    isMinimized: () => false,
    isFullScreen: () => now.fullScreen,
    setFullScreen: vi.fn(),
    setOpacity: vi.fn(),
    isDestroyed: () => false,
    on: (name: string, run: (...args: unknown[]) => void) => events.set(name, run),
    once: (name: string, run: (...args: unknown[]) => void) => events.set(name, run),
    webContents: { on: (name: string, run: (...args: unknown[]) => void) => events.set(name, run), send: vi.fn() },
  };
  const removeTray = vi.fn();
  const addTray = vi.fn((..._args: Parameters<DesktopBehaviourOptions["addTray"]>) => removeTray);
  const quit = vi.fn();
  const clearBadge = vi.fn();
  const behaviour = setupDesktopBehaviour({
    ipcMain: { handle: (name: string, run: (event: unknown, arg?: unknown) => unknown) => handlers.set(name, run) },
    fromAppPage: () => now.page,
    stateDir,
    appWindow: () => window,
    showsWebApp: () => now.webApp,
    quit,
    addTray,
    clearBadge,
    log: () => {},
    platform: "darwin",
    ...change,
  } as unknown as DesktopBehaviourOptions);
  behaviour.watchKeys(window as never);
  behaviour.watchClose(window as never);
  const close = () => {
    const preventDefault = vi.fn();
    events.get("close")!({ preventDefault });
    return preventDefault.mock.calls.length > 0;
  };
  return {
    now, window, events, addTray, removeTray, quit, clearBadge, behaviour, close,
    get: () => handlers.get("behaviour:get")!({}),
    save: (arg: unknown) => handlers.get("behaviour:save")!({}, arg),
    pressQ: () => events.get("before-input-event")!({ preventDefault: () => {} }, { type: "keyDown", key: "q", code: "KeyQ", meta: true, control: false, alt: false, shift: false, isAutoRepeat: false }),
  };
}

const DEFAULTS = { quitShortcut: "hold", askBeforeDelete: true, askBeforeTerminalClose: true, stayInMenuBar: false, badge: true };

it("saves valid choices only, and keeps them for the next start", () => {
  const app = start();
  expect(app.get()).toEqual(DEFAULTS);
  expect(app.save({ quitShortcut: "never", badge: "no", askBeforeDelete: false, other: 1 })).toEqual({ ...DEFAULTS, askBeforeDelete: false });
  expect(start().get()).toEqual({ ...DEFAULTS, askBeforeDelete: false });
  fs.writeFileSync(path.join(stateDir, "desktop-behaviour.json"), "{broken");
  expect(start().get()).toEqual(DEFAULTS);
});

it("answers the app page only", () => {
  const app = start();
  app.now.page = false;
  expect(app.get()).toBeNull();
  expect(app.save({ badge: false })).toBeNull();
  expect(fs.readdirSync(stateDir)).toEqual([]);
});

it("closes to the menu bar only while the choice is on", () => {
  const app = start();
  expect(app.close()).toBe(false);
  app.save({ stayInMenuBar: true });
  app.save({ badge: true });
  expect(app.addTray).toHaveBeenCalledOnce();
  expect(app.close()).toBe(true);
  expect(app.window.hide).toHaveBeenCalledOnce();
  const [menu, open] = app.addTray.mock.calls[0]!;
  open();
  app.behaviour.reopen();
  expect(app.window.show).toHaveBeenCalledOnce();
  app.close();
  app.behaviour.reopen();
  expect(app.window.show).toHaveBeenCalledTimes(2);
  (menu.at(-1)!.click as () => void)();
  expect(app.quit).toHaveBeenCalledOnce();
  app.save({ stayInMenuBar: false });
  expect(app.removeTray).toHaveBeenCalledOnce();
  expect(app.close()).toBe(false);
});

it("leaves full screen before it hides", () => {
  const app = start();
  app.save({ stayInMenuBar: true });
  app.now.fullScreen = true;
  expect(app.close()).toBe(true);
  expect(app.window.setFullScreen).toHaveBeenCalledWith(false);
  expect(app.window.hide).not.toHaveBeenCalled();
  app.events.get("leave-full-screen")!();
  expect(app.window.hide).toHaveBeenCalledOnce();
});

it("lets the window close for an update, on the setup pages, and when the icon failed", () => {
  const update = start();
  update.save({ stayInMenuBar: true });
  update.now.webApp = false;
  expect(update.close()).toBe(false);
  update.now.webApp = true;
  update.behaviour.end();
  expect(update.removeTray).toHaveBeenCalledOnce();
  expect(update.close()).toBe(false);
  const broken = start({ addTray: () => { throw new Error("no icon"); } });
  expect(broken.close()).toBe(false);
});

it("uses the saved quit mode, and quits at once on the setup pages", () => {
  const app = start();
  app.pressQ();
  expect(app.window.webContents.send).toHaveBeenCalledWith("behaviour:quit-hint", { state: "down", mode: "hold" });
  expect(app.quit).not.toHaveBeenCalled();
  const setup = start();
  setup.now.webApp = false;
  setup.pressQ();
  expect(setup.quit).toHaveBeenCalledOnce();
});

it("clears the badge when the user turns it off", () => {
  const app = start();
  app.save({ badge: false });
  expect(app.clearBadge).toHaveBeenCalledOnce();
});
