import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { once } from "node:events";
import { request as httpRequest } from "node:http";
import { connect } from "node:net";
import { test, type TestContext } from "node:test";
import { createToolRelay } from "../src/tool-relay.ts";
import type { ToolRelayEvent } from "../src/types.ts";

type Request = Extract<ToolRelayEvent, { type: "request" }>;
type Relay = ReturnType<typeof createToolRelay>;

const MIB = 1024 * 1024;
const hash = (token: string) => createHash("sha256").update(token).digest("hex");
const text = (value: string) => Buffer.from(value).toString("base64");

function relayOf(t: TestContext): Relay {
  const relay = createToolRelay();
  t.after(() => relay.close());
  return relay;
}

async function open(relay: Relay, port?: number, allow = true) {
  const events: ToolRelayEvent[] = [];
  const session = await relay.api.open(port === undefined ? {} : { port }, (event) => events.push(event));
  if (allow) await session.allow([hash("other"), hash("made-up")]);
  const until = async <T extends ToolRelayEvent["type"]>(type: T, place = 0) => {
    for (let tries = 0; tries < 500; tries++) {
      const found = events.filter((event) => event.type === type)[place];
      if (found) return found as Extract<ToolRelayEvent, { type: T }>;
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    throw new Error(`No ${type}`);
  };
  return { session, events, until, port: (await until("listening")).port };
}

/** `fetch` sets its own Host header, so this is the plain client. */
function ask(port: number, { headers = {}, body, path = "/chats/c1/mcp" }: { headers?: Record<string, string>; body?: string | Buffer; path?: string } = {}): Promise<number> {
  return new Promise((resolve, reject) => {
    const sent = httpRequest({ host: "127.0.0.1", port, path, method: "POST", agent: false, headers: { authorization: "Bearer made-up", connection: "keep-alive", ...headers } }, (response) => {
      response.resume();
      resolve(response.statusCode!);
    });
    sent.on("error", reject);
    sent.end(body);
  });
}

test("a request goes out whole and its answer comes back in parts", async (t) => {
  const { session, until, port } = await open(relayOf(t));
  const asked = fetch(`http://127.0.0.1:${port}/chats/c1/mcp?screen=x`, { method: "POST", headers: { authorization: "Bearer made-up" }, body: "שלום" });
  const request: Request = await until("request");
  assert.deepEqual([request.method, request.path, Buffer.from(request.body, "base64").toString()], ["POST", "/chats/c1/mcp?screen=x", "שלום"]);
  assert.equal(new Map(request.headers).get("authorization"), "Bearer made-up");
  await session.answer({ id: request.id });
  await session.answer({ id: request.id, status: 202, headers: [["content-type", "text/event-stream"]] });
  const response = await asked;
  assert.deepEqual([response.status, response.headers.get("content-type")], [202, "text/event-stream"]);
  const reader = response.body!.getReader();
  await session.answer({ id: request.id, data: text("one") });
  assert.equal(Buffer.from((await reader.read()).value!).toString(), "one");
  await session.answer({ id: request.id, data: text("two"), end: true });
  assert.equal(Buffer.from((await reader.read()).value!).toString(), "two");
  assert.equal((await reader.read()).done, true);
});

test("a CLI that goes away is told once, and a late answer does nothing", async (t) => {
  const { session, until, port } = await open(relayOf(t));
  const stop = new AbortController();
  const asked = fetch(`http://127.0.0.1:${port}/x`, { headers: { authorization: "Bearer made-up" }, signal: stop.signal }).catch(() => "stopped");
  const { id } = await until("request");
  stop.abort();
  assert.equal(await asked, "stopped");
  assert.equal((await until("gone")).id, id);
  await session.answer({ id, status: 200, end: true });
});

test("only a program with a token of a chat gets through", async (t) => {
  const { session, events, port } = await open(relayOf(t), undefined, false);
  assert.equal(await ask(port), 503, "before the caller told the tokens");
  await session.allow([hash("made-up")]);
  const refused: ReadonlyArray<readonly [string, number, Record<string, string>]> = [
    ["no token", 401, { authorization: "" }],
    ["wrong token", 401, { authorization: "Bearer made-uP" }],
    ["the hash in place of the token", 401, { authorization: `Bearer ${hash("made-up")}` }],
    ["another scheme", 401, { authorization: "Basic made-up" }],
    ["bad Host", 403, { host: `evil.example:${port}` }],
    ["Host without the port", 403, { host: "127.0.0.1" }],
    ["Origin", 403, { origin: `http://127.0.0.1:${port}` }],
  ];
  for (const [name, status, headers] of refused) assert.equal(await ask(port, { headers, body: "x" }), status, name);
  await session.allow([hash("new")]);
  assert.equal(await ask(port), 401, "a token that is no longer valid");
  await assert.rejects(session.allow(["new"]), { code: "invalid" });
  assert.deepEqual(events.map(({ type }) => type), ["listening"]);
});

test("a request without a token is refused before its body", async (t) => {
  const { port } = await open(relayOf(t));
  const socket = connect(port, "127.0.0.1");
  t.after(() => socket.destroy());
  socket.write(`POST / HTTP/1.1\r\nhost: 127.0.0.1:${port}\r\ncontent-length: ${16 * MIB}\r\n\r\n`);
  const [answer] = await once(socket, "data");
  assert.match(String(answer), /^HTTP\/1\.1 401 /);
});

test("the requests that wait have a limit in bytes, also after their CLI went away", async (t) => {
  const { session, events, until, port } = await open(relayOf(t));
  const stop = new AbortController();
  const big = fetch(`http://127.0.0.1:${port}/`, { method: "POST", headers: { authorization: "Bearer made-up" }, body: Buffer.alloc(8 * MIB), signal: stop.signal }).catch(() => undefined);
  const { id } = await until("request");
  assert.equal(await ask(port, { body: "x" }), 503);
  stop.abort();
  await big;
  await until("gone");
  assert.equal(await ask(port, { body: "x" }), 503);
  await session.answer({ id });
  const small = [0, 1].map(() => ask(port, { body: Buffer.alloc(MIB) }));
  await until("request", 2);
  assert.equal(await ask(port, { body: Buffer.alloc(MIB) }), 503);
  for (const event of events.filter((event) => event.type === "request")) await session.answer({ id: event.id, status: 200, end: true });
  assert.deepEqual(await Promise.all(small), [200, 200]);
});

test("the open requests have a limit in number", async (t) => {
  const { session, events, until, port } = await open(relayOf(t));
  const asked = [];
  for (let count = 0; count < 256; count++) {
    asked.push(ask(port));
    await session.answer({ id: (await until("request", count)).id });
  }
  assert.equal(await ask(port), 503);
  for (const event of events.filter((event) => event.type === "request")) await session.answer({ id: event.id, status: 200, end: true });
  assert.ok((await Promise.all(asked)).every((status) => status === 200));
});

test("the address stays when the stream drops, and the next session gets the same one", async (t) => {
  const relay = relayOf(t);
  const first = await open(relay);
  const asked = ask(first.port).catch(() => "ended");
  await first.until("request");
  first.session.detach();
  assert.equal(await asked, "ended");
  assert.equal(await ask(first.port), 503);
  // Another program cannot take the port in between.
  assert.notEqual((await open(relayOf(t), first.port)).port, first.port);
  const second = await open(relay, first.port);
  assert.equal(second.port, first.port);
  const again = ask(second.port);
  await second.session.answer({ id: (await second.until("request")).id, status: 200, end: true });
  assert.equal(await again, 200);
  // The old stream can end after the new one began.
  first.session.detach();
  const third = ask(second.port);
  await second.session.answer({ id: (await second.until("request", 1)).id, status: 200, end: true });
  assert.equal(await third, 200);
});

test("the end of the engine closes the address", async () => {
  const relay = createToolRelay();
  const { port } = await open(relay);
  relay.close();
  await assert.rejects(ask(port));
});

test("a body over the limit is refused here", async (t) => {
  const { events, port } = await open(relayOf(t));
  assert.equal(await ask(port, { body: Buffer.alloc(17 * MIB) }), 413);
  assert.deepEqual(events.map(({ type }) => type), ["listening"]);
});

test("before Skynet opens its channel, a request with a prepared token waits, and a stranger does not", async (t) => {
  const relay = relayOf(t);
  const port = await relay.prepare(0, ["made-up"]);
  const waiting = ask(port);
  assert.equal(await ask(port, { headers: { authorization: "Bearer old" } }), 401);
  assert.equal(await ask(port, { headers: { origin: "https://evil.example" } }), 403);
  const { session, until, port: same } = await open(relay, port);
  assert.equal(same, port);
  const { id } = await until("request");
  await session.answer({ id, status: 200, end: true });
  assert.equal(await waiting, 200);
  // The prepared tokens end with the first list of Skynet.
  session.detach();
  assert.equal(await ask(port), 503);
});

test("a held request ends when its token is no longer valid, and when Skynet does not come", async (t) => {
  const relay = relayOf(t);
  const port = await relay.prepare(0, ["gone"]);
  const waiting = ask(port, { headers: { authorization: "Bearer gone" } });
  await new Promise((resolve) => setTimeout(resolve, 100));
  const { events } = await open(relay, port);
  assert.equal(await waiting, 401);
  assert.equal(events.some(({ type }) => type === "request"), false);

  const alone = createToolRelay(50);
  t.after(() => alone.close());
  assert.equal(await ask(await alone.prepare(0, ["made-up"])), 503);
});

test("a taken port gives another one before T3 starts", async (t) => {
  const first = await relayOf(t).prepare(0, []);
  const second = await relayOf(t).prepare(first, ["made-up"]);
  assert.notEqual(second, first);
});
