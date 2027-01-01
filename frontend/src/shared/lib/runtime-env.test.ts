import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { getRuntimeEnv, getServerRuntimeEnv, isPairedBrowser, pairedRuntimeEnv, serializeRuntimeEnv } from "./runtime-env.ts";

const globals = globalThis as { window?: unknown };
afterEach(() => delete globals.window);

/** A page at `origin` with the env that the server wrote into it. */
function openPage(origin: string, env: string): void {
  globals.window = { location: { origin }, __APP_ENV__: JSON.parse(env) };
}

test("a paired browser asks the address that it opened, and never sees the address of the API", () => {
  const env = { ...getServerRuntimeEnv(), apiUrl: "http://127.0.0.1:48121" };
  const page = JSON.stringify(pairedRuntimeEnv(env, "orchestration:read"));
  assert.doesNotMatch(page, /48121/);
  assert.match(serializeRuntimeEnv(pairedRuntimeEnv(env, "")), /_api/);
  openPage("http://192.168.1.5:3873", page);
  assert.equal(getRuntimeEnv().apiUrl, "http://192.168.1.5:3873/_api");
  assert.equal(isPairedBrowser(), true);
  assert.equal(getRuntimeEnv().pairedScopes, "orchestration:read");
});

test("the local window keeps the address of the API", () => {
  openPage("http://127.0.0.1:48120", JSON.stringify({ ...getServerRuntimeEnv(), apiUrl: "http://127.0.0.1:48121" }));
  assert.equal(getRuntimeEnv().apiUrl, "http://127.0.0.1:48121");
  assert.equal(isPairedBrowser(), false);
});
