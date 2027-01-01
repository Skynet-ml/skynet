/** The page learns one time that an engine that did not run runs again. The engine is a fake. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const world = { state: "ready" };
const page = new EventTarget();
Object.assign(globalThis, { world, window: page });
const data = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
const stubs: Record<string, string> = {
  "@/features/local-engine": data("export const engineCall = async () => []; export const engineStatus = async () => ({ state: world.state, message: null });"),
  "@/shared/lib/api": data("export const fetchWithAuthRetry = async () => new Response('{}');"),
  "@/shared/lib/runtime-env": data("export const getRuntimeEnv = () => ({ apiUrl: '' }); export const isLocalMode = () => true;"),
  "@/shared/lib/providers-changed": new URL("../../../shared/lib/providers-changed.ts", import.meta.url).href,
  "./cli-accounts": data("export const FIRST_ACCOUNT = 'default'; export const onEngineUpdate = () => () => {};"),
  "./local-models": data("export const ANTIGRAVITY = 'antigravity';"),
};
registerHooks({
  resolve: (specifier, context, next) => (stubs[specifier] ? { shortCircuit: true, url: stubs[specifier] } : next(specifier, context)),
});
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { engineReady } = await import("./engine-accounts.ts");

test("an engine that was off or failed and runs again tells it one time", async () => {
  let told = 0;
  page.addEventListener("skynet:host-cli-providers-changed", () => void (told += 1));
  assert.equal(await engineReady(), true);
  assert.equal(told, 0, "an engine that always ran is no news");
  for (const down of ["off", "failed"]) {
    told = 0;
    world.state = down;
    assert.equal(await engineReady(), false);
    assert.equal(told, 0);
    world.state = "ready";
    await Promise.all([engineReady(), engineReady()]);
    assert.equal(await engineReady(), true);
    assert.equal(told, 1);
  }
});
