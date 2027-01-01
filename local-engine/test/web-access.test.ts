/** Skynet's web screens for a paired browser: a real T3 server pairs, lists and revokes it. The app's frontend and backend are fakes. */
import assert from "node:assert/strict";
import { createServer, request as httpRequest, type IncomingHttpHeaders, type IncomingMessage, type RequestListener, type Server } from "node:http";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { connect, type AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, describe, test } from "node:test";
import { AuthStandardClientScopes } from "../src/t3.ts";
import { openLocalChat, startSidecar, type LocalChat, type PhoneAccessState, type Sidecar } from "../src/index.ts";
import type { BrowserAccess } from "../src/exposure.ts";
import { openWebScreens, serveOnTailscale, startWebAccess, type WebAccess, type WebTarget } from "../src/web-access.ts";
import { webPortOf } from "../src/web-port.ts";
import { makeBaseDir, serverWithPages, sidecarOptions } from "./harness.ts";

const SECRET = "gateway-secret-".padEnd(43, "x");
const HTML = "text/html,application/xhtml+xml";

interface Asked { readonly method: string; readonly url: string; readonly headers: IncomingHttpHeaders; readonly body: string }
interface Answer { readonly status: number; readonly headers: IncomingHttpHeaders; readonly body: string }

const servers: Server[] = [];
async function serve(listener: RequestListener): Promise<string> {
  const server = createServer(listener);
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
}
async function recorder(asked: Asked[], answer: RequestListener): Promise<string> {
  return serve(async (request, response) => {
    let body = "";
    for await (const chunk of request) body += String(chunk);
    asked.push({ method: request.method!, url: request.url!, headers: request.headers, body });
    answer(request, response);
  });
}

async function until<T>(find: () => T | undefined | false, what: string): Promise<T> {
  for (let tries = 0; tries < 200; tries++) {
    const value = find();
    if (value) return value;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  assert.fail(what);
}

/** A request with full control of its headers, as a browser or a stranger sends it. */
function open(port: number, path: string, { method = "GET", headers = {}, body }: { method?: string; headers?: Record<string, string>; body?: string } = {}): Promise<IncomingMessage> {
  return new Promise((resolve, reject) => {
    const request = httpRequest({ host: "127.0.0.1", port, path, method, agent: false, headers: { ...(body === undefined ? {} : { "content-length": String(Buffer.byteLength(body)) }), ...headers } }, resolve);
    request.once("error", reject);
    request.end(body);
  });
}
async function ask(...args: Parameters<typeof open>): Promise<Answer> {
  const response = await open(...args);
  let body = "";
  for await (const chunk of response.setEncoding("utf8")) body += chunk;
  return { status: response.statusCode!, headers: response.headers, body };
}

after(() => {
  for (const server of servers) {
    server.closeAllConnections();
    server.close();
  }
});

describe("with a real T3 server", () => {
  let sidecar: Sidecar;
  let chat: LocalChat;
  let target: WebTarget;
  let web: WebAccess;
  let origin: string;
  let state: PhoneAccessState | undefined;
  const pages: Asked[] = [];
  const api: Asked[] = [];
  const log: string[] = [];

  before(async () => {
    sidecar = await startSidecar({ ...sidecarOptions(makeBaseDir()), entry: await serverWithPages() });
    chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    chat.phoneAccess.watch((next) => { state = next; }, (error) => assert.fail(error));
    target = {
      secret: SECRET,
      pages: await recorder(pages, (request, response) => {
        if (request.url === "/moved") return void response.writeHead(307, { location: "/chat" }).end();
        response.writeHead(200, { "content-type": "text/html", "set-cookie": "authjs.session-token=full; Path=/" }).end("the screens");
      }),
      api: await recorder(api, (request, response) => {
        response.writeHead(200, { "content-type": "application/json", "access-control-allow-origin": "*" });
        if (request.url === "/live") response.write("{}\n");
        else if (request.url === "/quiet") response.flushHeaders();
        else response.end("{}");
      }),
    };
    web = await startWebAccess({ target, engine: sidecar.httpBaseUrl, host: "127.0.0.1", port: 0, names: () => ["mac.tail.ts.net"], log: (line) => log.push(line) });
    origin = `http://127.0.0.1:${web.port}`;
  });
  after(async () => {
    await web?.close();
    await chat?.close();
    await sidecar?.stop();
  });

  const codeOf = async () => new URLSearchParams(new URL((await chat.phoneAccess.createLink({ address: sidecar.httpBaseUrl, scopes: AuthStandardClientScopes })).url).hash.slice(1)).get("token")!;
  const signIn = (credential: string, headers: Record<string, string> = {}, port = web.port) =>
    ask(port, "/pair", { method: "POST", headers: { origin: `http://127.0.0.1:${port}`, "content-type": "application/json", ...headers }, body: JSON.stringify({ credential }) });
  const pair = async (port = web.port) => {
    const answer = await signIn(await codeOf(), {}, port);
    assert.equal(answer.status, 200, answer.body);
    return { cookie: answer.headers["set-cookie"]![0]!.split(";")[0]! };
  };
  const forget = () => { pages.length = 0; api.length = 0; };

  test("a stranger reaches no screen and no data", async () => {
    forget();
    const page = await ask(web.port, "/chat", { headers: { accept: HTML } });
    assert.equal(page.status, 401);
    assert.match(page.body, /skynet-browser\.js/);
    assert.match(String(page.headers["content-security-policy"]), /frame-ancestors 'none'/);
    for (const headers of [{}, { cookie: `skynet_paired_${web.port}=${"a".repeat(64)}` }, { cookie: `skynet_paired_${web.port}=x%0d%0ay` }, { authorization: `Bearer ${"a".repeat(64)}` }]) {
      assert.equal((await ask(web.port, "/_api/local/engine/status", { headers })).status, 401);
      assert.equal((await ask(web.port, "/_next/static/app.js", { headers })).status, 401);
      assert.equal((await ask(web.port, "/_api/local/engine/v1/threads/list", { method: "POST", headers: { origin, ...headers }, body: "{}" })).status, 401);
    }
    // The sign-in library of the pages reads this as "signed out".
    assert.deepEqual(await ask(web.port, "/api/auth/session").then(({ status, body }) => [status, body]), [200, "null"]);
    assert.equal((await ask(web.port, "/pair", { headers: { accept: HTML } })).status, 200);
    assert.equal((await ask(web.port, "/skynet.css")).status, 200);
    assert.deepEqual([pages, api], [[], []]);
    assert.equal((await signIn("MADEUP123456")).status, 401);
    assert.equal((await ask(web.port, "/pair", { method: "POST", headers: { origin }, body: "no json" })).status, 400);
    assert.equal((await ask(web.port, "/pair", { method: "POST", headers: { origin }, body: "x".repeat(5000) })).status, 413);
  });

  test("a code signs one browser in, and the app gets the scopes but no token", async () => {
    forget();
    const code = await codeOf();
    const first = await signIn(code, { "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)" });
    assert.equal(first.status, 200);
    assert.equal(first.body, "{}", "the token is only in the cookie");
    const [set] = first.headers["set-cookie"]!;
    assert.match(set!, /; Path=\/; HttpOnly; SameSite=Lax; Max-Age=\d+$/);
    assert.equal((await signIn(code)).status, 401, "one use only");
    const headers = { cookie: `${set!.split(";")[0]}; app_locale=he; authjs.session-token=stolen` };

    const page = await ask(web.port, "/chat?x=1", { headers: { ...headers, accept: HTML, "x-forwarded-host": "evil.invalid", "x-skynet-paired": "mine" } });
    assert.deepEqual([page.status, page.body, page.headers["set-cookie"]], [200, "the screens", undefined]);
    assert.deepEqual([pages[0]!.url, pages[0]!.headers.cookie, pages[0]!.headers["x-skynet-paired"], pages[0]!.headers["x-forwarded-host"]], ["/chat?x=1", "app_locale=he", "1", undefined]);
    assert.ok(String(pages[0]!.headers["x-skynet-paired-scopes"]).split(" ").includes("orchestration:operate"), "the page knows what its pairing may do");
    assert.ok(!JSON.stringify(pages).includes(SECRET), "the pages do not get the secret");
    assert.equal((await ask(web.port, "/moved", { headers })).headers.location, "/chat");

    const sent = await ask(web.port, "/_api/local/engine/turns?a=b", { method: "POST", headers: { ...headers, origin, authorization: "Bearer mine", "x-skynet-paired-scopes": "made:up" }, body: '{"text":"Hi"}' });
    assert.equal(sent.status, 200);
    assert.equal(sent.headers["content-security-policy"], "sandbox");
    assert.equal(sent.headers["access-control-allow-origin"], undefined);
    const [asked] = api;
    assert.deepEqual([asked!.method, asked!.url, asked!.body, asked!.headers.cookie, asked!.headers.authorization], ["POST", "/local/engine/turns?a=b", '{"text":"Hi"}', undefined, undefined]);
    assert.equal(asked!.headers["x-skynet-paired"], SECRET);
    const scopes = String(asked!.headers["x-skynet-paired-scopes"]).split(" ");
    assert.ok(scopes.includes("orchestration:read") && scopes.includes("orchestration:operate"));
    assert.ok(!scopes.includes("made:up"), "only T3 names the scopes");

    const device = await until(() => state?.devices.find(({ connected }) => connected), "the browser is in the list of devices");
    assert.equal(device.kind, "mobile");
    await chat.phoneAccess.revokeAllDevices();
  });

  test("another site, another name and a strange request are refused, also with the cookie", async () => {
    const own = await pair();
    forget();
    const status = async (...[path, options]: [string, Parameters<typeof open>[2]?]) => (await ask(web.port, path, { ...options, headers: { ...own, ...options?.headers } })).status;
    const write = { method: "POST", body: "{}" };
    // DNS rebinding: the name of another site that points at this computer.
    for (const host of ["evil.invalid", `evil.invalid:${web.port}`, "127.0.0.1.evil.invalid", "user@127.0.0.1", "localhost.evil.invalid"]) assert.equal(await status("/chat", { headers: { host } }), 421, host);
    for (const host of [`localhost:${web.port}`, "192.168.1.5", "[fe80::1]:48200", "mac.tail.ts.net"]) assert.equal(await status("/chat", { headers: { host } }), 200, host);
    for (const foreign of ["https://evil.invalid", "null", "http://127.0.0.1:1", ""]) assert.equal(await status("/_api/x", { ...write, headers: { origin: foreign } }), 403, foreign);
    assert.equal(await status("/_api/x", write), 403, "a write without an origin");
    for (const site of ["cross-site", "same-site"]) {
      assert.equal(await status("/_api/x", { headers: { "sec-fetch-site": site, "sec-fetch-mode": "cors" } }), 403);
      assert.equal(await status("/chat", { headers: { "sec-fetch-site": site, "sec-fetch-mode": "navigate", "sec-fetch-dest": "iframe" } }), 403);
    }
    for (const path of ["//evil.invalid/x", "/%5fapi/x", "/_api/..%2fx", "/a\\b", "/x%2f%2fy", "/%zz"]) assert.equal(await status(path), 400, path);
    for (const path of ["/api/account-link", "/api/auth/csrf", "/api/auth/callback/local", "/API/x", "/api"]) assert.equal(await status(path), 403, path);
    assert.equal(await status("/api/auth/session", { ...write, headers: { origin } }), 405);
    assert.equal(await status("/_api/x", { method: "POST", headers: { origin, "transfer-encoding": "chunked" } }), 411);
    assert.equal(api.length, 0);
    assert.equal(pages.length, 4, "only the four good names");
    assert.equal(await status("/_api/../api/account-link"), 403, "the rules see the path that the app gets");
    assert.equal(await status("/_api/%2e%2e/chat"), 200);
    assert.deepEqual([pages.at(-1)!.url, api.length], ["/chat", 0]);

    const upgraded = connect(web.port, "127.0.0.1");
    upgraded.on("error", () => {});
    upgraded.write(`GET /_api/x HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: ${own.cookie}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n`);
    await new Promise((resolve) => upgraded.once("close", resolve));
    assert.equal(api.length, 0, "no socket goes through");
    await chat.phoneAccess.revokeAllDevices();
  });

  test("a revoke ends the open answers of that browser at once, and only of that one", async () => {
    const [lost, kept] = [await pair(), await pair()];
    const ended: string[] = [];
    const follow = async (name: string, headers: Record<string, string>, path: string) => {
      const response = await open(web.port, `/_api${path}`, { headers });
      assert.equal(response.statusCode, 200);
      response.on("error", () => {});
      response.once("close", () => ended.push(name));
      response.resume();
    };
    await follow("lost", lost, "/live");
    await follow("lost", lost, "/quiet");
    const device = await until(() => state?.devices.find(({ connected }) => connected), "the first browser is connected");
    await follow("kept", kept, "/live");
    await until(() => state?.devices.filter(({ connected }) => connected).length === 2, "both browsers are connected");
    await chat.phoneAccess.revokeDevice(device.id);
    await until(() => ended.length === 2, "the open answers end");
    assert.deepEqual(ended, ["lost", "lost"]);
    forget();
    assert.equal((await ask(web.port, "/_api/x", { headers: lost })).status, 401);
    assert.equal((await ask(web.port, "/_api/x", { headers: kept })).status, 200);
    assert.equal(api.length, 1);
    await chat.phoneAccess.revokeAllDevices();
    await until(() => ended.length === 3, "sign out of all devices ends the other too");
  });

  test("a quiet browser leaves T3's list of open devices, and comes back without a new code", async () => {
    const quick = await startWebAccess({ target, engine: sidecar.httpBaseUrl, host: "127.0.0.1", port: 0, names: () => [], log: () => {}, idleMs: 300 });
    try {
      const own = await pair(quick.port);
      assert.equal((await ask(quick.port, "/_api/x", { headers: own })).status, 200);
      await until(() => state?.devices.some(({ connected }) => connected), "connected");
      await until(() => state?.devices.length === 1 && !state.devices[0]!.connected, "not connected");
      assert.equal((await ask(quick.port, "/_api/x", { headers: own })).status, 200);
    } finally {
      await quick.close();
    }
  });

  test("a browser that leaves during its first request does not stay connected", async () => {
    const quick = await startWebAccess({ target, engine: sidecar.httpBaseUrl, host: "127.0.0.1", port: 0, names: () => [], log: () => {}, idleMs: 300 });
    try {
      const own = await pair(quick.port);
      const gone = httpRequest({ host: "127.0.0.1", port: quick.port, path: "/_api/x", agent: false, headers: own });
      gone.on("error", () => {});
      gone.end();
      gone.once("socket", (socket) => socket.once("connect", () => setTimeout(() => gone.destroy(), 1)));
      await until(() => state?.devices.some(({ connected }) => connected), "connected");
      await until(() => state?.devices.every(({ connected }) => !connected), "not connected");
    } finally {
      await quick.close();
    }
  });

  test("a page load while the quiet session closes does not sign the browser out", async () => {
    // The socket says "closing" for some time, as on a slow network.
    const Real = globalThis.WebSocket;
    let closing = false;
    globalThis.WebSocket = class extends Real {
      #leaving = false;
      override get readyState() { return this.#leaving ? Real.CLOSING : super.readyState; }
      override close() {
        this.#leaving = closing = true;
        setTimeout(() => super.close(), 400);
      }
    } as typeof WebSocket;
    const quick = await startWebAccess({ target, engine: sidecar.httpBaseUrl, host: "127.0.0.1", port: 0, names: () => [], log: () => {}, idleMs: 100 });
    try {
      const own = await pair(quick.port);
      assert.equal((await ask(quick.port, "/_api/x", { headers: own })).status, 200);
      await until(() => closing, "the session closes");
      const both = await Promise.all(["/_api/x", "/_api/y"].map((path) => ask(quick.port, path, { headers: own })));
      assert.deepEqual(both.map(({ status }) => status), [200, 200]);
      // The end of the old socket does not take the new session away.
      await new Promise((resolve) => setTimeout(resolve, 450));
      assert.equal((await ask(quick.port, "/_api/x", { headers: own })).status, 200);
    } finally {
      globalThis.WebSocket = Real;
      await quick.close();
    }
  });

  test("no listener without an access setting, and the Tailscale address ends with the screens", async () => {
    const published: Array<[number, number] | "ended"> = [];
    let report = (_works: boolean) => {};
    const publish = (local: number, serve: number, tell: (works: boolean) => void) => {
      published.push([local, serve]);
      report = tell;
      return { close: async () => void published.push("ended") };
    };
    const options = { target, engine: sidecar.httpBaseUrl, log: (line: string) => log.push(line), phoneAccess: chat.phoneAccess, publish, tell: (next: BrowserAccess) => told.push(next) };
    const told: BrowserAccess[] = [];
    const port = webPortOf(Number(new URL(sidecar.httpBaseUrl).port));
    assert.equal(await openWebScreens({ ...options, access: { host: "127.0.0.1" } }), undefined);
    await assert.rejects(ask(port, "/pair"), { code: "ECONNREFUSED" });
    assert.deepEqual(published, []);

    const screens = await openWebScreens({ ...options, access: { host: "127.0.0.1", tailscaleServePort: 443 } });
    assert.deepEqual(published, [[port, 543]]);
    const secure = await signIn(await codeOf(), { origin: `https://127.0.0.1:${port}`, "x-forwarded-proto": "https", "x-forwarded-for": "100.64.0.9" }, port);
    assert.match(secure.headers["set-cookie"]![0]!, /; Secure$/);
    await screens!.close();
    assert.deepEqual(published, [[port, 543], "ended"]);
    // The other addresses work while Tailscale starts, and the dialog learns each later result.
    assert.deepEqual(told.splice(0), [{ browser: "none" }, { browser: "open", browserTailscale: "starting" }]);
    const silent = await openWebScreens({ ...options, access: { host: "127.0.0.1", tailscaleServePort: 443 } });
    for (const works of [false, false, true, true, false]) report(works);
    assert.match(log.at(-1)!, /Tailscale did not publish/);
    await silent!.close();
    report(true);
    const failed = { browser: "open", browserTailscale: "failed" };
    assert.deepEqual(told.splice(0), [{ browser: "open", browserTailscale: "starting" }, failed, { browser: "open" }, failed]);
    await assert.rejects(ask(port, "/pair"), { code: "ECONNREFUSED" });

    // Another program has the port: T3's phone app goes on without the screens.
    const taken = createServer().listen(port, "127.0.0.1");
    await new Promise((resolve) => taken.once("listening", resolve));
    assert.equal(await openWebScreens({ ...options, access: { host: "127.0.0.1", tailscaleServePort: 443 } }), undefined);
    await new Promise((resolve) => taken.close(resolve));
    assert.match(log.at(-1)!, /did not start/);
    assert.deepEqual(told, [{ browser: "port_in_use" }], "the pairing dialog learns what a browser can open");
  });
});

test("a Tailscale that failed and then works again is told, with a fake tailscale command", { skip: process.platform === "win32" }, async () => {
  const folder = mkdtempSync(join(tmpdir(), "skynet-tailscale-"));
  const status = join(folder, "status.json");
  writeFileSync(join(folder, "tailscale"), `#!/bin/sh\n[ "$1 $2" = "serve status" ] && exec /bin/cat "${status}"\nexit 1\n`, { mode: 0o755 });
  const path = process.env.PATH;
  process.env.PATH = `${folder}:${path}`;
  const told: boolean[] = [];
  const serving = serveOnTailscale(4567, 543, (works) => void told.push(works), 50);
  try {
    await until(() => told.length > 1, "the failure is told");
    assert.ok(!told.includes(true));
    writeFileSync(status, JSON.stringify({ Web: { "box.tail.ts.net:543": { Handlers: { "/": { Proxy: "http://127.0.0.1:4567" } } } } }));
    await until(() => told.at(-1), "the repair is told");
    writeFileSync(status, "{}");
    await until(() => !told.at(-1), "the loss is told");
  } finally {
    await serving.close();
    process.env.PATH = path;
    rmSync(folder, { recursive: true });
  }
  const last = told.length;
  await new Promise((resolve) => setTimeout(resolve, 200));
  assert.equal(told.length, last, "the checks end with the screens");
});

test("a session that is over, and a T3 server that does not answer, are not the same", async () => {
  let expiresAt = new Date(Date.now() - 1000).toISOString();
  let status = 200;
  const engine = await serve((_request, response) => void response.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify({ authenticated: true, permissions: ["orchestration:read"], expiresAt })));
  const nowhere = "http://127.0.0.1:9";
  const web = await startWebAccess({ target: { pages: nowhere, api: nowhere, secret: SECRET }, engine, host: "127.0.0.1", port: 0, names: () => [], log: () => {} });
  const state = async () => (await ask(web.port, "/_api/x", { headers: { cookie: `skynet_paired_${web.port}=${"a".repeat(64)}` } })).status;
  try {
    assert.equal(await state(), 401, "over");
    expiresAt = "no date";
    assert.equal(await state(), 401, "no end");
    status = 503;
    assert.equal(await state(), 502, "the browser must not sign out");
  } finally {
    await web.close();
  }
});

test("the screens and the API must be on this computer", async () => {
  const good = "http://127.0.0.1:1";
  for (const target of [{ pages: "http://evil.invalid", api: good }, { pages: good, api: "https://127.0.0.1:1" }]) {
    await assert.rejects(startWebAccess({ target: { ...target, secret: SECRET }, engine: good, host: "127.0.0.1", port: 0, names: () => [], log: () => {} }), /on this computer/);
  }
});
