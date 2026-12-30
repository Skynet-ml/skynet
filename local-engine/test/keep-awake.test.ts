/** The sleep switch reaches T3's own setting. No agent works here, so T3 starts no hold on the sleep. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import type { Context } from "../src/context.ts";
import type { Sidecar } from "../src/index.ts";
import { createKeepAwake } from "../src/keep-awake.ts";
import { WS_METHODS } from "../src/t3.ts";
import { startTestSidecar } from "./harness.ts";

let sidecar: Sidecar;
let connection: T3Connection;
before(async () => {
  ({ sidecar } = await startTestSidecar());
  connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
});
after(async () => {
  await connection?.close();
  await sidecar?.stop();
});

const saved = async () => (await connection.call(WS_METHODS.serverGetConfig, {})).settings.keepAwakeWhileAgentsWork;

test("T3 keeps the switch, and refuses another value", async () => {
  const keepAwake = createKeepAwake({ connection } as Context);
  assert.equal(await saved(), true);
  await keepAwake.set(false);
  assert.equal(await saved(), false);
  await assert.rejects(keepAwake.set("yes" as never), { code: "invalid" });
  assert.equal(await saved(), false);
  await keepAwake.set(true);
  assert.equal(await saved(), true);
});
