import assert from "node:assert/strict";
import { PassThrough } from "node:stream";
import { test } from "node:test";
import { T3Connection } from "../src/connection.ts";
import { sendHostPower, type HostPower } from "../src/host-power.ts";
import { startSidecar } from "../src/sidecar.ts";
import { Option, WS_METHODS } from "../src/t3.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

test("T3 gets the state of the computer now and each 30 seconds, until the stop", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval"] });
  const pipe = new PassThrough();
  const power: HostPower = { locked: "true", onBattery: "false", lowPowerMode: "unknown", thermalState: "serious" };
  const stop = sendHostPower(pipe, async () => power);
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  let text = "";
  pipe.on("data", (chunk) => (text += chunk));
  const lines = () => {
    const all = text.split("\n").filter(Boolean).map((line) => JSON.parse(line));
    text = "";
    return all;
  };
  await settle();
  const [hello, first] = lines();
  assert.equal(hello.type, "desktopTelemetryHello");
  assert.equal(first.sequence, 0);
  assert.deepEqual({ ...first.power, ...power }, first.power);
  t.mock.timers.tick(30_000);
  await settle();
  assert.deepEqual(lines().map(({ sequence }) => sequence), [1]);
  stop();
  t.mock.timers.tick(60_000);
  await settle();
  assert.deepEqual(lines(), []);
});

for (const browserChannel of [false, true])
  test(`a real T3 takes the state of this computer${browserChannel ? " beside the browser" : ""}`, { timeout: 90_000, skip: process.platform !== "darwin" && "needs macOS" }, async () => {
    const sidecar = await startSidecar({ ...sidecarOptions(makeBaseDir()), browserChannel });
    try {
      const connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
      try {
        let desktop;
        for (let tries = 0; tries < 50 && desktop?.status !== "healthy"; tries++) {
          ({ desktop } = (await connection.call(WS_METHODS.serverGetResourceTelemetryHistory, { windowMs: 300_000, bucketMs: 60_000 })).health);
          await new Promise((resolve) => setTimeout(resolve, 100));
        }
        assert.equal(desktop?.status, "healthy");
        assert.ok(Option.isSome(desktop!.lastSampleAt));
      } finally {
        await connection.close();
      }
    } finally {
      await sidecar.stop();
    }
  });
