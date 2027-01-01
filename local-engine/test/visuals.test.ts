/** The pages on a real server, and the MCP apps on a server that this file imitates: the fake CLI has no MCP apps. */
import assert from "node:assert/strict";
import { mkdirSync, readdirSync, writeFileSync } from "node:fs";
import { createServer, type RequestListener, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { gzipSync } from "node:zlib";
import type { Context } from "../src/context.ts";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { LocalChatError } from "../src/types.ts";
import { createVisuals } from "../src/visuals.ts";
import { FAKE_ACCOUNT, startTestSidecar, watch } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
let folder: string;
let baseDir: string;

before(async () => {
  const started = await startTestSidecar();
  sidecar = started.sidecar;
  baseDir = started.baseDir;
  folder = join(baseDir, "project");
  mkdirSync(folder);
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

test("a page that the agent drew comes back as HTML, live and after a reload", async () => {
  await chat.threads.create({ id: "draw", folder, title: "Draw", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  const live = watch(chat, "draw");
  const input = Buffer.from(JSON.stringify({ html: "<!doctype html><html><body><p>Hello chart</p></body></html>", title: "Sales", height: 240 })).toString("base64");
  await chat.turns.send("draw", { messageId: "draw-m1", text: `[[t3:html_render ${input}]]` });
  await chat.approvals.answerApproval("draw", { requestId: (await live.frame("pending_approval")).id, decision: "accept" });
  const end = await live.frame("tool_end");
  assert.equal(end.status, "ok", JSON.stringify(end));
  assert.equal(end.visual, "html");
  await live.frame("turn_end");

  const again = await watch(chat, "draw").frame("tool_end");
  assert.equal(again.visual, "html");

  const page = await chat.visuals.open("draw", end.id);
  assert.ok(page.kind === "html");
  assert.deepEqual([page.title, page.height], ["Sales", 240]);
  assert.match(page.html, /Hello chart/);
  assert.match(page.html, /<style id="t3-theme">/, "the page takes the colours of Skynet after this style");
  assert.ok(!JSON.stringify(page).includes(sidecar.httpBaseUrl), "no address of the server");

  // T3 reads the text of a page with a headless Chrome and keeps it in this file. The tests start no browser.
  const pages = readdirSync(baseDir, { recursive: true, encoding: "utf8" }).filter((path) => path.includes("attachments") && path.endsWith(".html"));
  assert.equal(pages.length, 1);
  writeFileSync(join(baseDir, `${pages[0]}.txt`), "Hello chart");
  assert.deepEqual(await chat.threads.find("draw", "hello chart"), [end.id], "the find bar of Skynet marks the page by its call");

  await assert.rejects(chat.visuals.open("draw", "nothing"));
  await assert.rejects(chat.visuals.open("no-chat", end.id), { code: "not_found" });
  // The call is a page and not an app, so the app calls refuse it.
  await assert.rejects(chat.visuals.toolInfo("draw", end.id, "x"), (error: LocalChatError) => error.code === "refused" && typeof error.reason === "string");
});

const APP = {
  attachmentId: "a-1", server: "maps", tool: "show", resourceUri: "ui://maps/show",
  csp: { connectDomains: ["https://tiles.example.com", "http://localhost:8000", "wss://127.0.0.1:3773"], frameDomains: ["http://*.localhost"] },
  permissions: { camera: {}, clipboardWrite: {} },
};

const plainPage: RequestListener = (_request, response) => void response.end("<!doctype html><p>map</p>");

async function imitated(item: object, fail?: unknown, page = plainPage) {
  const server: Server = createServer(page);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const calls: Array<{ tag: string; input: Record<string, unknown> }> = [];
  const context = {
    shell: { ready: async () => {}, thread: () => ({}) },
    connection: {
      http: { baseUrl: `http://127.0.0.1:${(server.address() as AddressInfo).port}` },
      call: async (tag: string, input: Record<string, unknown>) => {
        calls.push({ tag, input });
        if (tag.endsWith("getTurnItem")) return { item };
        if (tag.endsWith("createUrl")) return { relativeUrl: "/page" };
        if (fail) throw fail;
        return { content: [] };
      },
    },
  } as unknown as Context;
  return { visuals: createVisuals(context), calls, stop: () => server.close() };
}

test("an app gets a new proof, and no way to the servers of this computer", async () => {
  const { visuals, stop } = await imitated({ type: "dynamic_tool", toolName: "mcp__maps__show", input: { city: "Haifa" }, output: { t3McpApp: APP, result: { content: [] } } });
  try {
    const app = await visuals.open("c", "i");
    assert.ok(app.kind === "app");
    assert.deepEqual([app.server, app.tool, app.arguments, app.result, app.clipboardWrite], ["maps", "show", { city: "Haifa" }, { content: [] }, true]);
    assert.deepEqual(app.csp, { connectDomains: ["https://tiles.example.com"], frameDomains: [] });
    assert.ok(!/localhost|127\.0\.0\.1/.test(app.html));
    // The screen asks the user for these. The page itself has none of them.
    assert.deepEqual(app.deviceRights, ["camera"]);
    assert.deepEqual(app.localAddresses, ["http://localhost:8000", "wss://127.0.0.1:3773", "http://*.localhost"]);
    assert.ok(app.html.indexOf("Content-Security-Policy") < app.html.indexOf("<script"), "the policy comes before each script");
    assert.ok(app.html.includes(app.proof));
    const allowed = await visuals.open("c", "i", true);
    assert.ok(allowed.kind === "app");
    assert.deepEqual(allowed.csp, APP.csp);
    assert.match(allowed.html, /connect-src https:\/\/tiles\.example\.com http:\/\/localhost:8000/);
    const next = await visuals.open("c", "i");
    assert.ok(next.kind === "app" && next.proof !== app.proof);
  } finally {
    stop();
  }
});

test("an app loads from the plain http origins that it declares, and from no other address", async () => {
  const csp = { connectDomains: ["http://data.example.com:8080", "ws://data.example.com:8080"], resourceDomains: ["http://cdn.example.com"], frameDomains: ["http://192.168.1.20"] };
  const { visuals, stop } = await imitated({ type: "dynamic_tool", toolName: "mcp__maps__show", input: {}, output: { t3McpApp: { ...APP, csp } } });
  const app = await visuals.open("c", "i").finally(stop);
  assert.ok(app.kind === "app");
  const policy = /http-equiv="Content-Security-Policy" content="([^"]+)"/.exec(app.html)?.[1] ?? "";
  const hosts = Object.fromEntries(policy.split(";").map((part) => part.trim().split(/\s+/)).map(([kind, ...sources]) => [kind, sources.filter((source) => !source.startsWith("'") && !["data:", "blob:"].includes(source))]));
  assert.match(policy, /default-src 'none'/);
  // A scheme alone, as `http:`, would open each address of this computer and of its network.
  assert.deepEqual(hosts["connect-src"], csp.connectDomains);
  assert.deepEqual(hosts["script-src"], csp.resourceDomains);
  assert.deepEqual(hosts["img-src"], csp.resourceDomains);
  assert.deepEqual(hosts["frame-src"], csp.frameDomains);
  assert.deepEqual([...new Set(Object.values(hosts).flat())].sort(), Object.values(csp).flat().sort());
});

test("an app that declares no address gets none", async () => {
  const { csp: _csp, ...plain } = APP;
  const { visuals, stop } = await imitated({ type: "dynamic_tool", toolName: "mcp__maps__show", input: {}, output: { t3McpApp: plain } });
  const app = await visuals.open("c", "i").finally(stop);
  assert.ok(app.kind === "app");
  const policy = /http-equiv="Content-Security-Policy" content="([^"]+)"/.exec(app.html)?.[1] ?? "";
  assert.match(policy, /default-src 'none'/);
  assert.doesNotMatch(policy, /https?:|wss?:/);
});

test("each way to write this computer counts as this computer", async () => {
  const connectDomains = ["http://2130706433:3", "http://0x7f.1", "http://0", "ws://app.localhost:1"];
  // T3 reads no address of this form, so it never gets to the policy.
  const unread = ["http://[::1]:8000", "http://localhost.:80"];
  const { visuals, stop } = await imitated({ type: "dynamic_tool", toolName: "mcp__maps__show", input: {}, output: { t3McpApp: { ...APP, csp: { connectDomains: [...connectDomains, ...unread] } } } });
  const app = await visuals.open("c", "i").finally(stop);
  assert.ok(app.kind === "app");
  assert.deepEqual(app.csp, { connectDomains: [] });
  assert.deepEqual(app.localAddresses, connectDomains);
});

test("a call that names another server is no app", async () => {
  const { visuals, stop } = await imitated({ type: "dynamic_tool", toolName: "mcp__other__show", input: {}, output: { t3McpApp: APP } });
  await assert.rejects(visuals.open("c", "i"), { code: "not_found" }).finally(stop);
});

test("the calls of an app name its chat and its item, and keep the reason of a failure", async () => {
  const good = await imitated({});
  await good.visuals.callTool("c", "i", "zoom", { by: 2 });
  await good.visuals.readResource("c", "i", "ui://maps/icon");
  await good.visuals.updateModelContext("c", "i", {});
  good.stop();
  assert.deepEqual(good.calls.map((call) => call.input), [
    { threadId: "c", itemId: "i", name: "zoom", arguments: { by: 2 } },
    { threadId: "c", itemId: "i", uri: "ui://maps/icon" },
    { threadId: "c", itemId: "i", conversationThreadId: "c" },
  ]);
  const bad = await imitated({}, new LocalChatError("refused", "No.", { t3Tag: "McpAppRequestError", cause: { reason: "session-stopped" } }));
  await assert.rejects(bad.visuals.callTool("c", "i", "zoom", {}), { code: "refused", reason: "session-stopped" }).finally(bad.stop);
});

test("a compressed page that grows over the limit is refused", async () => {
  const body = gzipSync(Buffer.alloc(26 * 1024 * 1024, "a"));
  const app = { type: "dynamic_tool", toolName: "mcp__maps__show", input: {}, output: { t3McpApp: APP, result: { content: [] } } };
  const { visuals, stop } = await imitated(app, undefined, (_request, response) => void response.writeHead(200, { "content-encoding": "gzip", "content-length": body.length }).end(body));
  try {
    await assert.rejects(visuals.open("c", "i"), { code: "refused", reason: "too_large" });
  } finally {
    stop();
  }
});

test("T3 keeps the colors of the app for a chat while the watch is open, and refuses a text that is no color", async () => {
  const dark = { appearance: "dark", colors: { "--background": "#1d1b1b", "--warning-surface": "rgba(154, 101, 16, 0.1)" } } as const;
  const stop = await new Promise<() => void>((resolve, reject) => {
    const end = chat.visuals.watchTheme("draw", dark, () => resolve(end), reject);
  });
  stop();
  await assert.rejects(new Promise((resolve, reject) => void chat.visuals.watchTheme("draw", { appearance: "dark", colors: { "--background": "url(http://127.0.0.1/)" } }, resolve, reject)));

  const asked: unknown[] = [];
  let open = 0;
  const connection = { subscribe: (tag: string, input: () => unknown) => (asked.push(tag, input()), (open += 1), () => void (open -= 1)) };
  const end = createVisuals({ connection } as unknown as Context).watchTheme("draw", dark, () => {}, () => {});
  assert.deepEqual([asked, open], [["subscribeHtmlPreviewTheme", { threadId: "draw", theme: dark }], 1]);
  end();
  assert.equal(open, 0);
});
