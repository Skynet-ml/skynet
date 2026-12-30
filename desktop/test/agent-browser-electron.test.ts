import { EventEmitter } from "node:events";
import fs from "node:fs";
import { createServer } from "node:http";
import net, { type AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const fake = vi.hoisted(() => ({
  userData: "",
  session: {} as Record<string, unknown>,
  views: [] as { webContents: FakeContents; visible: boolean; options: { webPreferences: Record<string, unknown> } }[],
  loadError: null as Error | null,
  handlers: new Map<string, (event: unknown, raw?: unknown) => unknown>(),
  appEvents: new Map<string, (...args: unknown[]) => void>(),
  request: vi.fn(),
  popup: vi.fn(),
}));

class FakeDebugger extends EventEmitter {
  attached = false;
  failNext = false;
  sent: [string, unknown][] = [];
  isAttached = () => this.attached;
  attach() {
    if (this.failNext) {
      this.failNext = false;
      throw new Error("attach failed");
    }
    this.attached = true;
  }
  async sendCommand(method: string, params?: unknown) {
    if (!this.attached) throw new Error("not attached");
    this.sent.push([method, params]);
    return { result: { value: 1 } };
  }
  drop() {
    this.attached = false;
    this.sent = [];
    this.emit("detach", {}, "target closed");
  }
}

class FakeContents extends EventEmitter {
  debugger = new FakeDebugger();
  url = "";
  reload = vi.fn();
  popup: (details: { url: string }) => unknown = () => undefined;
  navigationHistory = { canGoBack: () => false, canGoForward: () => false };
  getURL = () => this.url;
  getTitle = () => "";
  isLoading = () => false;
  factor = 1;
  getZoomFactor = () => this.factor;
  setZoomFactor = (factor: number) => {
    this.factor = factor;
  };
  isDestroyed = () => false;
  setWindowOpenHandler(fn: (details: { url: string }) => unknown) {
    this.popup = fn;
  }
  async loadURL(url: string) {
    if (fake.loadError) throw fake.loadError;
    this.url = url;
  }
  close() {}
}

vi.mock("electron", () => ({
  app: { getPath: () => fake.userData, on: (name: string, fn: (...args: unknown[]) => void) => fake.appEvents.set(name, fn) },
  ipcMain: { handle: (name: string, fn: (event: unknown, raw?: unknown) => unknown) => fake.handlers.set(name, fn) },
  Menu: { getApplicationMenu: () => ({ popup: fake.popup }) },
  net: { request: fake.request },
  session: { fromPartition: () => fake.session },
  WebContentsView: class {
    webContents = new FakeContents();
    constructor(readonly options: { webPreferences: Record<string, unknown> }) {
      fake.views.push(this);
    }
    visible = false;
    setVisible(visible: boolean) {
      this.visible = visible;
    }
    setBounds() {}
  },
}));

const { AgentBrowser } = await import("../src/main/agent-browser");
const { hardenAgentSession, parseBounds, setupAgentBrowser } = await import("../src/main/agent-browser-electron");

describe("parseBounds", () => {
  it("rounds a valid rectangle and refuses anything else", () => {
    expect(parseBounds({ x: 10.4, y: 20.6, width: 300, height: 200 })).toEqual({ x: 10, y: 21, width: 300, height: 200 });
    expect(parseBounds({ x: -5, y: 0, width: 10, height: 10 })).toEqual({ x: 0, y: 0, width: 10, height: 10 });
    expect(parseBounds(null)).toBeNull();
    expect(parseBounds({ x: 0, y: 0, width: 0, height: 10 })).toBeNull();
    expect(parseBounds({ x: "0", y: 0, width: 10, height: 10 })).toBeNull();
    expect(parseBounds({ x: Number.NaN, y: 0, width: 10, height: 10 })).toBeNull();
  });
});

describe("hardenAgentSession", () => {
  it("denies permissions and downloads, and blocks the app's origins", () => {
    const handlers: Record<string, (...args: unknown[]) => void> = {};
    const ses = {
      setPermissionRequestHandler: vi.fn((fn) => (handlers.request = fn)),
      setPermissionCheckHandler: vi.fn((fn) => (handlers.check = fn)),
      setDevicePermissionHandler: vi.fn((fn) => (handlers.device = fn)),
      on: vi.fn((_name, fn) => (handlers.download = fn)),
      webRequest: { onBeforeRequest: vi.fn((fn) => (handlers.request2 = fn)) },
    };
    hardenAgentSession(ses as never, () => ["http://127.0.0.1:48100"]);
    const callback = vi.fn();
    handlers.request(null, "media", callback);
    expect(callback).toHaveBeenCalledWith(false);
    expect((handlers.check as () => boolean)()).toBe(false);
    const item = { cancel: vi.fn() };
    const event = { preventDefault: vi.fn() };
    handlers.download(event, item);
    expect(item.cancel).toHaveBeenCalled();
    const results: unknown[] = [];
    for (const url of ["https://example.com/", "http://127.0.0.1:48100/api", "file:///etc/hosts"]) {
      handlers.request2({ url }, (r: unknown) => results.push(r));
    }
    expect(results).toEqual([{ cancel: false }, { cancel: true }, { cancel: true }]);
  });

  it("blocks a public name that points at this machine, only on an app port", async () => {
    let filter: (details: { url: string }, callback: (r: { cancel: boolean }) => void) => void = () => {};
    const addresses: Record<string, string> = { "127.0.0.1.nip.io": "127.0.0.1", "lan.example": "::ffff:7f00:1", "public.example": "93.184.216.34" };
    const resolveHost = vi.fn(async (host: string) => {
      if (!addresses[host]) throw new Error("no such name");
      return { endpoints: [{ address: addresses[host], family: "ipv4" }] };
    });
    const ses = { setPermissionRequestHandler() {}, setPermissionCheckHandler() {}, setDevicePermissionHandler() {}, on() {}, resolveHost, webRequest: { onBeforeRequest: (fn: typeof filter) => (filter = fn) } };
    hardenAgentSession(ses as never, () => ["http://127.0.0.1:48100"]);
    const cancelled = (url: string) => new Promise<boolean>((resolve) => filter({ url }, (r) => resolve(r.cancel)));
    expect(await cancelled("http://127.0.0.1.nip.io:48100/api")).toBe(true);
    expect(await cancelled("ws://lan.example:48100/ws")).toBe(true);
    expect(await cancelled("http://unknown.example:48100/")).toBe(true);
    expect(await cancelled("http://public.example:48100/")).toBe(false);
    resolveHost.mockClear();
    for (const url of ["https://127.0.0.1.nip.io/", "data:text/plain,x", "about:blank"]) expect(await cancelled(url)).toBe(false);
    expect(resolveHost).not.toHaveBeenCalled();
  });
});

describe("setupAgentBrowser", () => {
  let stop: () => Promise<void> = async () => {};
  const cookies = { get: vi.fn(), remove: vi.fn(async () => undefined), set: vi.fn() };
  const call = (name: string, raw?: unknown) => fake.handlers.get(name)?.({ sender: appPage }, raw);
  let appPage = new EventEmitter();
  let appWindow: unknown = null;
  let logs: string[] = [];

  beforeEach(async () => {
    fake.userData = fs.mkdtempSync(path.join(os.tmpdir(), "agent-browser-electron-"));
    fake.views.length = 0;
    fake.loadError = null;
    appPage = new EventEmitter();
    appWindow = null;
    logs = [];
    cookies.remove.mockClear();
    fake.session = {
      setPermissionRequestHandler() {},
      setPermissionCheckHandler() {},
      setDevicePermissionHandler() {},
      on() {},
      webRequest: { onBeforeRequest() {} },
      clearStorageData: vi.fn(async () => undefined),
      clearCache: vi.fn(async () => undefined),
      cookies,
    };
    stop = await setupAgentBrowser({ appWindow: () => appWindow as never, isAppSender: () => true, localStateDir: fake.userData, blockedOrigins: () => [], log: (line) => logs.push(line) });
  });
  afterEach(async () => {
    await stop();
    fs.rmSync(fake.userData, { recursive: true });
  });

  /** Run a tool through the control server, as the backend does. */
  async function tool(name: string, input: unknown, chat = "chat-1") {
    const file = fs.readdirSync(fake.userData).map((f) => path.join(fake.userData, f)).find((f) => fs.readFileSync(f, "utf8").includes('"token"'));
    const { url, token } = JSON.parse(fs.readFileSync(file ?? "", "utf8")) as { url: string; token: string };
    const response = await fetch(`${url}/tool`, { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify({ name, input, chat }) });
    return (await response.json()) as { isError?: boolean; content: { text: string }[] };
  }

  it("attaches the debugger again after a failure", async () => {
    await tool("tabs_create", {});
    const dbg = fake.views[0].webContents.debugger;
    dbg.failNext = true;
    expect((await tool("navigate", { url: "https://example.com" })).isError).toBe(true);
    expect((await tool("navigate", { url: "https://example.com" })).isError).toBeUndefined();
  });

  it("sets the size and the colors again after the debugger detaches", async () => {
    await tool("tabs_create", {});
    await tool("resize_window", { preset: "mobile", colorScheme: "dark" });
    const dbg = fake.views[0].webContents.debugger;
    dbg.drop();
    expect((await tool("javascript_tool", { action: "javascript_exec", text: "1" })).isError).toBeUndefined();
    const sent = Object.fromEntries(dbg.sent);
    expect(Object.keys(sent)).toContain("Network.enable");
    expect(sent["Emulation.setDeviceMetricsOverride"]).toMatchObject({ width: 375, height: 812, mobile: true });
    expect(sent["Emulation.setEmulatedMedia"]).toEqual({ features: [{ name: "prefers-color-scheme", value: "dark" }] });
  });

  it("gets a page's icon in the browser's own session, without cookies", async () => {
    const body = Buffer.alloc(24);
    body.write("\x89PNG\r\n\x1a\n\0\0\0\rIHDR", "latin1");
    body.writeUInt32BE(16, 16);
    body.writeUInt32BE(16, 20);
    const answer = { chunks: [body.subarray(0, 10), body.subarray(10)] };
    const abort = vi.fn();
    fake.request.mockImplementation(() => {
      const request = Object.assign(new EventEmitter(), {
        abort,
        end: () => {
          const response = Object.assign(new EventEmitter(), { statusCode: 200 });
          request.emit("response", response);
          for (const chunk of answer.chunks) response.emit("data", chunk);
          response.emit("end");
        },
      });
      return request;
    });
    const icons = async () => ((await call("browser:state")) as { tabs: { icon: string | null }[] }).tabs.map((tab) => tab.icon);
    await tool("navigate", { url: "https://docs.test/" });
    const page = fake.views[0].webContents;
    page.emit("did-navigate", {}, "https://docs.test/");
    expect(await icons()).toEqual([null]);
    page.emit("page-favicon-updated", {}, ["https://docs.test/icon.png"]);
    await vi.waitFor(async () => expect(await icons()).toEqual([`data:image/png;base64,${body.toString("base64")}`]));
    expect(fake.request).toHaveBeenCalledWith({ url: "https://docs.test/icon.png", session: fake.session, credentials: "omit", redirect: "manual" });
    // Another server's icon goes to a checked address, which a proxy would choose by itself.
    const resolveProxy = vi.fn(async () => "PROXY proxy.test:8080; DIRECT");
    const resolveHost = vi.fn(async () => ({ endpoints: [{ address: "93.184.216.34" }] }));
    Object.assign(fake.session, { resolveProxy, resolveHost });
    fake.request.mockClear();
    page.emit("page-favicon-updated", {}, ["https://cdn.test/icon.png"]);
    await vi.waitFor(() => expect(fake.request).toHaveBeenCalledTimes(1));
    expect(resolveProxy).toHaveBeenCalledWith("https://cdn.test/icon.png");
    // The name would leave the proxy's path.
    expect(resolveHost).not.toHaveBeenCalled();
    expect(fake.request.mock.lastCall?.[0]).toMatchObject({ url: "https://docs.test/favicon.ico" });
    page.emit("did-fail-load", {}, -3, "", "https://docs.test/file", true);
    page.emit("did-fail-load", {}, -105, "", "https://ads.test/", false);
    expect(await icons()).not.toEqual([null]);
    const failed = async () => /"failed": "(\w+)"/.exec(JSON.stringify(await tool("tabs_context", {})).replaceAll("\\", ""))?.[1];
    expect(await failed()).toBeUndefined();
    page.emit("did-fail-load", {}, -105, "ERR_NAME_NOT_RESOLVED", "https://docs.test/", true);
    expect(await icons()).toEqual([null]);
    expect(await failed()).toBe("ERR_NAME_NOT_RESOLVED");
    // The answer is over the limit: the request stops and the tab keeps no icon.
    answer.chunks = Array.from({ length: 5 }, () => Buffer.alloc(40_000));
    abort.mockClear();
    page.emit("did-navigate", {}, "https://docs.test/");
    expect(await failed()).toBeUndefined();
    page.emit("did-stop-loading");
    await vi.waitFor(() => expect(abort).toHaveBeenCalled());
    expect(fake.request.mock.lastCall?.[0]).toMatchObject({ url: "https://docs.test/favicon.ico" });
    expect(await icons()).toEqual([null]);
  }, 2_000);

  it.each([
    [
      "the user closes",
      async () => {
        const { tabs } = (await call("browser:state")) as { tabs: { tabId: string }[] };
        await call("browser:command", { type: "close", tabId: tabs[0]?.tabId });
      },
    ],
    [
      "closes itself",
      async (page: FakeContents) => {
        page.emit("destroyed");
      },
    ],
  ])("stops the icon request of a tab that %s, and asks for no other icon", async (_how, end) => {
    const abort = vi.fn();
    // This server never answers.
    fake.request.mockReset().mockImplementation(() => Object.assign(new EventEmitter(), { abort, end: () => undefined }));
    await tool("navigate", { url: "https://docs.test/" });
    const page = fake.views[0].webContents;
    page.emit("did-navigate", {}, "https://docs.test/");
    page.emit("page-favicon-updated", {}, ["https://docs.test/a.png", "https://docs.test/b.png"]);
    await vi.waitFor(() => expect(fake.request).toHaveBeenCalledTimes(1));
    await end(page);
    expect(abort).toHaveBeenCalledTimes(1);
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(fake.request).toHaveBeenCalledTimes(1);
  }, 2_000);

  it("asks another server for an icon with the user agent of the browser's own session", async () => {
    const seen: unknown[] = [];
    const server = createServer((request, response) => {
      seen.push(request.headers["user-agent"]);
      response.end();
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    // The checked address is public, and the connection must not leave this machine.
    const { port } = server.address() as AddressInfo;
    const connect = vi.spyOn(net.Socket.prototype, "connect").mockImplementation(function (this: net.Socket) {
      connect.mockRestore();
      return this.connect(port, "127.0.0.1");
    });
    Object.assign(fake.session, { resolveProxy: async () => "DIRECT", resolveHost: async () => ({ endpoints: [{ address: "93.184.216.34" }] }), getUserAgent: () => "Session/1" });
    try {
      await call("browser:command", { type: "navigate", url: "https://docs.test/" });
      const page = fake.views[0].webContents;
      page.emit("did-navigate", {}, "https://docs.test/");
      page.emit("page-favicon-updated", {}, ["http://cdn.test/icon.png"]);
      await vi.waitFor(() => expect(seen).toEqual(["Session/1"]));
    } finally {
      connect.mockRestore();
      server.closeAllConnections();
      server.close();
    }
  });

  it("sends no client certificate from the agent's pages", () => {
    const ask = (contents: unknown) => {
      const event = { preventDefault: vi.fn() };
      const callback = vi.fn();
      fake.appEvents.get("select-client-certificate")?.(event, contents, "https://a.test/", [{}], callback);
      return [event.preventDefault.mock.calls.length, callback.mock.calls];
    };
    expect(ask({ session: fake.session })).toEqual([1, [[]]]);
    expect(ask(null)).toEqual([1, [[]]]);
    expect(ask({ session: {} })).toEqual([0, []]);
  });

  it("gives a popup to the chat whose tab opened it", async () => {
    await tool("navigate", { url: "https://example.com" });
    expect(fake.views[0].webContents.popup({ url: "https://popup.example/" })).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(fake.views).toHaveLength(2));
    const context = JSON.parse((await tool("tabs_context", {}, "chat-2")).content[0].text) as { tabs: { openedBy: string }[] };
    expect(context.tabs.map((t) => t.openedBy)).toEqual(["another chat", "another chat"]);
  });

  it("stops a link or a redirect to an address with a user name or password", async () => {
    await tool("navigate", { url: "https://example.com" });
    const stopped = (name: string, url: string) => {
      const event = { url, isMainFrame: true, preventDefault: vi.fn() };
      fake.views[0].webContents.emit(name, event);
      return event.preventDefault.mock.calls.length > 0;
    };
    for (const name of ["will-navigate", "will-redirect"]) {
      for (const url of ["https://ann:s3cret@a.test/", "https://ann@a.test/", "https://:s3cret@a.test/", "file:///etc/hosts"]) expect(stopped(name, url), `${name} ${url}`).toBe(true);
      for (const url of ["https://a.test/@ann?to=b@c.test", "about:blank"]) expect(stopped(name, url), `${name} ${url}`).toBe(false);
    }
  });

  it("closes the tab of a popup that does not load, and logs no address", async () => {
    await tool("navigate", { url: "https://example.com" });
    fake.loadError = Object.assign(new Error("ERR_NAME_NOT_RESOLVED (-105) loading 'https://popup.example/?code=s3cret'"), { code: "ERR_NAME_NOT_RESOLVED" });
    fake.views[0].webContents.popup({ url: "https://popup.example/?code=s3cret" });
    await vi.waitFor(() => expect(logs.at(-1)).toContain("popup"));
    expect(logs.at(-1)).toBe("agent browser: popup to popup.example refused: ERR_NAME_NOT_RESOLVED");
    expect(call("browser:state")).toMatchObject({ tabs: [{ url: "https://example.com/", active: true }] });
  });

  /** An app window that lists the page views it holds. */
  function openWindow() {
    const children: unknown[] = [];
    appWindow = {
      isDestroyed: () => false,
      contentView: { children, addChildView: (view: unknown) => children.push(view), removeChildView: (view: unknown) => children.includes(view) && children.splice(children.indexOf(view), 1) },
      webContents: { isDestroyed: () => false, send() {} },
    };
    return children;
  }

  /** End a page as window.close() or a fatal crash does: the view loses its web contents. */
  function destroyPage(view: { webContents: FakeContents }) {
    const contents = view.webContents;
    contents.isDestroyed = () => true;
    contents.emit("destroyed");
    (view as { webContents: unknown }).webContents = undefined;
  }

  it("zooms only the page of the command, and answers a bad value with an error", async () => {
    openWindow();
    await call("browser:command", { type: "new", url: "https://example.com/a" });
    await call("browser:command", { type: "new", url: "https://example.com/b" });
    expect(await call("browser:command", { type: "zoom", factor: 1.5 })).toEqual({ ok: true });
    expect(await call("browser:command", { type: "zoom", factor: "big" })).toEqual({ error: "The zoom is not a number." });
    expect(fake.views.map((view) => view.webContents.factor)).toEqual([1, 1.5]);
    // Without this, Electron gives one zoom to all tabs of a site.
    expect(fake.views[0].options.webPreferences.zoomMode).toBe("isolated");
  });

  it("hides the page when the app's page reloads, crashes or goes, and keeps each stop", async () => {
    openWindow();
    await tool("navigate", { url: "https://example.com" });
    await call("browser:command", { type: "stop-agent" });
    const ends: [string, ...unknown[]][] = [["did-navigate"], ["did-fail-load", {}, -102, "", "", true], ["render-process-gone"], ["destroyed"]];
    for (const [name, ...args] of ends) {
      await call("browser:bounds", { x: 0, y: 0, width: 100, height: 100 });
      // A link that opens outside the app starts a navigation that the app cancels.
      appPage.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
      appPage.emit("did-fail-load", {}, -3, "", "", true);
      appPage.emit("did-fail-load", {}, -102, "", "", false);
      expect(fake.views[0].visible).toBe(true);
      appPage.emit(name, ...args);
      expect(fake.views[0].visible, name).toBe(false);
      expect((await tool("tabs_context", {})).isError, name).toBe(true);
    }
  });

  it("removes the tab of a page that closes itself, in front or behind", async () => {
    const children = openWindow();
    const tabs = () => (call("browser:state") as { tabs: { url: string; active: boolean }[] }).tabs;
    await call("browser:command", { type: "navigate", url: "https://one.example" });
    for (const url of ["https://two.example", "https://three.example"]) {
      await call("browser:command", { type: "new" });
      await call("browser:command", { type: "navigate", url });
    }
    destroyPage(fake.views[0]);
    expect(tabs()).toMatchObject([{ url: "https://two.example/", active: false }, { url: "https://three.example/", active: true }]);
    expect(children).toEqual([fake.views[1], fake.views[2]]);
    await call("browser:bounds", { x: 0, y: 0, width: 100, height: 100 });
    destroyPage(fake.views[2]);
    expect(tabs()).toMatchObject([{ url: "https://two.example/", active: true }]);
    expect(fake.views[1].visible).toBe(true);
    expect((await tool("tabs_context", {})).isError).toBeUndefined();
    await call("browser:clear-data");
    expect(fake.views[1].webContents.reload).toHaveBeenCalled();
    destroyPage(fake.views[1]);
    expect(tabs()).toEqual([]);
    expect(await call("browser:command", { type: "new" })).toEqual({ ok: true });
    expect(await call("browser:command", { type: "close" })).toEqual({ ok: true });
    expect(logs.filter((line) => line.includes("failed"))).toEqual([]);
  });

  it("closes each tab once at quit when the close destroys the page at once", async () => {
    openWindow();
    for (let i = 0; i < 3; i += 1) await call("browser:command", { type: "new" });
    const closed = fake.views.map((view) => {
      const close = vi.fn(() => destroyPage(view));
      view.webContents.close = close;
      return close;
    });
    await stop();
    for (const close of closed) expect(close).toHaveBeenCalledTimes(1);
    expect(call("browser:state")).toMatchObject({ tabs: [] });
    stop = async () => {};
  });

  it("gives no tab key to the app from any tab that a running call uses", async () => {
    await tool("navigate", { url: "https://one.example" });
    await tool("tabs_create", {}, "chat-2");
    let finish = () => {};
    const [one] = fake.views;
    const send = one.webContents.debugger.sendCommand.bind(one.webContents.debugger);
    one.webContents.debugger.sendCommand = async (method, params) => {
      if (method === "Runtime.evaluate") await new Promise<void>((resolve) => (finish = resolve));
      return send(method, params);
    };
    const waiting = tool("javascript_tool", { action: "javascript_exec", text: "1" });
    await vi.waitFor(() => expect(call("browser:state")).toMatchObject({ driving: expect.anything() }));
    await new Promise((resolve) => setTimeout(resolve, 50));
    await tool("navigate", { url: "https://two.example" }, "chat-2");
    const mac = process.platform === "darwin";
    const press = () => one.webContents.emit("before-input-event", { preventDefault() {} }, { type: "keyDown", key: "w", meta: mac, control: !mac, shift: false, alt: false });
    press();
    expect((call("browser:state") as { tabs: unknown[] }).tabs).toHaveLength(2);
    finish();
    await waiting;
    press();
    expect((call("browser:state") as { tabs: unknown[] }).tabs).toHaveLength(1);
  });

  describe("Alt in a page", () => {
    const platform = process.platform;
    const on = (value: NodeJS.Platform) => Object.defineProperty(process, "platform", { value });
    const alt = (type: "keyDown" | "keyUp") => fake.views[0].webContents.emit("before-input-event", { preventDefault() {} }, { type, key: "Alt", meta: false, control: false, shift: false, alt: type === "keyDown" });
    beforeEach(() => {
      fake.popup.mockClear();
      appWindow = { isDestroyed: () => false, contentView: { children: [], addChildView() {}, removeChildView() {} }, webContents: { isDestroyed: () => false, send() {}, focus() {} } };
    });
    afterEach(() => on(platform));

    it("opens the app menu on Windows only", async () => {
      on("darwin");
      await call("browser:command", { type: "new" });
      alt("keyDown");
      alt("keyUp");
      expect(fake.popup).not.toHaveBeenCalled();
      fake.views.length = 0;
      on("win32");
      await call("browser:command", { type: "new" });
      alt("keyDown");
      alt("keyUp");
      expect(fake.popup).toHaveBeenCalledExactlyOnceWith({ window: appWindow, x: 0, y: 40 });
    });

    it("stays closed for each half of the key while an agent uses the tab", async () => {
      on("win32");
      await call("browser:command", { type: "new" });
      const inUse = vi.spyOn(AgentBrowser.prototype, "inUse");
      for (const [down, up] of [[true, true], [true, false], [false, true]]) {
        inUse.mockReturnValue(down);
        alt("keyDown");
        inUse.mockReturnValue(up);
        alt("keyUp");
      }
      inUse.mockRestore();
      expect(fake.popup).not.toHaveBeenCalled();
      alt("keyDown");
      alt("keyUp");
      expect(fake.popup).toHaveBeenCalledOnce();
    });
  });

  it("sends the keys to the web app when a tab key shows an empty tab", async () => {
    const focus = vi.fn();
    appWindow = { isDestroyed: () => false, contentView: { children: [], addChildView() {}, removeChildView() {} }, webContents: { isDestroyed: () => false, send() {}, focus } };
    await call("browser:command", { type: "new" });
    await call("browser:command", { type: "navigate", url: "https://docs.test/" });
    const mac = process.platform === "darwin";
    const press = (key: string) => fake.views[0].webContents.emit("before-input-event", { preventDefault() {} }, { type: "keyDown", key, meta: mac, control: !mac, shift: false, alt: false });
    press("1");
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(focus).not.toHaveBeenCalled();
    press("t");
    await vi.waitFor(() => expect(focus).toHaveBeenCalledTimes(1));
  });

  it("asks for the cursor only for the user's key in a page, and once for each key", async () => {
    type Sent = { tabs: { tabId: string; active: boolean }[]; typeIn: { tabId: string; turn: number } | null };
    const sent: Sent[] = [];
    let atFocus: Sent["typeIn"] | undefined;
    const send = (_name: string, state: Sent) => sent.push(state);
    const focus = () => (atFocus = sent.at(-1)?.typeIn);
    appWindow = { isDestroyed: () => false, contentView: { children: [], addChildView() {}, removeChildView() {} }, webContents: { isDestroyed: () => false, send, focus } };
    const state = () => call("browser:state") as Sent;
    const front = () => state().tabs.find((tab) => tab.active)?.tabId;
    const mac = process.platform === "darwin";
    const press = async (key: string, shift = false) => {
      atFocus = undefined;
      fake.views[0].webContents.emit("before-input-event", { preventDefault() {} }, { type: "keyDown", key, meta: mac, control: !mac, shift, alt: false });
      await new Promise((resolve) => setTimeout(resolve, 5));
    };
    // The web app's own new tab, and the agent's, never ask.
    await call("browser:command", { type: "navigate", url: "https://docs.test/" });
    await call("browser:command", { type: "new" });
    expect(state().typeIn).toBeNull();
    await tool("tabs_create", {});
    expect(state().typeIn).toBeNull();
    await press("t");
    const first = state().typeIn;
    expect(first?.tabId).toBe(front());
    // The web app knows before the keys go to it.
    expect(atFocus).toEqual(first);
    // Another way to the front tab ends the ask.
    await press("1");
    expect(state().typeIn).toBeNull();
    await press("2");
    expect(state().typeIn).toMatchObject({ tabId: front() });
    expect(state().typeIn?.turn).not.toBe(first?.turn);
    // The user comes back to the tab with the mouse: the old key is over.
    await call("browser:command", { type: "select-index", index: 1 });
    await call("browser:command", { type: "select-index", index: 2 });
    expect(state()).toMatchObject({ typeIn: null, tabs: [{}, { active: true }, {}, {}] });
    await press("2");
    expect(state().typeIn).not.toBeNull();
    // A new page of the web app must not take the cursor for an old key.
    appPage.emit("did-navigate");
    expect(state().typeIn).toBeNull();
    // A tab key that closes the page can also show an empty tab.
    await press("1");
    await press("w");
    expect(state().typeIn).toMatchObject({ tabId: front() });
  });

  it("does not ask for the cursor when a reopened page ends its load", async () => {
    await call("browser:command", { type: "navigate", url: "https://docs.test/" });
    await call("browser:command", { type: "new" });
    await call("browser:command", { type: "navigate", url: "https://two.test/" });
    await call("browser:command", { type: "close" });
    let finish = () => {};
    const load = vi.spyOn(FakeContents.prototype, "loadURL").mockImplementation((url) => (url === "https://two.test/" ? new Promise<void>((resolve) => (finish = resolve)) : Promise.resolve()));
    try {
      const mac = process.platform === "darwin";
      fake.views[0].webContents.emit("before-input-event", { preventDefault() {} }, { type: "keyDown", key: "t", meta: mac, control: !mac, shift: true, alt: false });
      await vi.waitFor(() => expect(load).toHaveBeenCalledWith("https://two.test/"));
      // The user goes on in a new tab before the page answers.
      await call("browser:command", { type: "new" });
      finish();
      await new Promise((resolve) => setTimeout(resolve, 5));
      expect(call("browser:state")).toMatchObject({ typeIn: null });
    } finally {
      load.mockRestore();
    }
  });

  it("ends a stop when the app reports the end of the turn", async () => {
    await tool("navigate", { url: "https://example.com" });
    await call("browser:command", { type: "stop-agent" });
    await call("browser:turn-ended", { chat: "chat-1" });
    expect((await tool("tabs_context", {})).isError).toBe(true);
    await call("browser:turn-ended", "chat-1");
    expect((await tool("tabs_context", {})).isError).toBeUndefined();
  });

  it("loads the open web pages again after it clears the data", async () => {
    await tool("navigate", { url: "https://example.com" });
    await tool("tabs_create", {});
    await call("browser:clear-data");
    expect((fake.session.clearStorageData as ReturnType<typeof vi.fn>).mock.calls).toHaveLength(1);
    expect(fake.views.map((v) => v.webContents.reload.mock.calls.length)).toEqual([1, 0]);
  });

  it("removes only the cookies of the named site, also for a record of an older version", async () => {
    cookies.get.mockResolvedValue([
      { name: "a", domain: ".alice.github.io", secure: true, path: "/" },
      { name: "b", domain: "bob.github.io", secure: true, path: "/" },
      { name: "c", domain: "notgithub.io", secure: true, path: "/" },
    ]);
    const removed = () => cookies.remove.mock.calls.map((args) => (args as unknown[])[1]);
    await call("browser:import-remove", ["alice.github.io"]);
    expect(removed()).toEqual(["a"]);
    cookies.remove.mockClear();
    await call("browser:import-remove", ["github.io"]);
    expect(removed()).toEqual(["a", "b"]);
  });
});
