/** T3 never sends usage data, whatever the environment or a caller asks for. */
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { METHODS } from "../src/headless.ts";
import { startSidecar } from "../src/sidecar.ts";

test("the server starts with its telemetry off, also when the environment asks for it", async (t) => {
  const baseDir = mkdtempSync(join(tmpdir(), "skynet-telemetry-"));
  t.after(() => rmSync(baseDir, { recursive: true, force: true }));
  // A stand-in for Node writes the environment that T3 would get, and ends.
  const seen = join(baseDir, "env.json");
  const nodePath = join(baseDir, "node");
  writeFileSync(
    nodePath,
    `#!${process.execPath}\nrequire("node:fs").writeFileSync(${JSON.stringify(seen)}, JSON.stringify(process.env));\n`,
    { mode: 0o700 },
  );

  await assert.rejects(
    startSidecar({
      nodePath,
      entry: join(baseDir, "entry.mjs"),
      baseDir,
      env: { T3CODE_TELEMETRY_ENABLED: "true", T3CODE_TELEMETRY_TIER: "full", T3CODE_OTEL_SDK_DISABLED: "false" },
    }),
  );

  const env = JSON.parse(readFileSync(seen, "utf8")) as Record<string, string>;
  assert.equal(env.T3CODE_TELEMETRY_ENABLED, "false");
  assert.equal(env.T3CODE_TELEMETRY_TIER, "off");
  assert.equal(env.T3CODE_OTEL_SDK_DISABLED, "true");
  assert.equal(env.DO_NOT_TRACK, "1");
});

test("no call of the engine can switch the telemetry on", () => {
  assert.deepEqual(JSON.stringify(METHODS).match(/telemetry/gi), null);
});
