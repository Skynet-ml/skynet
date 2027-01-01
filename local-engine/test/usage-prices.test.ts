/** The user's own prices and model names live in T3's settings. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { openLocalChat, type LocalChat, type Sidecar } from "../src/index.ts";
import { startTestSidecar } from "./harness.ts";

let sidecar: Sidecar;
let chat: LocalChat;
before(async () => {
  ({ sidecar } = await startTestSidecar());
  chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await chat?.close();
  await sidecar?.stop();
});

test("a price and a name are saved, changed and removed one at a time", async () => {
  const { usage } = chat;
  assert.deepEqual(await usage.prices(), { prices: [], names: [] });
  const first = { input: 1, output: 2, cacheRead: null, cacheWrite: 0.5 };
  await usage.setPrice({ model: " model-a ", price: first });
  await usage.setPrice({ model: "model-b", price: { ...first, cacheRead: 0 } });
  await usage.setName({ model: "house-model", countAs: "model-a" });
  assert.deepEqual(await usage.prices(), {
    prices: [
      { model: "model-a", ...first },
      { model: "model-b", ...first, cacheRead: 0 },
    ],
    names: [{ model: "house-model", countAs: "model-a" }],
  });
  await usage.setPrice({ model: "model-b", price: null });
  assert.deepEqual((await usage.setName({ model: "house-model", countAs: null })), { prices: [{ model: "model-a", ...first }], names: [] });
  await assert.rejects(usage.setPrice({ model: " ", price: first }), { code: "invalid" });
  await assert.rejects(usage.setPrice({ model: "x", price: { ...first, input: -1 } }));
  await assert.rejects(usage.setName({ model: "x", countAs: "x" }), { code: "invalid" });
});
