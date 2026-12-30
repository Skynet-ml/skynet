import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({
  windows: [] as any[],
  load: vi.fn(async (_url: string): Promise<number> => 200),
  request: null as null | ((details: { url: string }, callback: (answer: { cancel: boolean }) => void) => void),
  serve: null as null | ((request: { url: string }) => Promise<Response> | Response),
  external: vi.fn(async () => {}),
  partition: vi.fn(),
}));

vi.mock("electron", async () => {
  const { EventEmitter: Emitter } = await import("node:events");
  class BrowserWindow extends Emitter {
    shown = false;
    destroyed = false;
    webContents: any;
    constructor(readonly options: any) {
      super();
      const contents: any = new Emitter();
      contents.loadURL = async (url: string) => contents.emit("did-navigate", {}, url, await fake.load(url));
      contents.setWindowOpenHandler = (run: unknown) => (contents.open = run);
      contents.isDestroyed = () => this.destroyed;
      contents.reload = vi.fn();
      this.webContents = contents;
      fake.windows.push(this);
    }
    show() {
      this.shown = true;
    }
    isDestroyed() {
      return this.destroyed;
    }
    destroy() {
      this.destroyed = true;
    }
  }
  return {
    BrowserWindow,
    net: { fetch: async (url: string) => new Response(url) },
    protocol: { registerSchemesAsPrivileged: vi.fn() },
    session: {
      fromPartition: (name: string) => {
        fake.partition(name);
        return {
          setPermissionRequestHandler: vi.fn(),
          setPermissionCheckHandler: vi.fn(),
          setDevicePermissionHandler: vi.fn(),
          on: vi.fn(),
          webRequest: { onBeforeRequest: (run: any) => (fake.request = run) },
          protocol: { handle: (_scheme: string, run: any) => (fake.serve = run) },
          resolveHost: async () => ({ endpoints: [{ address: "127.0.0.1" }] }),
        };
      },
    },
    shell: { openExternal: fake.external },
  };
});

import { checkSource, setupCustomFrontend } from "../src/main/custom-frontend";
import { wayBackItems } from "../src/main/custom-frontend-menu";

const API = "http://127.0.0.1:48100";
let stateDir: string;
let folder: string;
let handlers: Map<string, (event: unknown, raw?: unknown) => any>;
let app: any;
let quitting: boolean;
let start: () => Promise<void>;

const setup = () => {
  handlers = new Map();
  start = setupCustomFrontend({
    ipcMain: { handle: (channel: string, run: any) => handlers.set(channel, run) } as never,
    fromAppPage: (event) => (event as unknown) === "app",
    appWindow: () => app,
    stateDir,
    blockedOrigins: () => [API],
    quitting: () => quitting,
    log: () => {},
  });
};
const call = (channel: string, raw?: unknown, from: unknown = "app") => handlers.get(`interface:${channel}`)!(from, raw);
const saved = () => fs.existsSync(path.join(stateDir, "custom-frontend.json"));
const cancelled = (url: string) => new Promise<boolean>((resolve) => fake.request!({ url }, (answer) => resolve(answer.cancel)));

beforeEach(() => {
  vi.clearAllMocks();
  fake.windows.length = 0;
  fake.load.mockImplementation(async () => 200);
  quitting = false;
  stateDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "interface-")));
  folder = path.join(stateDir, "mine");
  fs.mkdirSync(folder);
  fs.writeFileSync(path.join(folder, "index.html"), "<p>mine</p>");
  app = Object.assign(new EventEmitter(), {
    webContents: { send: vi.fn() },
    isDestroyed: () => false,
    isFullScreen: () => false,
    getBounds: () => ({ x: 1, y: 2, width: 900, height: 600 }),
    show: vi.fn(),
    hide: vi.fn(),
  });
  setup();
});

afterEach(async () => {
  await call("restore");
  fs.rmSync(stateDir, { recursive: true, force: true });
});

it("shows the page as a guest: no preload, own session, and the app hides", async () => {
  expect(await call("use", "http://localhost:5173")).toEqual({ source: "http://localhost:5173/", unavailable: false });
  const { webPreferences } = fake.windows[0].options;
  expect(webPreferences).toMatchObject({ sandbox: true, contextIsolation: true, nodeIntegration: false });
  expect(webPreferences.preload).toBeUndefined();
  expect(fake.partition).toHaveBeenCalledWith("persist:custom-frontend");
  expect(fake.windows[0].shown).toBe(true);
  expect(app.hide).toHaveBeenCalledOnce();
});

it("refuses the app's own servers, also through a public name, and files", async () => {
  await call("use", "http://localhost:5173");
  expect(await cancelled(`${API}/local/engine`)).toBe(true);
  expect(await cancelled("http://localhost:48100/")).toBe(true);
  expect(await cancelled("http://127.0.0.1.nip.io:48100/")).toBe(true);
  expect(await cancelled("file:///etc/hosts")).toBe(true);
  expect(await cancelled("http://localhost:5173/main.js")).toBe(false);
});

it("gives the way back in the app menu, and it removes the choice", async () => {
  expect(wayBackItems()).toEqual([]);
  await call("use", folder);
  expect(saved()).toBe(true);
  (wayBackItems()[0]!.click as () => void)();
  expect(fake.windows[0].destroyed).toBe(true);
  expect(app.show).toHaveBeenCalled();
  expect(saved()).toBe(false);
  expect(wayBackItems()).toEqual([]);
  expect(await call("state")).toEqual({ source: null, unavailable: false });
});

it("goes back to the app when the window closes, but keeps the choice on a quit", async () => {
  await call("use", folder);
  quitting = true;
  fake.windows[0].emit("close", { preventDefault: vi.fn() });
  expect(saved()).toBe(true);
  quitting = false;
  fake.windows[0].emit("close", { preventDefault: vi.fn() });
  expect(saved()).toBe(false);
  expect(app.show).toHaveBeenCalled();
});

it("keeps the app when the source fails, and tries it again", async () => {
  fake.load.mockRejectedValueOnce(new Error("refused"));
  expect(await call("use", "http://localhost:5173")).toEqual({ source: "http://localhost:5173/", unavailable: true });
  expect(app.hide).not.toHaveBeenCalled();
  fake.load.mockResolvedValueOnce(500);
  expect((await call("retry")).unavailable).toBe(true);
  expect((await call("retry")).unavailable).toBe(false);
  expect(app.hide).toHaveBeenCalledOnce();
  fake.windows.at(-1).webContents.emit("render-process-gone", {}, { reason: "crashed" });
  expect((await call("state")).unavailable).toBe(true);
  expect(app.show).toHaveBeenCalled();
});

it("opens the saved choice at the next start, unless the folder leads elsewhere now", async () => {
  await call("use", folder);
  setup();
  await start();
  expect((await call("state")).unavailable).toBe(false);
  const other = path.join(stateDir, "other");
  fs.renameSync(folder, other);
  fs.symlinkSync(other, folder);
  setup();
  await start();
  expect((await call("state")).unavailable).toBe(true);
});

it("serves only files in the folder, and its index.html for page routes", async () => {
  fs.writeFileSync(path.join(stateDir, "secret.txt"), "secret");
  fs.symlinkSync(path.join(stateDir, "secret.txt"), path.join(folder, "link.txt"));
  await call("use", folder);
  const get = async (page: string) => fake.serve!({ url: `skynet-interface://page${page}` });
  expect(await (await get("/chats/1")).text()).toMatch(/mine\/index\.html$/);
  expect((await get("/link.txt")).status).toBe(404);
  expect((await get("/..%2Fsecret.txt")).status).toBe(404);
  expect((await get("/missing.js")).status).toBe(404);
});

it("does not save a wrong source, and answers only the app's page", async () => {
  expect(await call("use", path.join(stateDir, "nowhere"))).toMatchObject({ unavailable: true });
  expect(saved()).toBe(false);
  expect(await call("use", folder, "other")).toBeNull();
  expect(checkSource("file:///etc")).toBeNull();
  expect(checkSource("http://a:b@localhost:1")).toBeNull();
  expect(checkSource("mine")).toBeNull();
});

it("keeps other sites out of the window", async () => {
  await call("use", "http://localhost:5173");
  const contents = fake.windows[0].webContents;
  const event = { preventDefault: vi.fn() };
  contents.emit("will-navigate", event, "http://localhost:5173/next");
  expect(event.preventDefault).not.toHaveBeenCalled();
  contents.emit("will-navigate", event, "https://example.com/");
  expect(event.preventDefault).toHaveBeenCalledOnce();
  expect(fake.external).toHaveBeenCalledWith("https://example.com/");
  expect(contents.open({ url: "http://localhost:5173/x" })).toEqual({ action: "deny" });
});
