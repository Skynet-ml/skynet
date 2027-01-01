/** The page learns one time that an engine that did not run runs again. The engine is a fake. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { mock, test } from "node:test";

const world = {
  state: "ready",
  fails: false,
  reads: 0,
  local: true,
  /** The engine stopped, and its state is still the old one. */
  lost: false,
  /** The answer of the next read only. */
  slow: null as Promise<{ state: string }> | null,
};
const page = Object.assign(new EventTarget(), { setTimeout: (run: () => void, ms: number) => setTimeout(run, ms) });
Object.assign(globalThis, { world, window: page });
const data = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
const stubs: Record<string, string> = {
  "@/features/local-engine": data("export class EngineError extends Error { constructor(code) { super(code); this.code = code; } } export const engineCall = async () => { if (world.lost) throw new EngineError('disconnected'); return []; }; export const engineStatus = async () => { world.reads += 1; const { slow } = world; world.slow = null; if (slow) return slow; if (world.fails) throw new Error('no answer'); return { state: world.state, message: null }; };"),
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
const { engineAccounts, engineReady } = await import("./engine-accounts.ts");

/** Lets the poll of a starting engine ask `times` more. */
async function poll(times: number) {
  for (let i = 0; i < times; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
    mock.timers.tick(2_000);
  }
  await new Promise((resolve) => setImmediate(resolve));
}

test("an engine that was off or failed and runs again tells it one time, and only through the poll", async () => {
  let told = 0;
  page.addEventListener("skynet:host-cli-providers-changed", () => void (told += 1));
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    assert.equal(await engineReady(), true);
    await poll(2);
    assert.equal(told, 0, "an engine that always ran is no news");
    for (const down of ["off", "failed"]) {
      told = 0;
      world.state = down;
      assert.equal(await engineReady(), false);
      const { reads } = world;
      await poll(2);
      assert.equal(world.reads, reads, "no poll while the engine is down");
      world.state = "ready";
      await Promise.all([engineReady(), engineReady()]);
      assert.equal(await engineReady(), true);
      assert.equal(told, 0, "the answer of a list is no event");
      await poll(3);
      assert.equal(told, 1);
    }
  } finally {
    mock.timers.reset();
  }
});

test("lists that read again at each event, with reads that fail again and again, make no fast loop", async () => {
  let told = 0;
  const lists = () => {
    told += 1;
    // One read of each burst fails.
    world.fails = told < 50;
    void engineReady();
    world.fails = false;
    for (let i = 0; i < 11; i += 1) void engineReady();
  };
  mock.timers.enable({ apis: ["setTimeout"] });
  page.addEventListener("skynet:host-cli-providers-changed", lists);
  try {
    world.fails = true;
    void engineReady();
    world.fails = false;
    await engineReady();
    for (let i = 0; i < 20; i += 1) await new Promise((resolve) => setImmediate(resolve));
    assert.equal(told, 0, "no event before the poll");
    await poll(3);
    assert.equal(told, 3, "at most one event for each wait of the poll");
  } finally {
    page.removeEventListener("skynet:host-cli-providers-changed", lists);
    await poll(2);
    mock.timers.reset();
  }
});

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

test("the poll goes by the newest answer when its own read answers last", async () => {
  let told = 0;
  const tell = () => void (told += 1);
  page.addEventListener("skynet:host-cli-providers-changed", tell);
  mock.timers.enable({ apis: ["setTimeout"] });
  world.fails = false;
  try {
    for (const [late, newest, news] of [["off", "ready", 1], ["starting", "ready", 1], ["no answer", "ready", 1], ["ready", "off", 0]] as const) {
      const order = `${late} after ${newest}`;
      told = 0;
      world.state = "starting";
      assert.equal(await engineReady(), false);
      let answer = () => {};
      world.slow = new Promise((resolve, reject) => {
        answer = () => (late === "no answer" ? reject(new Error(late)) : resolve({ state: late }));
      });
      await poll(1);
      world.state = newest;
      assert.equal(await engineReady(), newest === "ready");
      assert.equal(told, 0, order);
      answer();
      await poll(0);
      assert.equal(told, news, order);
      const { reads } = world;
      await poll(2);
      assert.equal(world.reads, reads, `the poll ends: ${order}`);
    }
  } finally {
    page.removeEventListener("skynet:host-cli-providers-changed", tell);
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

test("a read that fails after a newer read said ready starts the poll, which tells it one time", async () => {
  let told = 0;
  const tell = () => void (told += 1);
  page.addEventListener("skynet:host-cli-providers-changed", tell);
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    world.state = "ready";
    let fail = () => {};
    world.slow = new Promise((_resolve, reject) => (fail = () => reject(new Error("no answer"))));
    const late = engineReady();
    assert.equal(await engineReady(), true);
    told = 0;
    fail();
    assert.equal(await late, true);
    const { reads } = world;
    await poll(3);
    assert.equal(world.reads, reads + 1);
    assert.equal(told, 1);
  } finally {
    page.removeEventListener("skynet:host-cli-providers-changed", tell);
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

test("accounts that a stopped engine cannot give are news when it runs again", async () => {
  let told = 0;
  const tell = () => void (told += 1);
  page.addEventListener("skynet:host-cli-providers-changed", tell);
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    world.state = "ready";
    world.lost = true;
    assert.equal(await engineAccounts(), null);
    world.lost = false;
    await poll(1);
    assert.equal(told, 1);
  } finally {
    world.lost = false;
    page.removeEventListener("skynet:host-cli-providers-changed", tell);
    mock.timers.reset();
  }
});

test("a page that waits for an engine that is off asks again when the user comes back to it", async () => {
  let told = 0;
  const tell = () => void (told += 1);
  page.addEventListener("skynet:host-cli-providers-changed", tell);
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    world.state = "off";
    await engineReady();
    world.state = "ready";
    page.dispatchEvent(new Event("focus"));
    await poll(2);
    assert.equal(told, 1);
    const { reads } = world;
    page.dispatchEvent(new Event("focus"));
    await poll(2);
    assert.equal(world.reads, reads, "no read while nothing waits");
  } finally {
    page.removeEventListener("skynet:host-cli-providers-changed", tell);
    mock.timers.reset();
  }
});
