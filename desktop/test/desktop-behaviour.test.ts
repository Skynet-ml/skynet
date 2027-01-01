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
  const now = { page: true, webApp: true, fullScreen: false, service: false };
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
  const showApp = vi.fn();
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
    staysInBackground: () => now.service,
    showApp,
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
    now, window, events, addTray, removeTray, quit, showApp, clearBadge, behaviour, close,
    get: () => handlers.get("behaviour:get")!({}),
    save: (arg: unknown) => handlers.get("behaviour:save")!({}, arg),
    pressQ: () => events.get("before-input-event")!({ preventDefault: () => {} }, { type: "keyDown", key: "q", code: "KeyQ", meta: true, control: false, alt: false, shift: false, isAutoRepeat: false }),
  };
}

const DEFAULTS = { quitShortcut: "hold", askBeforeDelete: true, askBeforeArchive: false, askBeforeUnpin: false, askBeforeTerminalClose: true, stayInMenuBar: false, badge: true };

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

it("handles the quit keys of a page in the window with the state of the window", () => {
  const app = start();
  let agent = false;
  let page: ((event: unknown, input: unknown) => void) | undefined;
  app.behaviour.watchPageKeys({ on: (_name: string, run: never) => (page = run) } as never, () => agent);
  const preventDefault = vi.fn();
  const press = () => page!({ preventDefault }, { type: "keyDown", key: "q", code: "KeyQ", meta: true, control: false, alt: false, shift: false, isAutoRepeat: false });
  agent = true;
  press();
  press();
  expect(preventDefault).not.toHaveBeenCalled();
  expect(app.quit).not.toHaveBeenCalled();
  agent = false;
  press();
  // The menu would quit at once without this.
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(app.window.webContents.send).toHaveBeenCalledWith("behaviour:quit-hint", { state: "down", mode: "hold" });
  expect(app.quit).not.toHaveBeenCalled();
  // The second press can come after the focus went back to the window.
  app.pressQ();
  expect(app.quit).toHaveBeenCalledOnce();
});

it("clears the badge when the user turns it off", () => {
  const app = start();
  app.save({ badge: false });
  expect(app.clearBadge).toHaveBeenCalledOnce();
});

it("a quit with the background service only takes the app off the screen, and opening it brings all back", () => {
  const app = start();
  app.save({ stayInMenuBar: true });
  expect(app.behaviour.quitToBackground()).toBe(false);
  expect(app.window.hide).not.toHaveBeenCalled();
  app.now.service = true;
  expect(app.behaviour.quitToBackground()).toBe(true);
  expect(app.behaviour.quitToBackground()).toBe(true);
  expect(app.window.hide).toHaveBeenCalledOnce();
  expect(app.showApp.mock.calls).toEqual([[false]]);
  expect(app.removeTray).toHaveBeenCalledOnce();
  app.save({ badge: true });
  expect(app.addTray).toHaveBeenCalledOnce();
  app.behaviour.reopen();
  expect(app.showApp.mock.calls).toEqual([[false], [true]]);
  expect(app.addTray).toHaveBeenCalledTimes(2);
  expect(app.window.setOpacity).toHaveBeenLastCalledWith(1);
  expect(app.window.show).toHaveBeenCalledOnce();
  expect(app.behaviour.inBackground()).toBe(false);
});

it("the last window closes into the background when the service is on, but not for an update", () => {
  const app = start();
  app.now.service = true;
  expect(app.close()).toBe(true);
  expect(app.behaviour.inBackground()).toBe(true);
  const update = start();
  update.now.service = true;
  update.behaviour.end();
  expect(update.close()).toBe(false);
  expect(update.behaviour.quitToBackground()).toBe(false);
});

it("starts without a window, and comes back when anything shows the window", () => {
  const app = start();
  app.behaviour.startInBackground();
  expect(app.showApp.mock.calls).toEqual([[false]]);
  expect(app.behaviour.inBackground()).toBe(true);
  app.events.get("show")!();
  expect(app.showApp).toHaveBeenLastCalledWith(true);
  expect(app.behaviour.inBackground()).toBe(false);
  app.behaviour.reopen();
  expect(app.window.show).not.toHaveBeenCalled();
});
