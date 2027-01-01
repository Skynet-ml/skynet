/** The pages of T3's own browser, against a fake stream server. No browser starts, and nothing is downloaded. */
import assert from "node:assert/strict";
import { globSync } from "node:fs";
import { createServer, type IncomingMessage } from "node:http";
import { createRequire } from "node:module";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { after, before, beforeEach, describe, test } from "node:test";
import { createBrowserPages } from "../src/browser-pages.ts";
import type { BrowserPage, BrowserPageEvent } from "../src/types.ts";
import { t3Dir } from "./harness.ts";

async function until(check: () => boolean, what: string) {
  for (let tries = 0; !check(); tries++) {
    if (tries > 400) assert.fail(`never: ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

const snapshot = (tabId: string, more: object = {}) => ({
  threadId: "chat", tabId, navStatus: { _tag: "Success", url: "https://example.com/", title: "Example" }, canGoBack: true, canGoForward: false, runtime: "server", updatedAt: "now", ...more,
});

describe("the pages of T3's own browser", () => {
  let asked: { url: string; authorization: string | undefined; type: string | undefined; body: string }[] = [];
  let calls: [string, Record<string, unknown>][] = [];
  let sockets: { send(data: unknown): void; close(code?: number, reason?: string): void }[] = [];
  let said: unknown[] = [];
  let uploadStatus = 204;
  let list: () => Promise<{ sessions: object[] }>;
  let preview: (event: object) => void = () => {};
  let stateChanged: (state: string) => void = () => {};
  const { WebSocketServer } = createRequire(import.meta.url)(globSync(join(t3Dir, "node_modules/.pnpm/ws@8*/node_modules/ws/index.js"))[0]!);
  const server = createServer(async (request, response) => {
    const parts: Buffer[] = [];
    for await (const part of request) parts.push(part as Buffer);
    asked.push({ url: request.url!, authorization: request.headers.authorization, type: request.headers["content-type"], body: Buffer.concat(parts).toString() });
    if (request.url!.startsWith("/api/preview-stream/download")) response.writeHead(200, { "content-type": "text/csv" }).end("a,b");
    else response.writeHead(uploadStatus).end();
  });
  const streams = new WebSocketServer({ server });
  streams.on("connection", (socket: (typeof sockets)[number] & { on(name: string, done: (data: Buffer) => void): void }, request: IncomingMessage) => {
    asked.push({ url: request.url!, authorization: request.headers.authorization, type: undefined, body: "" });
    socket.on("message", (data) => said.push(JSON.parse(data.toString())));
    sockets.push(socket);
  });
  let pages: ReturnType<typeof createBrowserPages>;

  before(async () => {
    await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
    const connection = {
      http: { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}`, authorization: "Bearer secret" },
      call: async (method: string, input: Record<string, unknown>) => {
        calls.push([method, input]);
        return method === "preview.list" ? list() : snapshot("p1");
      },
      subscribe: (_method: string, _input: unknown, onValue: typeof preview) => ((preview = onValue), () => {}),
      onState: (listener: typeof stateChanged) => ((stateChanged = listener), () => {}),
    };
    pages = createBrowserPages({ connection: connection as never });
  });
  beforeEach(() => {
    (asked = []), (calls = []), (sockets = []), (said = []), (uploadStatus = 204);
    list = async () => ({ sessions: [snapshot("p1")] });
  });
  after(() => {
    streams.close();
    server.closeAllConnections();
    server.close();
  });

  const view = { chatId: "chat", pageId: "p1", width: 800, height: 600 };
  async function look() {
    const events: BrowserPageEvent[] = [];
    const count = sockets.length;
    const session = await pages.openView(view, (event) => events.push(event));
    await until(() => sockets.length > count, "the stream opens");
    return { session, events, socket: sockets.at(-1)! };
  }

  test("a page opens in T3's browser, and its size and look change there", async () => {
    const page = await pages.openPage({ chatId: "chat", url: "https://example.com/" });
    assert.deepEqual(page, { id: "p1", url: "https://example.com/", title: "Example", state: "ready", canGoBack: true, canGoForward: false, size: null, colorScheme: "system", zoom: 1 });
    await pages.resizePage("chat", "p1", { width: 390, height: 844 });
    await pages.resizePage("chat", "p1", null);
    await pages.adjustPage("chat", "p1", { colorScheme: "dark", zoom: 1.5, hardReload: true, clear: "cookies" });
    await pages.closePage("chat", "p1");
    const page1 = { threadId: "chat", tabId: "p1" };
    assert.deepEqual(calls, [
      ["preview.open", { threadId: "chat", runtime: "server", url: "https://example.com/" }],
      ["preview.resize", { ...page1, viewport: { _tag: "freeform", width: 390, height: 844 } }],
      ["preview.resize", { ...page1, viewport: { _tag: "fill" } }],
      ["preview.adjust", { ...page1, colorScheme: "dark", zoomFactor: 1.5, hardReload: true, clear: "cookies" }],
      ["preview.close", page1],
    ]);
  });

  test("the list has only the pages of T3's browser, and an old answer never wins", async () => {
    const answers: ((value: { sessions: object[] }) => void)[] = [];
    list = () => new Promise((done) => answers.push(done));
    const seen: string[][] = [];
    const stop = pages.watchPages("chat", (now: readonly BrowserPage[]) => seen.push(now.map((page) => page.id)), assert.fail);
    preview({ threadId: "chat" });
    preview({ threadId: "other" });
    assert.equal(answers.length, 1);
    answers[0]!({ sessions: [snapshot("old")] });
    await until(() => answers.length === 2, "the second read");
    answers[1]!({ sessions: [snapshot("new"), snapshot("desktop", { runtime: "desktop" })] });
    await until(() => seen.length === 1, "the list");
    assert.deepEqual(seen, [["new"]]);
    stateChanged("connected");
    await until(() => answers.length === 3, "a read after a lost connection");
    stop();
    answers[2]!({ sessions: [] });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(seen.length, 1);
  });

  test("a picture waits until the reader saw the one before it, and the token stays in the engine", async () => {
    const { session, events, socket } = await look();
    assert.equal(asked[0]!.authorization, "Bearer secret");
    assert.equal(asked[0]!.url, "/api/preview-stream/ws?threadId=chat&tabId=p1&maxWidth=800&maxHeight=600&paused=false");
    socket.send(JSON.stringify({ type: "control", canOperate: true, controller: "you", dialog: null }));
    socket.send(JSON.stringify({ type: "secretOfALaterVersion" }));
    socket.send(Buffer.from("jpeg"));
    socket.send(Buffer.alloc(0));
    await until(() => events.length === 3, "the pictures");
    assert.deepEqual(events.slice(1), [{ type: "frame", id: 1, data: Buffer.from("jpeg").toString("base64") }, { type: "frame", id: 2, data: "" }]);
    assert.deepEqual(said, []);
    await session.reply({ type: "seen", id: 1 });
    await session.reply({ type: "mouse", action: "down", x: 1, y: 2, button: "left", buttons: 1, clickCount: 1, modifiers: 0 });
    await session.reply({ type: "frameSize", width: 400, height: 300 });
    await until(() => said.length === 3, "the input");
    assert.deepEqual(said, [
      { type: "ack" },
      { type: "mouse", action: "down", x: 1, y: 2, button: "left", buttons: 1, clickCount: 1, modifiers: 0 },
      { type: "frameCap", maxWidth: 400, maxHeight: 300 },
    ]);
    await assert.rejects(session.reply({ type: "recording" } as never), { code: "invalid" });
    session.detach();
  });

  test("a broken stream opens again, and an answer to an old picture does not count there", async () => {
    const { session, events, socket } = await look();
    socket.send(Buffer.from("one"));
    await until(() => events.length === 1, "the picture");
    await session.reply({ type: "pause" });
    socket.close(1012);
    await until(() => sockets.length === 2, "the second stream");
    assert.match(asked[1]!.url, /paused=true/);
    sockets[1]!.send(Buffer.from("two"));
    await until(() => events.length === 3, "the second picture");
    said = [];
    await session.reply({ type: "seen", id: 1 });
    await session.reply({ type: "seen", id: 2 });
    await until(() => said.length > 0, "the answer");
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.deepEqual([events[1], said], [{ type: "connecting" }, [{ type: "ack" }]]);
    session.detach();
  });

  test("says why the page cannot be shown, and then stops", async () => {
    const cases = [
      [4404, null, { type: "ended", reason: "closed" }],
      [4500, { type: "unavailable", message: "T3 is installing its browser." }, { type: "ended", reason: "unavailable", message: "T3 is installing its browser." }],
      [4503, { type: "hostSetup", need: "libraries", command: "install them" }, { type: "ended", reason: "setup", need: "libraries", command: "install them" }],
    ] as const;
    for (const [code, message, expected] of cases) {
      const { session, events, socket } = await look();
      if (message) socket.send(JSON.stringify(message));
      socket.close(code);
      await until(() => events.length > 0, "the end");
      assert.deepEqual(events, [expected]);
      await assert.rejects(session.reply({ type: "takeControl" }), { code: "disconnected" });
    }
  });

  test("a download and the files for a page pass through the engine", async () => {
    assert.deepEqual(await pages.readDownload("chat", "p1", "d1"), { mimeType: "text/csv", base64: Buffer.from("a,b").toString("base64") });
    await pages.sendFiles({ chatId: "chat", pageId: "p1", chooserId: "c1", attachments: [{ name: "a.txt", mimeType: "text/plain", data: new TextEncoder().encode("hello") }] });
    assert.equal(asked[0]!.url, "/api/preview-stream/download?threadId=chat&tabId=p1&id=d1");
    assert.equal(asked[1]!.url, "/api/preview-stream/upload?threadId=chat&tabId=p1&chooser=c1");
    assert.match(asked[1]!.type!, /^multipart\/form-data; boundary=/);
    assert.match(asked[1]!.body, /name="file"; filename="a\.txt"[\s\S]*hello/);
    uploadStatus = 409;
    await assert.rejects(pages.sendFiles({ chatId: "chat", pageId: "p1", chooserId: "c1", attachments: [] }), { code: "refused" });
  });
});
