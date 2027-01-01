import { beforeEach, describe, expect, it, vi } from "vitest";
import { POP_OUT_ARG, type PopOutOptions, setupPopOuts } from "../src/main/pop-out";

/** A window that keeps its listeners, as much of BrowserWindow as the pop-outs use. */
function fakeWindow(loadURL: () => Promise<void> = async () => {}) {
  let gone = false;
  const listeners = new Map<string, () => void>();
  const w = {
    webContents: { send: vi.fn() },
    loadURL: vi.fn(loadURL),
    isDestroyed: () => gone,
    isMinimized: () => false,
    restore: vi.fn(),
    show: vi.fn(),
    focus: vi.fn(),
    on: (name: string, run: () => void) => listeners.set(name, run),
    close: vi.fn(() => w.destroy()),
    destroy: vi.fn(() => {
      gone = true;
      listeners.get("closed")?.();
    }),
  };
  return w;
}

describe("setupPopOuts", () => {
  const main = fakeWindow();
  let made: ReturnType<typeof fakeWindow>[];
  let bounds: Electron.Rectangle[];
  let args: string[];
  let handlers: Map<string, (event: unknown, value?: unknown) => unknown>;
  let page: boolean;
  let base: string | null;
  let load: () => Promise<void>;
  let popOuts: ReturnType<typeof setupPopOuts>;
  const call = async (channel: string, value?: unknown) => handlers.get(channel)!({}, value);

  beforeEach(() => {
    main.webContents.send.mockClear();
    main.show.mockClear();
    [made, bounds, args, handlers, page] = [[], [], [], new Map(), true];
    base = "http://127.0.0.1:48120";
    load = async () => {};
    popOuts = setupPopOuts({
      ipcMain: { handle: (name: string, run: never) => handlers.set(name, run) },
      fromAppPage: () => page,
      appWindow: () => main,
      frontendUrl: () => base,
      workArea: () => ({ x: 0, y: 25, width: 1000, height: 900 }),
      createWindow: (rect: Electron.Rectangle, arg: string) => {
        const w = fakeWindow(() => load());
        made.push(w);
        bounds.push(rect);
        args.push(arg);
        return w;
      },
      log: () => {},
    } as unknown as PopOutOptions);
  });

  it("opens one window for a chat and brings it to the front the next time", async () => {
    expect(await Promise.all([call("pop-out:open", "chat-1"), call("pop-out:open", "chat-1")])).toEqual([true, true]);
    expect(await call("pop-out:open", "chat-1")).toBe(true);
    expect(made).toHaveLength(1);
    expect(made[0]!.loadURL).toHaveBeenCalledExactlyOnceWith("http://127.0.0.1:48120/chat?chat=chat-1");
    expect(args).toEqual([`${POP_OUT_ARG}chat-1`]);
    expect(made[0]!.focus).toHaveBeenCalledTimes(2);
    expect(await call("pop-out:state")).toEqual(["chat-1"]);
    expect(main.webContents.send).toHaveBeenCalledExactlyOnceWith("pop-out:changed", ["chat-1"]);
  });

  it("keeps each window in the work area and moves the next one", async () => {
    await call("pop-out:open", "a");
    await call("pop-out:open", "b");
    expect(bounds[0]).toEqual({ x: 0, y: 75, width: 1000, height: 800 });
    expect(bounds[1]).toEqual({ x: 0, y: 103, width: 1000, height: 800 });
  });

  it("knows the page during its load, and reports the chat only after it", async () => {
    let done = () => {};
    load = () => new Promise((resolve) => (done = resolve));
    const opening = call("pop-out:open", "a");
    expect(popOuts.chatOf(made[0]!.webContents as never)).toBe("a");
    expect(await call("pop-out:state")).toEqual([]);
    expect(made[0]!.show).not.toHaveBeenCalled();
    done();
    expect(await opening).toBe(true);
    expect(await call("pop-out:state")).toEqual(["a"]);
  });

  it("answers false and leaves no window when the page does not load", async () => {
    load = async () => Promise.reject(new Error("ERR_CONNECTION_REFUSED"));
    expect(await call("pop-out:open", "a")).toBe(false);
    expect(made[0]!.isDestroyed()).toBe(true);
    expect(await call("pop-out:state")).toEqual([]);
    expect(main.webContents.send).not.toHaveBeenCalled();
    base = null;
    expect(await call("pop-out:open", "a")).toBe(false);
  });

  it("returns a chat to the main window", async () => {
    await call("pop-out:open", "a");
    expect(await call("pop-out:return", "a")).toBe(true);
    expect(made[0]!.close).toHaveBeenCalled();
    expect(main.webContents.send.mock.calls.slice(-2)).toEqual([
      ["pop-out:changed", []],
      ["pop-out:go", "/chat?chat=a"],
    ]);
    expect(main.show).toHaveBeenCalled();
  });

  it("refuses other senders, bad ids and addresses of other sites", async () => {
    for (const bad of [null, 1, "", "a b", "../x", "a".repeat(201)]) expect(await call("pop-out:open", bad)).toBe(false);
    for (const bad of ["https://evil.example", "//evil.example", "/\\evil.example", 3]) expect(await call("pop-out:go", bad)).toBe(false);
    expect(await call("pop-out:go", "/settings?tab=chat")).toBe(true);
    page = false;
    expect(await call("pop-out:open", "a")).toBeNull();
    expect(made).toHaveLength(0);
  });

  it("closes every window with the main window", async () => {
    await call("pop-out:open", "a");
    await call("pop-out:open", "b");
    popOuts.closeAll();
    expect(made.every((w) => w.isDestroyed())).toBe(true);
    expect(popOuts.windows()).toEqual([]);
  });
});
