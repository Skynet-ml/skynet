import assert from "node:assert/strict";
import { test } from "node:test";
import { createToolRelay } from "../src/tool-relay.ts";
import type { ToolRelayEvent } from "../src/types.ts";

type Request = Extract<ToolRelayEvent, { type: "request" }>;

async function open(port?: number) {
  const events: ToolRelayEvent[] = [];
  const session = await createToolRelay().open(port === undefined ? {} : { port }, (event) => events.push(event));
  const until = async <T extends ToolRelayEvent["type"]>(type: T) => {
    for (let tries = 0; tries < 200; tries++) {
      const found = events.find((event) => event.type === type);
      if (found) return found as Extract<ToolRelayEvent, { type: T }>;
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    throw new Error(`No ${type}`);
  };
  return { session, until, port: (await until("listening")).port };
}

const text = (value: string) => Buffer.from(value).toString("base64");

test("a request goes out whole and its answer comes back in parts", async () => {
  const { session, until, port } = await open();
  try {
    const asked = fetch(`http://127.0.0.1:${port}/chats/c1/mcp?screen=x`, { method: "POST", headers: { authorization: "Bearer made-up" }, body: "שלום" });
    const request: Request = await until("request");
    assert.deepEqual([request.method, request.path, Buffer.from(request.body, "base64").toString()], ["POST", "/chats/c1/mcp?screen=x", "שלום"]);
    assert.equal(new Map(request.headers).get("authorization"), "Bearer made-up");
    await session.answer({ id: request.id, status: 202, headers: [["content-type", "text/event-stream"]] });
    const response = await asked;
    assert.deepEqual([response.status, response.headers.get("content-type")], [202, "text/event-stream"]);
    const reader = response.body!.getReader();
    await session.answer({ id: request.id, data: text("one") });
    assert.equal(Buffer.from((await reader.read()).value!).toString(), "one");
    await session.answer({ id: request.id, data: text("two"), end: true });
    assert.equal(Buffer.from((await reader.read()).value!).toString(), "two");
    assert.equal((await reader.read()).done, true);
  } finally {
    session.detach();
  }
});

test("a CLI that goes away is told once, and a late answer does nothing", async () => {
  const { session, until, port } = await open();
  try {
    const stop = new AbortController();
    const asked = fetch(`http://127.0.0.1:${port}/x`, { signal: stop.signal }).catch(() => "stopped");
    const { id } = await until("request");
    stop.abort();
    assert.equal(await asked, "stopped");
    assert.equal((await until("gone")).id, id);
    await session.answer({ id, status: 200, end: true });
  } finally {
    session.detach();
  }
});

test("the port stays the same after a restart, and a taken port gives another one", async () => {
  const first = await open();
  const second = await open(first.port);
  assert.notEqual(second.port, first.port);
  first.session.detach();
  second.session.detach();
  const again = await open(first.port);
  assert.equal(again.port, first.port);
  again.session.detach();
  await assert.rejects(fetch(`http://127.0.0.1:${first.port}/`));
});

test("a body over the limit is refused here", async () => {
  const { session, port } = await open();
  try {
    const response = await fetch(`http://127.0.0.1:${port}/`, { method: "POST", body: Buffer.alloc(17 * 1024 * 1024) }).catch(() => undefined);
    // The close can come before the client finished its body.
    assert.ok(response === undefined || response.status === 413);
  } finally {
    session.detach();
  }
});
