/** The page learns one time that an engine that did not run runs again. The engine is a fake. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { mock, test } from "node:test";

const world = { state: "ready", fails: false, reads: 0, local: true };
const page = Object.assign(new EventTarget(), { setTimeout: (run: () => void, ms: number) => setTimeout(run, ms) });
Object.assign(globalThis, { world, window: page });
const data = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
const stubs: Record<string, string> = {
  "@/features/local-engine": data("export const engineCall = async () => []; export const engineStatus = async () => { world.reads += 1; if (world.fails) throw new Error('no answer'); return { state: world.state, message: null }; };"),
  "@/shared/lib/api": data("export const fetchWithAuthRetry = async () => new Response('{}');"),
  "@/shared/lib/runtime-env": data("export const getRuntimeEnv = () => ({ apiUrl: '' }); export const isLocalMode = () => world.local;"),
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

/** Lets the poll of a starting engine ask `times` more. */
async function poll(times: number) {
  for (let i = 0; i < times; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
    mock.timers.tick(2_000);
  }
  await new Promise((resolve) => setImmediate(resolve));
}

test("a failed read does not end the wait for an engine that starts, but a lost backend does", async () => {
  let told = 0;
  page.addEventListener("skynet:host-cli-providers-changed", () => void (told += 1));
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    world.state = "starting";
    assert.equal(await engineReady(), false);
    await poll(1);
    world.fails = true;
    await poll(3);
    world.fails = false;
    world.state = "ready";
    await poll(1);
    assert.equal(told, 1);

    world.state = "starting";
    assert.equal(await engineReady(), false);
    world.fails = true;
    await poll(60);
    const { reads } = world;
    await poll(5);
    assert.equal(world.reads, reads, "the wait ends");
  } finally {
    mock.timers.reset();
  }
});

test("a failed read of an engine that always ran is asked again by one poll, and told one time", async () => {
  let told = 0;
  page.addEventListener("skynet:host-cli-providers-changed", () => void (told += 1));
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    world.state = "ready";
    await engineReady();
    told = 0;
    world.fails = true;
    assert.deepEqual(await Promise.all([engineReady(), engineReady()]), [false, false]);
    const { reads } = world;
    await poll(2);
    assert.equal(world.reads, reads + 2, "two failed reads share one poll");
    world.fails = false;
    await poll(1);
    assert.equal(told, 1);
    await poll(3);
    assert.equal(world.reads, reads + 3, "an answer ends the poll");
    assert.equal(told, 1);
  } finally {
    world.fails = false;
    mock.timers.reset();
  }
});

test("the web version asks for no engine", async () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    world.local = false;
    world.fails = true;
    const { reads } = world;
    assert.equal(await engineReady(), false);
    await poll(3);
    assert.equal(world.reads, reads);
  } finally {
    world.local = true;
    world.fails = false;
    mock.timers.reset();
  }
});
