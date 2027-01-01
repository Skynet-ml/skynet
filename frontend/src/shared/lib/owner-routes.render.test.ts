import assert from "node:assert/strict";
import path from "node:path";
import { afterEach, test } from "node:test";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
const dom = new JSDOM("", { url: "https://mac.test:3774/" });
Object.assign(globalThis, { window: dom.window });
const { PAIRED_ENV, pairedFetch } = await jiti.import<typeof import("./__fixtures__/paired-fetch")>(
  "./__fixtures__/paired-fetch",
);
const { fetchWithAuthRetry, localFolderFile, localFolderTree, searchLocalFolder } = await jiti.import<
  typeof import("./api")
>("./api");
const { isOwnerRoute } = await jiti.import<typeof import("./owner-routes")>("./owner-routes");

const before = globalThis.fetch;
const env = dom.window as unknown as { __APP_ENV__?: object };
afterEach(() => {
  globalThis.fetch = before;
  delete env.__APP_ENV__;
});

void test("a route of the owner is known by its whole name", () => {
  for (const route of ["/secrets", "/secrets/x", "/wizard/setup-draft", "/connectors", "/connectors/github/tree?a=b"])
    assert.equal(isOwnerRoute(route), true, route);
  for (const route of ["/secretsx", "/agent/conversations", "/connectors/local/tree?path=/a", "/local/engine/status"])
    assert.equal(isOwnerRoute(route), false, route);
});

void test("a paired browser makes no call for what is the owner's, and reads it as a refusal", async () => {
  env.__APP_ENV__ = PAIRED_ENV;
  const backend = pairedFetch(() => ({}));
  globalThis.fetch = backend.fetch;
  const answer = await fetchWithAuthRetry("https://mac.test:3774/_api/wizard/setup-draft", {});
  assert.equal(answer.status, 403);
  assert.equal((await answer.json()).code, "local.not_available");
  assert.deepEqual(backend.sent, []);
});

void test("the same call goes out on the computer", async () => {
  env.__APP_ENV__ = { localMode: true, apiUrl: "http://127.0.0.1:8000" };
  const calls: string[] = [];
  globalThis.fetch = (async (url: string) => {
    calls.push(String(url));
    return Response.json({});
  }) as typeof fetch;
  assert.equal((await fetchWithAuthRetry("http://127.0.0.1:8000/wizard/setup-draft", {})).status, 200);
  assert.deepEqual(calls, ["http://127.0.0.1:8000/wizard/setup-draft"]);
});

void test("a paired browser reads the files of a folder", async () => {
  env.__APP_ENV__ = PAIRED_ENV;
  const backend = pairedFetch(() => ({ matches: [] }));
  globalThis.fetch = backend.fetch;
  await localFolderTree("/p");
  await localFolderFile("/p", "a.ts");
  await searchLocalFolder("/p", "x");
  assert.deepEqual(backend.sent, [
    "GET /connectors/local/tree",
    "GET /connectors/local/file",
    "GET /connectors/local/search",
  ]);
  assert.deepEqual(backend.refused, []);
});
