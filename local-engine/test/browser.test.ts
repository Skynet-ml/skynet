/** The browser channel between a real T3 server and a fake desktop app. No browser starts: the test never attaches a page. */
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Duplex } from "node:stream";
import { after, before, test } from "node:test";
import { isDeepStrictEqual, promisify } from "node:util";
import { T3Connection } from "../src/connection.ts";
import { BrowserHost, openLocalChat, startSidecar, type LocalChat, type Sidecar } from "../src/index.ts";
import { WS_METHODS } from "../src/t3.ts";
import type { BrowserPage } from "../src/types.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";

type Line = Record<string, unknown> & { type: string };
const token = "t".repeat(32);
const folder = mkdtempSync(join(tmpdir(), "browser-"));
const file = join(folder, "agent-browser.json");
const lines: Line[] = [];
let app: Server;
let socket: Duplex | undefined;
let options: ReturnType<typeof sidecarOptions>;
let sidecar: Sidecar;
let host: BrowserHost;
let chat: LocalChat;
let t3: T3Connection;
let chatId: string;

/** Waits for a line of the engine, and takes it and the lines before it away. */
async function line(type: string, fits: (line: Line) => boolean = () => true): Promise<Line> {
  for (let i = 0; i < 400; i += 1) {
    const at = lines.findIndex((one) => one.type === type && fits(one));
    if (at >= 0) return lines.splice(0, at + 1).at(-1)!;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  throw new Error(`No ${type}. Got ${JSON.stringify(lines)}`);
}
const say = (value: unknown) => socket!.write(`${JSON.stringify(value)}\n`);
const sessions = async () => (await t3.call(WS_METHODS.previewList, { threadId: chatId as never })).sessions;
async function until(test: () => Promise<boolean>, what: string) {
  for (let i = 0; i < 400; i += 1) {
    if (await test()) return;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  throw new Error(what);
}

async function pairingToken({ http }: T3Connection, body: object): Promise<string> {
  const answer = await fetch(`${http.baseUrl}/api/auth/pairing-token`, {
    method: "POST",
    headers: { authorization: http.authorization, "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  assert.equal(answer.status, 200, await answer.clone().text());
  return ((await answer.json()) as { credential: string }).credential;
}

before(async () => {
  app = createServer((_request, response) => response.writeHead(404).end());
  app.on("upgrade", (request, next: Duplex) => {
    assert.equal(request.url, "/preview-host");
    assert.equal(request.headers.authorization, `Bearer ${token}`);
    next.write("HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: skynet-preview-host\r\n\r\n");
    next.on("error", () => {});
    let rest = "";
    next.on("data", (chunk: Buffer) => {
      const parts = (rest + chunk.toString("utf8")).split("\n");
      rest = parts.pop()!;
      lines.push(...parts.map((part) => JSON.parse(part) as Line));
    });
    socket = next;
  });
  await new Promise<void>((resolve) => app.listen(0, "127.0.0.1", resolve));
  host = new BrowserHost(file);
  options = sidecarOptions(makeBaseDir());
  sidecar = await startSidecar({ ...options, browserChannel: true });
  host.attach(sidecar.browser!);
  // One token gives one session, so the second client gets its own token before the chat takes the first one.
  const { httpBaseUrl, bootstrapToken: credential } = sidecar;
  const starter = await T3Connection.connect({ httpBaseUrl, credential });
  t3 = await T3Connection.connect({ httpBaseUrl, credential: await pairingToken(starter, {}) });
  await starter.close();
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken, browserHost: host, server: options });
  // The app starts after the engine, so the engine must look for it again.
  writeFileSync(file, JSON.stringify({ url: `http://127.0.0.1:${(app.address() as AddressInfo).port}`, token, pid: 1 }));
  await line("host.hello");
});
after(async () => {
  host?.close();
  await t3?.close();
  await chat?.close();
  await sidecar?.stop();
  app?.closeAllConnections();
  app?.close();
});

test("the agent opens a tab in the app, and the commands and events pass both ways", async () => {
  const project = mkdtempSync(join(folder, "project-"));
  chatId = "browser-chat";
  await chat.threads.create({ id: chatId, folder: project, title: "t", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  const opened = await t3.call(WS_METHODS.previewOpen, { threadId: chatId as never, url: "http://localhost:3999", runtime: "server" });
  const offered = await line("host.open");
  assert.equal(offered.chat, chatId);
  assert.equal(offered.threadId, chatId);
  assert.equal(offered.tabId, opened.tabId);
  assert.equal(offered.page, undefined);
  // T3 loads the address only through the page of the app: it asks for it over the debugger protocol.
  say({ type: "attached", threadId: chatId, tabId: opened.tabId, webContentsId: 1, targetInfo: { targetId: "page-1", type: "page", title: "", url: "about:blank", attached: true, canAccessOpener: false } });
  const command = await line("cdp");
  assert.equal(command.tabId, opened.tabId);
  await t3.call(WS_METHODS.previewClose, { threadId: chatId as never, tabId: opened.tabId });
  await line("host.close", (one) => one.tabId === opened.tabId);
});

test("a page of the user becomes a tab of its chat, and closes with the page", async () => {
  say({ type: "host.adopt", threadId: chatId, page: "own-page" });
  const offered = await line("host.open", (one) => one.page === "own-page");
  assert.ok((await sessions()).some((one) => one.tabId === offered.tabId));
  say({ type: "host.closed", threadId: chatId, tabId: offered.tabId });
  await until(async () => !(await sessions()).some((one) => one.tabId === offered.tabId), "the tab stays open");
});

test("the app gets its tabs again after a new start", async () => {
  const opened = await t3.call(WS_METHODS.previewOpen, { threadId: chatId as never, url: "http://localhost:3999", runtime: "server" });
  await line("host.open", (one) => one.tabId === opened.tabId);
  socket!.destroy();
  await line("host.open", (one) => one.tabId === opened.tabId);
  await t3.call(WS_METHODS.previewClose, { threadId: chatId as never, tabId: opened.tabId });
});

test("a damaged line from the app does not stop the engine", async () => {
  socket!.write('{"type":"host.closed"\n');
  say({ type: "host.adopt", threadId: chatId, page: "after-damage" });
  const offered = await line("host.open", (one) => one.page === "after-damage");
  say({ type: "host.closed", threadId: chatId, tabId: offered.tabId });
  await until(async () => !(await sessions()).some((one) => one.tabId === offered.tabId), "the tab stays open");
});

test("a new size, zoom or colour of the agent's tab reaches the app", async () => {
  const opened = await t3.call(WS_METHODS.previewOpen, { threadId: chatId as never, url: "http://localhost:3999", runtime: "server" });
  const tab = { threadId: chatId as never, tabId: opened.tabId };
  const first = await line("host.open", (one) => one.tabId === opened.tabId);
  assert.deepEqual([first.viewport, first.zoom, first.colorScheme], [null, 1, "system"]);
  await t3.call(WS_METHODS.previewResize, { ...tab, viewport: { _tag: "freeform", width: 390, height: 844 } });
  await line("host.open", (one) => one.tabId === opened.tabId && isDeepStrictEqual(one.viewport, { width: 390, height: 844 }));
  await t3.call(WS_METHODS.previewAdjust, { ...tab, colorScheme: "dark", zoomFactor: 1.5 });
  const last = await line("host.open", (one) => one.tabId === opened.tabId && one.colorScheme === "dark");
  assert.deepEqual([last.viewport, last.zoom], [{ width: 390, height: 844 }, 1.5]);
  await t3.call(WS_METHODS.previewClose, tab);
});

test("the app hears each new request to show a tab one time, and whether the agent asked for it itself", async () => {
  // Only T3's own agent tools ask this, so a small connection stands in for T3 here.
  const got: Line[] = [];
  const own = createServer();
  own.on("upgrade", (_request, next: Duplex) => {
    next.write("HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: skynet-preview-host\r\n\r\n");
    next.on("error", () => {});
    next.on("data", (chunk: Buffer) => got.push(...chunk.toString("utf8").trim().split("\n").map((part) => JSON.parse(part) as Line)));
  });
  await new Promise<void>((resolve) => own.listen(0, "127.0.0.1", resolve));
  const control = join(folder, "show.json");
  writeFileSync(control, JSON.stringify({ url: `http://127.0.0.1:${(own.address() as AddressInfo).port}`, token, pid: 1 }));
  let event: (value: unknown) => void = () => {};
  const connection = { state: "connected", onState: () => () => {}, subscribe: (_method: string, _input: unknown, on: typeof event) => ((event = on), () => {}) };
  const second = new BrowserHost(control);
  try {
    second.open({ connection, shell: { onChange: () => () => {} } } as never, {} as never, async () => true);
    await until(async () => got.some((one) => one.type === "host.hello"), "no hello");
    const tell = (type: string, more = {}) => event({ type, threadId: "c", tabId: "t", snapshot: { threadId: "c", tabId: "t", runtime: "server", reveal: false, ...more } });
    const ask = (request: string, force: boolean) => tell("navigated", { reveal: true, revealRequest: { id: request, force } });
    tell("opened");
    tell("navigated");
    ask("one", false);
    ask("two", true);
    ask("two", true);
    ask("three", true);
    const opens = () => got.filter((one) => one.type === "host.open").map((one) => [one.reveal, one.asked]);
    await until(async () => opens().length >= 4, `only ${JSON.stringify(opens())}`);
    assert.deepEqual(opens(), [[false, false], [true, false], [true, true], [true, true]]);
  } finally {
    second.close();
    own.closeAllConnections();
    own.close();
  }
});

test("the agent access has one choice for all and one for each project", async () => {
  const project = mkdtempSync(join(folder, "access-"));
  assert.deepEqual(await chat.browser.agentAccess(), { on: true, folder: null });
  await chat.browser.setAgentAccess({ on: false, folder: project });
  assert.deepEqual(await chat.browser.agentAccess(project), { on: true, folder: false });
  await chat.browser.setAgentAccess({ on: null, folder: project });
  assert.deepEqual(await chat.browser.agentAccess(project), { on: true, folder: null });
  await chat.browser.setAgentAccess({ on: false });
  assert.equal((await chat.browser.agentAccess()).on, false);
  await chat.browser.setAgentAccess({ on: true });
});

test("the profiles reach T3, and T3 refuses a server that it did not find", async () => {
  await chat.browser.report({ profiles: [{ id: "default", name: "Personal", kind: "persistent" }], defaultProfileId: "default", recordingFrameRate: 30, linkTarget: "app" });
  await assert.rejects(chat.browser.stopServer(2 ** 22 - 1, 1));
});

test("the data of a profile goes away, and the data of another profile stays", async () => {
  const profiles = join(options.baseDir!, "userdata", "server-browser", "profiles");
  for (const id of ["default", "work"]) {
    mkdirSync(join(profiles, id), { recursive: true });
    writeFileSync(join(profiles, id, "Cookies"), "made up");
  }
  await chat.browser.clearProfile("default");
  assert.deepEqual([existsSync(join(profiles, "default")), existsSync(join(profiles, "work", "Cookies"))], [false, true]);
  await assert.rejects(async () => chat.browser.clearProfile(""), { code: "refused" });
});

/** No view opens here: a view starts the browser of T3, and the first one downloads it. */
test("a page for a screen with no desktop app opens in T3, changes and closes", async () => {
  let pages: readonly BrowserPage[] = [];
  const stop = chat.browser.watchPages(chatId, (next) => { pages = next; }, () => {});
  try {
    const opened = await chat.browser.openPage({ chatId, size: { width: 390, height: 844 }, zoom: 1.25 });
    const mine = () => pages.find((page) => page.id === opened.id);
    await until(async () => mine()?.size?.width === 390 && mine()?.zoom === 1.25, `no page in ${JSON.stringify(pages)}`);
    await chat.browser.resizePage(chatId, opened.id, null);
    await chat.browser.adjustPage(chatId, opened.id, { colorScheme: "dark" });
    await until(async () => mine()?.size === null && mine()?.colorScheme === "dark", `no change in ${JSON.stringify(pages)}`);
    await chat.browser.closePage(chatId, opened.id);
    await until(async () => !mine(), "the page stays");
  } finally {
    stop();
  }
});

test("the command `t3 browser open` shows a page in the browser of its chat, or in the user's browser as the setting says", async () => {
  // Nothing may open on the computer that runs the test: the only programs in the PATH are these two.
  const bin = join(options.baseDir, "fake-bin");
  const opened = join(options.baseDir, "opened.txt");
  mkdirSync(bin);
  writeFileSync(join(bin, "open"), `#!/bin/sh\necho "$@" >> '${opened}'\n`, { mode: 0o700 });
  writeFileSync(join(bin, "t3"), '#!/bin/sh\necho "own $@"\n', { mode: 0o700 });
  const program = join(options.baseDir, "t3-program");
  const [command, ...wrapper] = options.wrapper!;
  const env = { ...options.env, PATH: `${program}:${bin}`, T3CODE_THREAD_ID: chatId };
  const run = (...args: string[]) => promisify(execFile)(command!, [...wrapper, join(program, "t3"), ...args], { env, timeout: 60_000 });
  const report = { profiles: [{ id: "default", name: "Personal", kind: "persistent" }], defaultProfileId: "default", recordingFrameRate: 30 } as const;

  await chat.browser.report({ ...report, linkTarget: "app" });
  assert.match((await run("browser", "open", "http://localhost:3999/a?b=1&c=2")).stderr, /Opened in/);
  // A late line about the tab of an earlier test can still come, but it does not ask to show the tab.
  const shown = await line("host.open", (one) => one.chat === chatId && one.reveal === true);
  assert.equal((await sessions()).some((one) => one.tabId === shown.tabId), true);
  assert.equal(existsSync(opened), false);
  await t3.call(WS_METHODS.previewClose, { threadId: chatId as never, tabId: shown.tabId as never });

  await chat.browser.report({ ...report, linkTarget: "system" });
  await run("browser", "open", "http://localhost:3999/system");
  await until(async () => existsSync(opened) && readFileSync(opened, "utf8") !== "", "the user's browser did not open");
  assert.match(readFileSync(opened, "utf8"), /^http:\/\/localhost:3999\/system/);
  assert.equal((await sessions()).some((one) => JSON.stringify(one).includes("/system")), false);

  assert.equal((await run("serve", "a b")).stdout, "own serve a b\n");
  rmSync(join(bin, "t3"));
  await assert.rejects(run("serve"), { code: 127 });
});
