/** The client of T3's preview tunnel, against a fake engine of another computer. linked-chats.test.ts uses the real one. */
import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer as createHttp } from "node:http";
import { connect, createServer, type AddressInfo, type Server, type Socket } from "node:net";
import { test, type TestContext } from "node:test";
import { isOwnClient, linuxOwner, PortForwards } from "../src/port-forward.ts";
import { createWebSocketStream, WebSocketServer } from "../src/t3.ts";

const portOf = (server: { address(): unknown }) => (server.address() as AddressInfo).port;
const listen = async (server: Server, port = 0) => {
  server.listen(port, "127.0.0.1");
  await once(server, "listening");
  return portOf(server);
};

/** Answers for the ports in `served` only, as another computer does. `served` leads to the real port of this test. */
async function otherComputer(context: TestContext, served: Map<number, number>, { off = false, old = false, greeting = "" } = {}) {
  const asked: string[] = [];
  const dialed: number[] = [];
  const http = createHttp((request, response) => {
    asked.push(request.url!);
    if (old && request.url!.endsWith("/media")) return void response.writeHead(404).end();
    assert.equal(request.headers.authorization, "Bearer secret");
    response.end(JSON.stringify({ ticket: `t${asked.length}`, expiresAt: new Date(Date.now() + 300_000).toISOString() }));
  });
  const sockets = new WebSocketServer({ noServer: true });
  http.on("upgrade", (request, socket, head) => {
    const { pathname, searchParams } = new URL(request.url!, "http://there");
    const port = served.get(Number(searchParams.get("port")));
    const refuse = (status: string, header: string) => socket.end(`HTTP/1.1 ${status}\r\n${header}: 1\r\ncontent-length: 0\r\nconnection: close\r\n\r\n`);
    assert.equal(pathname, "/api/preview/tunnel");
    assert.match(searchParams.get("wsTicket")!, /^t\d+$/);
    if (off) return refuse("403 Forbidden", "x-t3-tunnel-disabled");
    if (!port) return refuse("404 Not Found", "x-t3-tunnel-port-refused");
    dialed.push(port);
    socket.cork(); // The answer and the greeting go out in one write.
    sockets.handleUpgrade(request, socket, head, (tunnel) => {
      if (greeting) tunnel.send(greeting);
      const near = createWebSocketStream(tunnel);
      const far = connect(port, "127.0.0.1");
      near.on("error", () => far.destroy()).on("close", () => far.destroy());
      far.on("error", () => near.destroy()).on("close", () => near.end());
      near.pipe(far).pipe(near);
    });
    process.nextTick(() => socket.uncork());
  });
  const port = await listen(http);
  context.after(() => {
    for (const client of sockets.clients) client.terminate();
    http.close();
    http.closeAllConnections();
  });
  const there = { http: { baseUrl: `http://127.0.0.1:${port}`, authorization: "Bearer secret" } };
  return { there: async () => there, asked, dialed };
}

/** A server that says each line back in capitals. */
async function shouter(context: TestContext): Promise<number> {
  const open = new Set<Socket>();
  const server = createServer((socket) => {
    open.add(socket.on("error", () => {}));
    socket.on("data", (data) => socket.write(data.toString().toUpperCase()));
  });
  context.after(() => {
    for (const socket of open) socket.destroy();
    server.close();
  });
  return listen(server);
}

/** A port that nothing uses now. */
async function freePort(): Promise<number> {
  const server = createServer();
  const port = await listen(server);
  server.close();
  await once(server, "close");
  return port;
}

const own = async () => true;
const closed = (socket: Socket) => new Promise<string>((resolve) => socket.once("close", () => resolve("closed")));
async function say(port: number, text: string): Promise<{ said: string; socket: Socket }> {
  const socket = connect(port, "127.0.0.1").on("error", () => {});
  socket.write(text);
  const said = await Promise.race([new Promise<string>((resolve) => socket.once("data", (data) => resolve(String(data)))), closed(socket)]);
  return { said, socket };
}

test("a port of the other computer answers here on the same port, for many connections with one ticket", { timeout: 30_000 }, async (context) => {
  const port = await freePort();
  const { there, asked, dialed } = await otherComputer(context, new Map([[port, await shouter(context)]]));
  const forwards = new PortForwards(there, own);
  context.after(() => forwards.closeAll());
  assert.equal(forwards.localPort(port), null);
  const [first, second] = await Promise.all([forwards.open(port), forwards.open(port)]);
  assert.deepEqual([first, second, forwards.localPort(port)], [port, port, port]);
  const answers = await Promise.all(["one", "two", "three"].map((text) => say(port, text)));
  assert.deepEqual(answers.map(({ said }) => said), ["ONE", "TWO", "THREE"]);
  assert.deepEqual(forwards.list(), [{ port, localPort: port }]);
  assert.equal(dialed.length, 3);
  assert.deepEqual(asked, ["/api/auth/websocket-ticket/media"]);

  const { socket } = answers[0]!;
  const ended = closed(socket);
  forwards.close(port);
  await ended;
  assert.equal(forwards.localPort(port), null);
  assert.deepEqual(forwards.list(), []);
  assert.equal((await say(port, "four")).said, "closed", "nothing listens here after the end");
});

test("a port that is in use here gets another number, and a server that is gone closes the connection", { timeout: 30_000 }, async (context) => {
  const busy = createServer();
  const port = await listen(busy);
  context.after(() => busy.close());
  const served = new Map([[port, await shouter(context)]]);
  const { there } = await otherComputer(context, served);
  const forwards = new PortForwards(there, own);
  context.after(() => forwards.closeAll());
  const here = await forwards.open(port);
  assert.notEqual(here, port);
  assert.equal(forwards.localPort(port), here);
  assert.equal((await say(here, "hi")).said, "HI");
  served.clear();
  assert.equal((await say(here, "hi")).said, "closed");
  assert.equal(forwards.localPort(port), here, "the port stays open for a server that starts again");
});

test("the first words of a server that speaks first arrive", { timeout: 30_000 }, async (context) => {
  const port = await freePort();
  const { there } = await otherComputer(context, new Map([[port, await shouter(context)]]), { greeting: "ready" });
  const forwards = new PortForwards(there, own);
  context.after(() => forwards.closeAll());
  const client = connect(await forwards.open(port), "127.0.0.1");
  context.after(() => client.destroy());
  const [data] = await once(client, "data", { signal: AbortSignal.timeout(5_000) });
  assert.equal(String(data), "ready");
});

test("another user of this computer gets nothing", { timeout: 30_000 }, async (context) => {
  const port = await freePort();
  const { there, dialed } = await otherComputer(context, new Map([[port, await shouter(context)]]));
  const forwards = new PortForwards(there, async () => false);
  context.after(() => forwards.closeAll());
  assert.equal((await say(await forwards.open(port), "hi")).said, "closed");
  assert.deepEqual(dialed, []);
});

test("this user's own connection is known", { timeout: 30_000 }, async (context) => {
  const server = createServer();
  const port = await listen(server);
  const client = connect(port, "127.0.0.1");
  const [socket] = (await once(server, "connection")) as [Socket];
  context.after(() => (client.destroy(), socket.destroy(), server.close()));
  assert.equal(await isOwnClient(socket), true);
  const { remoteAddress, localAddress, localPort } = socket as Required<Pick<Socket, "remoteAddress" | "localAddress" | "localPort">>;
  if (process.platform !== "win32") assert.equal(await isOwnClient({ remoteAddress, remotePort: 1, localAddress, localPort }), false);
});

test("the tables of Linux name the user of a connection", () => {
  const head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n";
  const row = (near: string, far: string, uid: number) => `   1: ${near} ${far} 01 00000000:00000000 00:00000000 00000000  ${uid}        0 4242 1 0 20 4 30 10 -1\n`;
  const socket = { remoteAddress: "127.0.0.1", remotePort: 50_000, localAddress: "127.0.0.1", localPort: 3_000 };
  // The end of the server stands in the table too, with the user of this engine.
  const server = row("0100007F:0BB8", "0100007F:C350", 1000);
  assert.equal(linuxOwner(head + server + row("0100007F:C350", "0100007F:0BB8", 1001), socket), 1001);
  assert.equal(linuxOwner(head + row("0000000000000000FFFF00000100007F:C350", "0000000000000000FFFF00000100007F:0BB8", 1002), socket), 1002);
  assert.equal(linuxOwner(head + server, socket), undefined);
});

test("a computer with the setting off, or that does not answer, says why and opens nothing", { timeout: 30_000 }, async (context) => {
  const port = await freePort();
  const off = new PortForwards((await otherComputer(context, new Map(), { off: true })).there, own);
  await assert.rejects(off.open(port), { code: "refused", reason: "tunnel_off" });
  assert.equal(off.localPort(port), null);
  const gone = { http: { baseUrl: `http://127.0.0.1:${await freePort()}`, authorization: "Bearer secret" } };
  await assert.rejects(new PortForwards(async () => gone, own).open(port), { code: "disconnected" });
});

test("an engine without the media ticket gives its general one", { timeout: 30_000 }, async (context) => {
  const port = await freePort();
  const { there, asked } = await otherComputer(context, new Map([[port, await shouter(context)]]), { old: true });
  const forwards = new PortForwards(there, own);
  context.after(() => forwards.closeAll());
  assert.equal((await say(await forwards.open(port), "hi")).said, "HI");
  assert.deepEqual(asked, ["/api/auth/websocket-ticket/media", "/api/auth/websocket-ticket"]);
});

test("a port that closes while it opens stays closed", { timeout: 30_000 }, async (context) => {
  const port = await freePort();
  const { there } = await otherComputer(context, new Map([[port, await shouter(context)]]));
  const forwards = new PortForwards(there, own);
  const opening = forwards.open(port);
  forwards.close(port);
  await assert.rejects(opening, { reason: "closed" });
  assert.equal(forwards.localPort(port), null);
  assert.equal((await say(port, "hi")).said, "closed");
});
