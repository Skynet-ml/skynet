import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { createBridgeHost, type BridgeApi } from "./bridge-host.ts";
import {
  BRIDGE_REQUEST,
  BRIDGE_RESPONSE,
  MAX_PARAMS_CHARS,
  RATE_LIMIT,
  parseBridgeMessage,
  type BridgeResponse,
} from "./bridge-protocol.ts";

const TOKEN = "tok";

/** A fake frame window that keeps what the host posts to it. */
function fakeFrame() {
  const posted: Array<{ data: BridgeResponse; origin: string }> = [];
  return {
    posted,
    postMessage(data: BridgeResponse, origin: string) {
      posted.push({ data, origin });
    },
  };
}

function request(id: string, method: string, params: unknown = {}) {
  return { type: BRIDGE_REQUEST, token: TOKEN, id, method, params };
}

function api(overrides: Partial<BridgeApi> = {}): BridgeApi & { calls: string[] } {
  const calls: string[] = [];
  return {
    calls,
    dataRead: async (id, params) => {
      calls.push(`read:${id}:${params.limit}:${params.offset}`);
      return { columns: ["text"], rows: [] };
    },
    writeColumns: async (id, rows) => {
      calls.push(`write:${id}:${rows.length}`);
      return { written: rows.length };
    },
    storageGet: async (id, key) => {
      calls.push(`get:${id}:${key}`);
      return { key, found: false, value: null };
    },
    storageSet: async (id, key) => {
      calls.push(`set:${id}:${key}`);
      return { key, bytes_used: 1 };
    },
    ...overrides,
  };
}

function host(frame: ReturnType<typeof fakeFrame>, extra: Partial<Parameters<typeof createBridgeHost>[0]> = {}) {
  const clock = { now: 0 };
  const handle = createBridgeHost({
    token: TOKEN,
    artifactId: "a1",
    frame: () => frame as unknown as Window,
    api: api(),
    now: () => clock.now,
    ...extra,
  });
  return { handle, clock };
}

describe("parseBridgeMessage", () => {
  it("ignores a message with another type or token", () => {
    assert.equal(parseBridgeMessage({ ...request("1", "storage.get", { key: "k" }), token: "x" }, TOKEN).kind, "ignore");
    assert.equal(parseBridgeMessage({ type: "other" }, TOKEN).kind, "ignore");
    assert.equal(parseBridgeMessage("text", TOKEN).kind, "ignore");
  });

  it("rejects an unknown method with a typed error", () => {
    const parsed = parseBridgeMessage(request("1", "model.call"), TOKEN);
    assert.deepEqual(parsed, { kind: "reject", id: "1", code: "unknown_method" });
  });

  it("rejects params that do not match the schema", () => {
    const bad: Array<[string, unknown]> = [
      ["data.read", { limit: 501 }],
      ["data.read", { offset: -1 }],
      ["data.read", { limit: 1.5 }],
      ["data.read", { extra: 1 }],
      ["data.write_columns", { rows: [] }],
      ["data.write_columns", { rows: [{ id: 0, rev: "r", values: {} }] }],
      ["data.write_columns", { rows: [{ id: -1, rev: "r", values: { a: 1 } }] }],
      ["storage.get", { key: "" }],
      ["storage.get", { key: "k".repeat(201) }],
      ["storage.set", { key: "k", value: () => 1 }],
      ["storage.set", { key: "k" }],
    ];
    for (const [method, params] of bad) {
      assert.deepEqual(parseBridgeMessage(request("1", method, params), TOKEN), {
        kind: "reject",
        id: "1",
        code: "invalid_message",
      }, `${method} ${JSON.stringify(params)}`);
    }
  });

  it("refuses shared references that unfold into a huge value, and does it fast", () => {
    // postMessage keeps shared references, so 60 levels of [n, n] unfold into 2^60 values.
    let shared: unknown = 1;
    for (let i = 0; i < 60; i++) shared = [shared, shared];
    const cycle: unknown[] = [];
    cycle.push(cycle, cycle);
    const start = Date.now();
    for (const value of [shared, cycle]) {
      const data = structuredClone(request("1", "storage.set", { key: "k", value }));
      assert.deepEqual(parseBridgeMessage(data, TOKEN), { kind: "reject", id: "1", code: "invalid_message" });
    }
    assert.ok(Date.now() - start < 1000, `took ${Date.now() - start} ms`);
  });

  it("counts the characters of a shared string each time it appears", () => {
    // One 1 MB string, shared 400 times, is small on the wire but 400 MB as JSON.
    const value = Array.from({ length: 400 }, () => null).fill({ s: "x".repeat(1_000_000) } as never);
    const start = Date.now();
    const data = structuredClone(request("1", "storage.set", { key: "k", value }));
    assert.deepEqual(parseBridgeMessage(data, TOKEN), { kind: "reject", id: "1", code: "invalid_message" });
    assert.ok(Date.now() - start < 1000, `took ${Date.now() - start} ms`);
    const keys = { ["k".repeat(MAX_PARAMS_CHARS + 1)]: 1 };
    assert.equal(parseBridgeMessage(request("1", "storage.set", { key: "k", value: keys }), TOKEN).kind, "reject");
  });

  it("counts the empty slots of a sparse array", () => {
    const start = Date.now();
    for (const value of [new Array(1e8), Array(60).fill(new Array(1e7))]) {
      const data = structuredClone(request("1", "storage.set", { key: "k", value }));
      assert.deepEqual(parseBridgeMessage(data, TOKEN), { kind: "reject", id: "1", code: "invalid_message" });
    }
    assert.ok(Date.now() - start < 1000, `took ${Date.now() - start} ms`);
  });

  it("counts one budget across all the rows of a write", () => {
    const big = Array.from({ length: 1000 }, () => 0);
    const rows = Array.from({ length: 500 }, (_, id) => ({ id, rev: "r", values: { label: big } }));
    assert.equal(parseBridgeMessage(request("1", "data.write_columns", { rows }), TOKEN).kind, "reject");
    const small = rows.map((row) => ({ ...row, values: { label: big.slice(0, 100) } }));
    assert.equal(parseBridgeMessage(request("1", "data.write_columns", { rows: small }), TOKEN).kind, "request");
  });

  it("accepts a valid request", () => {
    const parsed = parseBridgeMessage(
      request("7", "data.write_columns", { rows: [{ id: 2, rev: "abc", values: { label: "spam" } }] }),
      TOKEN,
    );
    assert.equal(parsed.kind, "request");
  });
});

describe("createBridgeHost", () => {
  it("answers only the frame it created", async () => {
    const frame = fakeFrame();
    const other = fakeFrame();
    const { handle } = host(frame);
    await handle({ source: other, data: request("1", "storage.get", { key: "k" }) });
    assert.equal(frame.posted.length, 0);
    assert.equal(other.posted.length, 0);
  });

  it("runs a request and posts the result to the frame with an opaque target", async () => {
    const frame = fakeFrame();
    const calls = api();
    const { handle } = host(frame, { api: calls });
    await handle({ source: frame, data: request("1", "data.read", { limit: 10 }) });
    assert.deepEqual(calls.calls, ["read:a1:10:0"]);
    assert.deepEqual(frame.posted, [
      {
        data: { type: BRIDGE_RESPONSE, id: "1", ok: true, result: { columns: ["text"], rows: [] } },
        origin: "*",
      },
    ]);
  });

  it("refuses a request body larger than the limit without calling the route", async () => {
    const frame = fakeFrame();
    const calls = api();
    const { handle } = host(frame, { api: calls });
    const value = "x".repeat(MAX_PARAMS_CHARS);
    await handle({ source: frame, data: request("1", "storage.set", { key: "k", value }) });
    await handle({ source: frame, data: request("2", "storage.set", { key: "k", value: "small" }) });
    assert.deepEqual(calls.calls, ["set:a1:k"]);
    const reply = frame.posted[0]?.data;
    assert.equal(reply && !reply.ok && reply.error.code, "invalid_message");
  });

  it("checks no params of a message over the rate limit", async () => {
    const frame = fakeFrame();
    const { handle } = host(frame);
    for (let i = 0; i < RATE_LIMIT.count; i += 1) {
      await handle({ source: frame, data: request(String(i), "storage.get", { key: "k" }) });
    }
    let checked = 0;
    const params = {
      key: "k",
      get value() {
        checked += 1;
        return 1;
      },
    };
    await handle({ source: frame, data: request("late", "storage.set", params) });
    assert.equal(checked, 0);
    const reply = frame.posted.at(-1)?.data;
    assert.equal(reply && !reply.ok && reply.error.code, "rate_limited");
  });

  it("answers an unknown method with a typed error", async () => {
    const frame = fakeFrame();
    const { handle } = host(frame);
    await handle({ source: frame, data: request("9", "jobs.start") });
    const reply = frame.posted[0]?.data;
    assert.equal(reply?.ok, false);
    assert.equal(reply && !reply.ok && reply.error.code, "unknown_method");
  });

  it("limits each frame to 30 messages in 5 seconds and stays alive", async () => {
    const frame = fakeFrame();
    const calls = api();
    const { handle, clock } = host(frame, { api: calls });
    for (let i = 0; i < RATE_LIMIT.count + 1; i += 1) {
      await handle({ source: frame, data: request(String(i), "storage.get", { key: "k" }) });
    }
    const last = frame.posted.at(-1)?.data;
    assert.equal(last && !last.ok && last.error.code, "rate_limited");
    assert.equal(calls.calls.length, RATE_LIMIT.count);
    clock.now += RATE_LIMIT.windowMs;
    await handle({ source: frame, data: request("late", "storage.get", { key: "k" }) });
    assert.equal(frame.posted.at(-1)?.data.ok, true);
  });

  it("maps a no-dataset error and asks the chat once", async () => {
    const frame = fakeFrame();
    const asked: string[] = [];
    const noDataset = Object.assign(new Error("x"), { status: 409, code: "artifacts.bridge.no_dataset" });
    const { handle } = host(frame, {
      api: api({ dataRead: async () => Promise.reject(noDataset) }),
      onNoDataset: (id) => asked.push(id),
    });
    await handle({ source: frame, data: request("1", "data.read") });
    await handle({ source: frame, data: request("2", "data.read") });
    const reply = frame.posted[0]?.data;
    assert.equal(reply && !reply.ok && reply.error.code, "no_dataset");
    assert.deepEqual(asked, ["a1"]);
  });

  it("passes the current value of a conflict to the frame", async () => {
    const frame = fakeFrame();
    const conflict = Object.assign(new Error("x"), {
      status: 409,
      code: "artifacts.bridge.conflict",
      params: { row_id: 3, current: { text: "new" }, rev: "r2" },
    });
    const { handle } = host(frame, { api: api({ writeColumns: async () => Promise.reject(conflict) }) });
    await handle({
      source: frame,
      data: request("1", "data.write_columns", { rows: [{ id: 3, rev: "r1", values: { label: "x" } }] }),
    });
    const reply = frame.posted[0]?.data;
    assert.ok(reply && !reply.ok);
    assert.equal(reply.error.code, "conflict");
    assert.equal(reply.error.row_id, 3);
    assert.deepEqual(reply.error.current, { text: "new" });
    assert.equal(reply.error.rev, "r2");
  });

  it("maps the storage limits and the owner check", async () => {
    const cases: Array<[{ status: number; code?: string }, string]> = [
      [{ status: 413, code: "artifacts.bridge.storage_key_too_large" }, "storage_key_too_large"],
      [{ status: 413, code: "artifacts.bridge.storage_full" }, "storage_full"],
      [{ status: 413, code: "dataset.library.too_large" }, "storage_full"],
      [{ status: 409, code: "user.storage.quota_exceeded" }, "storage_full"],
      [{ status: 409, code: "artifacts.bridge.busy" }, "rate_limited"],
      [{ status: 403, code: "dataset.library.forbidden" }, "forbidden"],
      [{ status: 404, code: "artifacts.not_found" }, "not_found"],
      [{ status: 0 }, "failed"],
    ];
    for (const [error, code] of cases) {
      const frame = fakeFrame();
      const { handle } = host(frame, {
        api: api({ storageSet: async () => Promise.reject(Object.assign(new Error("x"), error)) }),
      });
      await handle({ source: frame, data: request("1", "storage.set", { key: "k", value: 1 }) });
      const reply = frame.posted[0]?.data;
      assert.equal(reply && !reply.ok && reply.error.code, code);
    }
  });

  it("answers unavailable when the frame has no saved artifact", async () => {
    const frame = fakeFrame();
    const calls = api();
    const { handle } = host(frame, { artifactId: null, api: calls });
    await handle({ source: frame, data: request("1", "storage.get", { key: "k" }) });
    const reply = frame.posted[0]?.data;
    assert.equal(reply && !reply.ok && reply.error.code, "unavailable");
    assert.equal(calls.calls.length, 0);
  });

  it("drops a reply when the frame's document left during the request", async () => {
    const frame = fakeFrame();
    let lefts = 0;
    const { handle } = host(frame, {
      leaves: () => lefts,
      api: api({
        dataRead: async () => {
          lefts += 1;
          return { columns: ["text"], rows: [{ text: "secret" }] };
        },
      }),
    });
    await handle({ source: frame, data: request("1", "data.read") });
    assert.equal(frame.posted.length, 0);
    await handle({ source: frame, data: request("2", "storage.get", { key: "k" }) });
    assert.equal(frame.posted.length, 1);
  });
});
