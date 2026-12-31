import http from "node:http";
import type { Socket } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AgentBrowser, lineReader, PREVIEW_PROTOCOL, startControlServer } from "../src/main/agent-browser";
import { parsePicked, visiblePart } from "../src/main/browser-pick";
import { isIncognito, parseTabDefaults, partitionOf, profileId, TAB_DEFAULTS } from "../src/main/browser-profiles";
import { keyLabel, type RecordedPage, TabRecorder } from "../src/main/browser-recording";
import { type PreviewOpen, PreviewHost, type PreviewPage } from "../src/main/preview-host";

/** The relay's name for the page itself. */
const PAGE = "t3-preview-page";
const KEY = { threadId: "thread-1", tabId: "tab-1" };

class FakePage implements PreviewPage {
  sent: [string, unknown, string | undefined][] = [];
  casts: unknown[] = [];
  paints = 0;
  hold: Promise<unknown> | null = null;
  event: (method: string, params: unknown, sessionId: string | undefined) => void = () => undefined;
  drop: () => void = () => undefined;
  constructor(readonly id: string, private readonly gate: Promise<void> = Promise.resolve()) {}
  ready = () => this.gate;
  async send(method: string, params: Record<string, unknown>, sessionId?: string) {
    this.sent.push([method, params, sessionId]);
    if (method === "Target.getTargetInfo") return { targetInfo: { targetId: "target-1" } };
    if (method === "Page.captureScreenshot" && this.hold) await this.hold;
    return { ok: method };
  }
  listen(onEvent: FakePage["event"], onDetach: () => void) {
    this.event = onEvent;
    this.drop = onDetach;
    return () => (this.event = () => undefined);
  }
  screencast = async (options: Record<string, unknown> | null) => this.casts.push(options);
  repaint = async () => (this.paints += 1);
  url = () => "https://example.com/";
  title = () => "Example";
  userAgent = () => "test";
}

function setup() {
  const lines: Record<string, unknown>[] = [];
  const pages: FakePage[] = [];
  const opened: PreviewOpen[] = [];
  const calls: unknown[][] = [];
  const shown = new Set<string>();
  const note = (name: string) => (...args: unknown[]) => void calls.push([name, ...args]);
  const host = new PreviewHost(
    {
      open: (request) => {
        opened.push(request);
        pages.push(new FakePage(`page-${pages.length + 1}`));
        return pages.at(-1) as FakePage;
      },
      adopt: (id, chat) => {
        calls.push(["adopt", id, chat]);
        if (id === "gone") return null;
        pages.push(new FakePage(id));
        return pages.at(-1) as FakePage;
      },
      release: note("release"),
      close: note("close"),
      view: note("view"),
      reveal: note("reveal"),
      used: note("used"),
      pointer: note("pointer"),
      visible: (id) => shown.has(id),
    },
    () => undefined,
  );
  const end = host.connect((line) => lines.push(JSON.parse(line) as Record<string, unknown>));
  const send = (value: unknown) => host.receive(JSON.stringify(value));
  const open = (more = {}) => send({ type: "host.open", ...KEY, chat: "chat-1", profileId: "work", reveal: false, viewport: null, zoom: 1, colorScheme: "system", ...more });
  const types = () => lines.map((line) => line.type);
  return { host, lines, pages, opened, calls, shown, send, open, types, end };
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

describe("PreviewHost", () => {
  it("opens one page for a tab and says when it is ready", async () => {
    const t = setup();
    t.open();
    t.open();
    await settle();
    expect(t.opened).toHaveLength(1);
    expect(t.opened[0]).toMatchObject({ chat: "chat-1", profileId: "work", reveal: false });
    expect(t.lines).toEqual([{ type: "attached", ...KEY }, { type: "shown", ...KEY, shown: false }]);
  });

  it("answers a debugger command of the engine, and shows that the agent works", async () => {
    const t = setup();
    t.open();
    await settle();
    t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id: 1, method: "DOM.getDocument", params: {}, sessionId: PAGE }) });
    t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id: 2, method: "Input.insertText", params: { text: "x" }, sessionId: PAGE }) });
    await settle();
    const messages = t.lines.filter((line) => line.type === "cdp").map((line) => JSON.parse(String(line.message)) as { id?: number });
    expect(messages.map((message) => message.id)).toEqual(expect.arrayContaining([1, 2]));
    expect(t.pages[0].sent.map(([method]) => method)).toEqual(["DOM.getDocument", "Input.insertText"]);
    expect(t.calls.filter(([name]) => name === "used")).toEqual([["used", "page-1"]]);
  });

  it("forces a paint when a hidden page holds a screenshot back", async () => {
    const t = setup();
    t.open();
    await settle();
    let paint: (value: unknown) => void = () => undefined;
    t.pages[0].hold = new Promise((resolve) => (paint = resolve));
    t.pages[0].repaint = async () => {
      paint(null);
      return (t.pages[0].paints += 1);
    };
    t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id: 3, method: "Page.captureScreenshot", params: {}, sessionId: PAGE }) });
    await vi.waitFor(() => expect(t.lines.some((line) => line.type === "cdp" && String(line.message).includes('"id":3'))).toBe(true));
    expect(t.pages[0].paints).toBe(1);
  });

  describe("downloads", () => {
    const run = (t: ReturnType<typeof setup>, id: number, method: string, params: object, sessionId: string | undefined = PAGE) =>
      t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id, method, params, ...(sessionId && { sessionId }) }) });
    const item = () => {
      let path = "";
      let done: (event: unknown, state: string) => void = () => undefined;
      return {
        setSavePath: (to: string) => void (path = to),
        getSavePath: () => path,
        getFilename: () => "r.csv",
        once: (_event: "done", listener: typeof done) => (done = listener),
        end: (state: string) => done({}, state),
      };
    };
    const ended = (t: ReturnType<typeof setup>) =>
      t.lines.filter((line) => line.type === "cdp").map((line) => JSON.parse(String(line.message)) as { method?: string; params?: { guid: string } }).filter((message) => message.method === "Browser.downloadProgress").map((message) => message.params?.guid);
    const wanted = async (t: ReturnType<typeof setup>) => {
      t.open();
      await settle();
      t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id: 0, method: "Target.setAutoAttach", params: {} }) });
      t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id: 1, method: "Browser.setDownloadBehavior", params: { behavior: "allowAndName", downloadPath: "/srv/downloads", eventsEnabled: true } }) });
      await settle();
    };

    it("saves a download where the engine asked for it, and only then", async () => {
      const t = setup();
      t.open();
      await settle();
      const file = item();
      t.pages[0].event("Page.downloadWillBegin", { guid: "early" }, undefined);
      expect(t.host.placeDownload("page-1", file)).toBe(false);
      await wanted(t);
      t.pages[0].event("Page.downloadWillBegin", { guid: "guid-1" }, undefined);
      expect(t.host.placeDownload("other", file)).toBe(false);
      expect(t.host.placeDownload("page-1", file)).toBe(true);
      expect(file.getSavePath()).toBe("/srv/downloads/guid-1");
      expect(t.host.placeDownload("page-1", item())).toBe(false);
    });

    it("tells the engine of the user's finished download only after the copy", async () => {
      const t = setup();
      await wanted(t);
      const file = item();
      let copied: () => void = () => undefined;
      const copy = vi.fn(() => new Promise<void>((resolve) => (copied = resolve)));
      t.pages[0].event("Page.downloadWillBegin", { guid: "human" }, undefined);
      t.host.placeDownload("page-1", file, copy);
      t.pages[0].event("Page.downloadProgress", { guid: "human", state: "completed" }, undefined);
      file.end("completed");
      expect(copy).toHaveBeenCalledWith("/srv/downloads/human", "r.csv");
      t.pages[0].event("Page.downloadWillBegin", { guid: "agent" }, undefined);
      t.host.placeDownload("page-1", item());
      t.pages[0].event("Page.downloadProgress", { guid: "agent", state: "completed" }, undefined);
      await settle();
      expect(ended(t)).toEqual(["agent"]);
      copied();
      await settle();
      expect(ended(t)).toEqual(["agent", "human"]);
    });

    it("tells the user's download from the agent's", async () => {
      const t = setup();
      let time = 10_000;
      const now = vi.spyOn(performance, "now").mockImplementation(() => time);
      try {
        t.open();
        await settle();
        const after = async (method: string, params: object) => {
          run(t, 5, method, params);
          expect(method === "DOM.getDocument" || !t.host.humanStartedDownload("page-1")).toBe(true);
          await settle();
          time += 60_000;
          return t.host.humanStartedDownload("page-1");
        };
        expect(t.host.humanStartedDownload("other")).toBe(false);
        expect(await after("DOM.getDocument", {})).toBe(true);
        // The engine's own read leaves nothing running in the page.
        expect(await after("Runtime.evaluate", { expression: "0", returnByValue: true })).toBe(true);
        expect(await after("Runtime.evaluate", { expression: "0", returnByValue: true, awaitPromise: true })).toBe(false);
        t.host.pressed("page-1");
        expect(t.host.humanStartedDownload("page-1")).toBe(true);
        // The press that the engine sends is not the user's.
        let answer: () => void = () => undefined;
        const { send } = t.pages[0];
        t.pages[0].send = async (method, params, sessionId) => {
          if (method === "Input.dispatchMouseEvent") await new Promise<void>((resolve) => (answer = resolve));
          return send(method, params, sessionId);
        };
        run(t, 6, "Input.dispatchMouseEvent", { type: "mousePressed", x: 1, y: 1 });
        await settle();
        t.host.pressed("page-1");
        answer();
        await settle();
        time += 60_000;
        expect(t.host.humanStartedDownload("page-1")).toBe(false);
        t.host.personTook("page-1");
        expect(t.host.humanStartedDownload("page-1")).toBe(true);
      } finally {
        now.mockRestore();
      }
    });
  });

  it("does not open a page for a bad line, and closes one on the engine's word", async () => {
    const t = setup();
    t.host.receive("not json");
    t.send({ type: "host.open", ...KEY });
    t.send({ type: "cdp", threadId: "other", tabId: "x", message: "{}" });
    expect(t.opened).toHaveLength(0);
    t.open();
    await settle();
    t.send({ type: "host.close", ...KEY });
    expect(t.calls).toContainEqual(["close", "page-1"]);
    expect(t.types().at(-1)).toBe("detached");
  });

  it("tells the engine when the user closes the tab or stops the agent", async () => {
    const t = setup();
    t.open();
    await settle();
    t.host.stopped("page-1");
    t.host.popup("page-1", "https://example.com/new");
    t.host.closed("page-1");
    expect(t.types().slice(2)).toEqual(["host.stopped", "host.popup", "detached", "host.closed"]);
    expect(t.host.owns("page-1")).toBe(false);
  });

  it("announces its tabs again to a new connection, and attaches again after a lost debugger", async () => {
    const t = setup();
    t.open();
    await settle();
    t.end();
    const again: string[] = [];
    t.host.connect((line) => again.push((JSON.parse(line) as { type: string }).type));
    expect(again).toEqual(["attached", "shown"]);
    t.pages[0].drop();
    expect(again.at(-1)).toBe("detached");
    t.open();
    await settle();
    expect(again.slice(3)).toEqual(["attached", "shown"]);
    expect(t.opened).toHaveLength(1);
  });

  it("gives a chat's agent the user's page, and keeps the page when the engine starts again", async () => {
    const t = setup();
    t.host.share("mine", "thread-1");
    t.host.share("mine", "thread-1");
    expect(t.lines).toEqual([{ type: "host.adopt", threadId: "thread-1", page: "mine" }]);
    // A page that nobody shared is not for the engine.
    t.open({ chat: "thread-1", page: "other" });
    expect(t.lines.pop()).toEqual({ type: "host.closed", ...KEY });
    t.open({ chat: "thread-1", page: "mine", zoom: 2 });
    await settle();
    expect(t.calls).toEqual([["adopt", "mine", "thread-1"]]);
    expect(t.types()).toEqual(["host.adopt", "attached", "shown"]);
    t.lines.length = 0;
    t.send({ type: "host.hello" });
    expect(t.calls.slice(1)).toEqual([["release", "mine"]]);
    expect(t.types()).toEqual(["detached", "host.adopt"]);
    // The pane of another chat shows the page: the first chat loses it.
    t.open({ chat: "thread-1", page: "mine" });
    await settle();
    t.lines.length = 0;
    t.host.share("mine", "thread-2");
    expect(t.lines).toEqual([{ type: "detached", ...KEY }, { type: "host.closed", ...KEY }, { type: "host.adopt", threadId: "thread-2", page: "mine" }]);
  });

  it("keeps the user's page open when the engine closes its tab", async () => {
    const t = setup();
    t.host.share("mine", "thread-1");
    t.open({ chat: "thread-1", page: "mine" });
    await settle();
    t.send({ type: "host.close", ...KEY });
    expect(t.calls).toEqual([["adopt", "mine", "thread-1"], ["release", "mine"]]);
    expect(t.host.owns("mine")).toBe(false);
  });

  it("gives the page a new view of the engine one time, so the user's own zoom stays", async () => {
    const t = setup();
    t.open();
    await settle();
    t.calls.length = 0;
    t.open();
    expect(t.calls).toEqual([]);
    t.open({ viewport: { width: 390, height: 844 }, colorScheme: "dark" });
    t.open({ viewport: { width: 390, height: 844 }, colorScheme: "dark" });
    expect(t.calls).toEqual([["view", "page-1", { viewport: { width: 390, height: 844 }, zoom: 1, colorScheme: "dark" }]]);
    // A size that no page can have is no size.
    t.open({ viewport: { width: 1, height: 844 } });
    expect(t.calls.at(-1)).toEqual(["view", "page-1", { viewport: null, zoom: 1, colorScheme: "system" }]);
  });

  it("tells the app when the agent itself asked to show its page", async () => {
    const t = setup();
    t.open({ reveal: true, asked: true });
    await settle();
    expect(t.opened[0]).toMatchObject({ reveal: true, asked: true });
    t.calls.length = 0;
    t.open({ reveal: true });
    t.open({ reveal: true, asked: true });
    // Without a new wish to show the page, the mark means nothing.
    t.open({ asked: true });
    expect(t.calls).toEqual([["reveal", "page-1", false], ["reveal", "page-1", true]]);
  });

  it("starts one stream of pictures, and stops it when the engine lets the tab go", async () => {
    const t = setup();
    t.open();
    await settle();
    t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id: 9, method: "Target.setAutoAttach", params: { autoAttach: true, flatten: true } }) });
    await settle();
    t.send({ type: "cdp", ...KEY, message: JSON.stringify({ id: 4, method: "Page.startScreencast", params: { format: "jpeg" }, sessionId: PAGE }) });
    await settle();
    t.pages[0].event("Page.screencastFrame", { data: "AAAA", sessionId: 7, metadata: {} }, undefined);
    expect(t.lines.some((line) => line.type === "cdp" && String(line.message).includes("Page.screencastFrame"))).toBe(true);
    t.send({ type: "release", ...KEY });
    expect(t.pages[0].casts).toEqual([{ format: "jpeg" }, null]);
  });

  it("reports what the user sees only when it changes", async () => {
    const t = setup();
    t.open();
    await settle();
    t.shown.add("page-1");
    t.host.layoutChanged();
    t.host.layoutChanged();
    expect(t.lines.slice(2)).toEqual([{ type: "shown", ...KEY, shown: true }]);
  });
});

describe("the adapter's channel", () => {
  let close: () => Promise<void> = async () => undefined;
  afterEach(() => close());

  const connect = (url: string, headers: Record<string, string>) =>
    new Promise<{ status: number; socket: Socket | null }>((resolve, reject) => {
      const request = http.request(`${url}/preview-host`, { headers: { Connection: "Upgrade", Upgrade: PREVIEW_PROTOCOL, ...headers } });
      request.on("upgrade", (_response, socket) => resolve({ status: 101, socket: socket as Socket }));
      request.on("response", (response) => {
        response.resume();
        resolve({ status: response.statusCode ?? 0, socket: null });
      });
      request.on("error", reject);
      request.end();
    });

  it("carries lines both ways with the token, and refuses every other caller", async () => {
    const got: string[] = [];
    const ended = vi.fn();
    const server = await startControlServer({ run: vi.fn() } as never, (write) => ({ line: (line) => (got.push(line), write(`re:${line}`)), end: ended }));
    close = server.close;
    expect((await connect(server.url, {})).status).toBe(403);
    expect((await connect(server.url, { Authorization: `Bearer ${server.token}`, Origin: "https://example.com" })).status).toBe(403);
    const { status, socket } = await connect(server.url, { Authorization: `Bearer ${server.token}` });
    expect(status).toBe(101);
    const back: string[] = [];
    socket?.on("data", lineReader((line) => back.push(line), () => undefined));
    socket?.write("one\ntw");
    socket?.write("o\n");
    await vi.waitFor(() => expect(back).toEqual(["re:one", "re:two"]));
    socket?.destroy();
    await vi.waitFor(() => expect(ended).toHaveBeenCalledOnce());
  });
});

describe("the engine's tabs in the browser", () => {
  const fakeTab = (id: string) => ({ id, url: () => "https://example.com/", title: () => "", icon: () => null, loading: () => false, failed: () => "", canGoBack: () => false, canGoForward: () => false, zoom: () => 1, colorScheme: () => "system", cdp: async () => ({}), isolated: async () => null, close: () => undefined });

  it("says when the user takes, closes or stops them", () => {
    let made = 0;
    const browser = new AgentBrowser({ create: () => fakeTab(`t${++made}`), show: () => undefined, emulate: async () => undefined, visible: () => true } as never, () => []);
    const heard: string[] = [];
    browser.onEngineTab((event, id) => heard.push(`${event} ${id}`));
    const [first, second, third] = ["a", "a", "b"].map((owner) => browser.engineTab({ owner, behind: false }).id);
    browser.engineUsed(first);
    expect(browser.state().driving).toBe(first);
    browser.stopAgent();
    expect(heard).toContain(`stopped ${first}`);
    browser.takeOver(second);
    browser.closeTab(third);
    expect(heard.slice(-2)).toEqual([`taken ${second}`, `closed ${third}`]);
  });
});

describe("profiles", () => {
  it("keeps each profile apart, and incognito off the disk", () => {
    expect(partitionOf("default")).toBe("persist:skynet-agent-browser");
    expect(partitionOf("work")).toMatch(/^persist:skynet-agent-browser-[0-9a-f]{16}$/);
    expect(partitionOf("work")).not.toBe(partitionOf("home"));
    expect(partitionOf("incognito")).not.toContain("persist:");
    expect(isIncognito("incognito-2")).toBe(true);
    expect(profileId("../x")).toBeNull();
  });
});

describe("the defaults of a new tab", () => {
  it("takes the good parts, and falls back for each bad one", () => {
    const good = { profile: "work", zoom: 1.25, colorScheme: "dark", viewport: { width: 768, height: 1024 } };
    expect(parseTabDefaults(good)).toEqual(good);
    expect(parseTabDefaults({ profile: "../x", zoom: 99, colorScheme: "pink", viewport: { width: 1, height: 1 } })).toEqual(TAB_DEFAULTS);
    expect(parseTabDefaults(null)).toEqual(TAB_DEFAULTS);
  });
});

describe("a picked element", () => {
  it("refuses a broken answer, and cuts the picture to the screen", () => {
    expect(parsePicked({ selector: "a", tag: "a", text: "", html: "", rect: { x: 0, y: 0, width: "1", height: 1 } })).toBeNull();
    expect(visiblePart({ x: -10, y: 5, width: 50, height: 500 }, { width: 100, height: 100 })).toEqual({ x: 0, y: 5, width: 40, height: 95 });
    expect(visiblePart({ x: 200, y: 0, width: 10, height: 10 }, { width: 100, height: 100 })).toBeNull();
  });
});

describe("TabRecorder", () => {
  const key = { key: "a", meta: false, control: false, alt: false, shift: false };
  function page(secret: () => Promise<boolean>) {
    const hooks = { frame: (_data: string, _size: { width: number; height: number }) => undefined as void, key: (_key: typeof key) => undefined as void, press: (_at: { x: number; y: number }) => undefined as void, frames: [] as boolean[], off: vi.fn() };
    const recorded: RecordedPage = {
      id: "tab-1",
      frames: async (on, onFrame) => {
        hooks.frames.push(on);
        hooks.frame = onFrame;
      },
      input: (onKey, onPress) => {
        hooks.key = onKey;
        hooks.press = onPress;
        return hooks.off;
      },
      secret,
    };
    return { recorded, hooks };
  }

  it("sends frames and the chosen presses, and never a key in a password field", async () => {
    const send = vi.fn();
    const told = vi.fn();
    let secret = true;
    const { recorded, hooks } = page(async () => secret);
    const recorder = new TabRecorder(send, told, true);
    await recorder.start(recorded, { keys: true, mouse: false });
    await expect(recorder.start(recorded, { keys: true, mouse: false })).rejects.toThrow();
    hooks.frame("AAAA", { width: 10, height: 5 });
    hooks.press({ x: 1, y: 1 });
    hooks.key(key);
    await settle();
    secret = false;
    hooks.key({ ...key, meta: true });
    await settle();
    await recorder.stop();
    expect(send.mock.calls.map(([event]) => event)).toEqual([
      { type: "frame", tabId: "tab-1", data: "AAAA", width: 10, height: 5 },
      { type: "key", tabId: "tab-1", label: "⌘A" },
    ]);
    expect(hooks.frames).toEqual([true, false]);
    expect(told.mock.calls).toEqual([["tab-1", true], ["tab-1", false]]);
    expect(hooks.off).toHaveBeenCalledOnce();
  });

  it("a start that ends late changes nothing after a stop, also when a new recording runs", async () => {
    const told = vi.fn();
    const recorder = new TabRecorder(() => undefined, told, true);
    const starts: { resolve: () => void; reject: (err: Error) => void }[] = [];
    const slow = () => {
      const { recorded } = page(async () => false);
      recorded.frames = (on) => (on ? new Promise<void>((resolve, reject) => starts.push({ resolve, reject })) : Promise.resolve());
      return recorded;
    };
    const options = { keys: false, mouse: false };
    const first = recorder.start(slow(), options);
    await recorder.stop();
    starts[0].resolve();
    await first;
    expect(told.mock.calls).toEqual([["tab-1", false]]);

    const failed = recorder.start(slow(), options);
    await recorder.stop();
    const newer = recorder.start(slow(), options);
    starts[1].reject(new Error("gone"));
    await expect(failed).rejects.toThrow("gone");
    expect(recorder.tabId()).toBe("tab-1");
    starts[2].resolve();
    await newer;
    expect(told).toHaveBeenLastCalledWith("tab-1", true);
  });

  it("hides a key when the check fails, and ends with the tab", async () => {
    const send = vi.fn();
    const { recorded, hooks } = page(async () => Promise.reject(new Error("gone")));
    const recorder = new TabRecorder(send, () => undefined, false);
    await recorder.start(recorded, { keys: true, mouse: true });
    hooks.key(key);
    await settle();
    recorder.gone("tab-1");
    expect(send.mock.calls).toEqual([[{ type: "ended", tabId: "tab-1" }]]);
    expect(keyLabel({ ...key, control: true }, false)).toBe("Ctrl + A");
  });
});
