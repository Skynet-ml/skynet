import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({
  windows: [] as any[],
  load: vi.fn(async (_url: string): Promise<number> => 200),
  request: null as null | ((details: { url: string }, callback: (answer: { cancel: boolean }) => void) => void),
  answers: vi.fn(async (_url: string) => new Response()),
  serve: null as null | ((request: { url: string }) => Promise<Response> | Response),
  external: vi.fn(async () => {}),
  certificate: null as null | ((...args: any[]) => void),
  session: null as any,
  trust: vi.fn(async (_options: any) => ({ response: 0 })),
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
      contents.send = vi.fn();
      contents.mainFrame = { url: "" };
      contents.on("did-navigate", (_event: unknown, url: string) => (contents.mainFrame = { url }));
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
    app: { on: (_name: string, run: (...args: any[]) => void) => (fake.certificate = run) },
    dialog: { showMessageBox: (_window: unknown, options: any) => fake.trust(options) },
    BrowserWindow,
    net: { fetch: async (url: string) => new Response(url) },
    protocol: { registerSchemesAsPrivileged: vi.fn() },
    session: {
      fromPartition: (name: string) => {
        fake.partition(name);
        return (fake.session = {
          closeAllConnections: vi.fn(async () => {}),
          setPermissionRequestHandler: vi.fn(),
          setPermissionCheckHandler: vi.fn(),
          setDevicePermissionHandler: vi.fn(),
          on: vi.fn(),
          fetch: fake.answers,
          webRequest: { onBeforeRequest: (run: any) => (fake.request = run) },
          protocol: { handle: (_scheme: string, run: any) => (fake.serve = run) },
          resolveHost: async () => ({ endpoints: [{ address: "127.0.0.1" }] }),
        });
      },
    },
    shell: { openExternal: fake.external },
  };
});

import { setCertificateTexts } from "../src/main/certificate-trust";
import { checkSource, setupCustomFrontend } from "../src/main/custom-frontend";
import { wayBackItems } from "../src/main/custom-frontend-menu";

const API = "http://127.0.0.1:48100";
let stateDir: string;
let folder: string;
let handlers: Map<string, (event: unknown, raw?: unknown) => any>;
let app: any;
let quitting: boolean;
let start: ReturnType<typeof setupCustomFrontend>;
let listeners: Map<string, (event: unknown, raw?: unknown) => void>;

const setup = () => {
  handlers = new Map();
  listeners = new Map();
  start = setupCustomFrontend({
    ipcMain: {
      handle: (channel: string, run: any) => handlers.set(channel, run),
      on: (channel: string, run: any) => listeners.set(channel, run),
    } as never,
    fromAppPage: (event) => (event as unknown) === "app" || event.sender === app.webContents,
    preload: "/app/preload/interface.js",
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
    webContents: { send: vi.fn(), isDestroyed: () => false },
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

it("shows the page in its own session with only its own bridge, and the app hides", async () => {
  expect(await call("use", "http://localhost:5173")).toEqual({
    source: "http://localhost:5173/",
    unavailable: false,
    recent: ["http://localhost:5173/"],
  });
  const { webPreferences } = fake.windows[0].options;
  expect(webPreferences).toMatchObject({ sandbox: true, contextIsolation: true, nodeIntegration: false });
  expect(webPreferences.preload).toBe("/app/preload/interface.js");
  expect(fake.partition).toHaveBeenCalledWith("persist:custom-frontend");
  expect(fake.windows[0].shown).toBe(true);
  expect(app.hide).toHaveBeenCalledOnce();
});

it("asks before a dev server with a bad certificate opens, and forgets it on the way back", async () => {
  setCertificateTexts(Object.fromEntries(["title", "authority", "name", "date", "issuedTo", "issuedBy", "valid", "fingerprint", "advice", "adviceInterface", "trust", "cancel", "failedTitle", "failed"].map((key) => [key, key])));
  await call("use", "https://localhost:5173");
  const contents = Object.assign(fake.windows[0].webContents, { session: fake.session });
  const certificate = { fingerprint: "one", subjectName: "a", issuerName: "b", validStart: 0, validExpiry: 1 };
  const answer = await new Promise((resolve) => fake.certificate!({ preventDefault: vi.fn() }, contents, "https://localhost:5173/", "net::ERR_CERT_AUTHORITY_INVALID", certificate, resolve, true));
  expect(answer).toBe(true);
  expect(fake.trust.mock.calls[0]![0].detail).toContain("adviceInterface");
  const file = path.join(stateDir, "custom-frontend-certificates.json");
  expect(fs.existsSync(file)).toBe(true);
  await call("restore");
  expect(fs.existsSync(file)).toBe(false);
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
  expect(await call("state")).toEqual({ source: null, unavailable: false, recent: [folder] });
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
  expect(await call("use", "http://localhost:5173")).toMatchObject({ source: "http://localhost:5173/", unavailable: true });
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

it("loads the page again when its dev server is back, and asks no more after the way back", async () => {
  vi.useFakeTimers();
  try {
    await call("use", "http://localhost:5173/");
    const { reload } = fake.windows[0].webContents;
    await vi.advanceTimersByTimeAsync(3_000);
    expect(fake.answers).toHaveBeenCalledWith("http://localhost:5173/", expect.anything());
    expect(reload).not.toHaveBeenCalled();
    fake.answers.mockRejectedValue(new Error("refused"));
    await vi.advanceTimersByTimeAsync(3_000);
    expect(reload).not.toHaveBeenCalled();
    fake.answers.mockImplementation(async () => new Response());
    await vi.advanceTimersByTimeAsync(3_000);
    expect(reload).toHaveBeenCalledTimes(1);
    await call("restore");
    fake.answers.mockClear();
    await vi.advanceTimersByTimeAsync(3_000);
    expect(fake.answers).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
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

it("keeps the last five sources, and asks again for trust in a choice from before the bridge", async () => {
  for (let port = 1; port <= 6; port++) await call("use", `http://localhost:${port}`);
  await call("use", "http://localhost:3");
  expect((await call("state")).recent).toEqual([3, 6, 5, 4, 2].map((port) => `http://localhost:${port}/`));
  fs.writeFileSync(path.join(stateDir, "custom-frontend.json"), JSON.stringify({ source: folder }));
  setup();
  fake.windows.length = 0;
  await start();
  expect(fake.windows).toHaveLength(0);
  expect((await call("state")).source).toBeNull();
});

describe("the bridge of the page", () => {
  const guest = () => fake.windows.at(-1).webContents;
  const fromGuest = () => ({ sender: guest(), senderFrame: guest().mainFrame });
  const ask = (id: number, op: string, args: unknown[], from: unknown = fromGuest()) => listeners.get("interface-page:ask")!(from, { id, op, args });
  const relay = (on: boolean) => listeners.get("interface:relay")!({ sender: app.webContents }, on);
  const answer = (id: number, type: string, value: unknown) => listeners.get("interface:answer")!({ sender: app.webContents }, { id, type, value });
  const passed = () => app.webContents.send.mock.calls.filter(([channel]: [string]) => channel === "interface:ask").map(([, sent]: [string, unknown]) => sent);
  const got = () => guest().send.mock.calls.map(([, value]: [string, unknown]) => value);

  beforeEach(async () => {
    await call("use", "http://localhost:5173");
  });

  it("passes a request to the app's page and its answer back", () => {
    ask(1, "call", ["threads", "list"]);
    expect(passed()).toEqual([]);
    relay(true);
    expect(passed()).toEqual([{ id: 1, op: "call", args: ["threads", "list"] }]);
    answer(1, "result", ["a chat"]);
    answer(1, "result", ["twice"]);
    expect(got()).toEqual([{ id: 1, type: "result", value: ["a chat"] }]);
  });

  it("refuses another frame, another site, another window and an unknown request", () => {
    relay(true);
    ask(1, "call", [], { sender: guest(), senderFrame: { url: "http://localhost:5173/" } });
    ask(1, "call", [], { sender: {}, senderFrame: guest().mainFrame });
    ask(1, "shell", []);
    guest().mainFrame.url = "https://example.com/";
    ask(1, "call", []);
    expect(passed()).toEqual([]);
    // The custom page cannot answer or act as the app's page.
    listeners.get("interface:relay")!(fromGuest(), false);
    guest().mainFrame.url = "http://localhost:5173/next";
    ask(2, "call", []);
    expect(passed()).toHaveLength(1);
  });

  it("opens a watch again after the app's page loads again, and does not run a call twice", () => {
    relay(true);
    ask(1, "watch", ["threads", "watch", []]);
    ask(2, "call", ["turns", "stop", "x"]);
    ask(3, "session", ["terminal", "open", []]);
    relay(false);
    ask(4, "call", ["threads", "list"]);
    relay(true);
    expect(passed().map((sent: any) => sent.args[1])).toEqual(["watch", "stop", "open", "watch", "list"]);
    expect(got().map((one: any) => [one.id, one.type, one.value.code])).toEqual([
      [2, "error", "disconnected"],
      [3, "end", "disconnected"],
    ]);
  });

  it("names the session of an input, and ends all when the page loads again", () => {
    relay(true);
    ask(1, "call", []);
    guest().emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
    ask(1, "session", ["terminal", "open", []]);
    ask(2, "act", [1, "write", "ls"]);
    expect(passed().slice(1)).toEqual([
      { id: 1, op: "stop", args: [] },
      { id: 2, op: "session", args: ["terminal", "open", []] },
      { id: 3, op: "act", args: [2, "write", "ls"] },
    ]);
    answer(1, "result", "late");
    ask(3, "act", [9, "write", "ls"]);
    expect(got()).toEqual([{ id: 3, type: "error", value: expect.objectContaining({ code: "not_found" }) }]);
    ask(0, "stop", [1]);
    expect(passed().at(-1)).toEqual({ id: 2, op: "stop", args: [] });
  });

  it("goes back to the app when the page asks for it", () => {
    listeners.get("interface-page:restore")!(fromGuest());
    expect(saved()).toBe(false);
    expect(app.show).toHaveBeenCalled();
  });
});

it("hides behind the app's own setup window, stays saved, and opens again", async () => {
  await call("use", folder);
  app.show.mockClear();
  start.hide();
  expect(fake.windows[0].destroyed).toBe(true);
  expect(app.show).toHaveBeenCalledOnce();
  expect(saved()).toBe(true);
  await start();
  expect(fake.windows[1].shown).toBe(true);
});

it("a page that still loads does not come up over the setup window", async () => {
  let loaded = (_status: number) => {};
  fake.load.mockImplementation(() => new Promise((resolve) => (loaded = resolve)));
  const opening = call("use", folder);
  await vi.waitFor(() => expect(fake.load).toHaveBeenCalled());
  start.hide();
  app.hide.mockClear();
  loaded(200);
  await opening;
  expect(fake.windows[0].shown).toBe(false);
  expect(app.hide).not.toHaveBeenCalled();
});
