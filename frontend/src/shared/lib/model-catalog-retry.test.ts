import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const fixture = { providers: [], models: [{ value: "openrouter/example/model" }] };
const stubs: Record<string, string> = {
  "@/shared/lib/api": `export const getByokModels = async () => (${JSON.stringify(fixture)}); export const getHostedModels = getByokModels; export const fetchWithAuthRetry = (url, init) => fetch(url, init); export const hostedRunsAvailable = () => globalThis.__linked === true;`,
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: 'https://catalog.example.test' });",
  "@/shared/lib/messages": "export const msg = (key) => key;",
};
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/model-efforts") {
      return { shortCircuit: true, url: new URL("./model-efforts.ts", import.meta.url).href };
    }
    const source = stubs[specifier];
    return source === undefined
      ? nextResolve(specifier, context)
      : { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(source)}` };
  },
});

const store = new Map<string, string>();
let asked = 0;
let up = false;
let release = () => {};
let gate: Promise<void> | null = new Promise((resolve) => (release = resolve));
Object.assign(globalThis, {
  window: {},
  localStorage: {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => store.set(key, value),
  },
  fetch: async () => {
    asked += 1;
    await gate;
    return up ? Response.json(fixture) : new Response("{}", { status: 503 });
  },
});

void test("a failed first load rejects, keeps no empty list, and the next ask tries again", async () => {
  const catalog = await import("./model-catalog.ts");
  // The load that starts with the module is still open here.
  const first = catalog.getModelCatalog();
  gate = null;
  release();
  await assert.rejects(first, /503/);
  assert.equal(catalog.cachedCatalog(), null);
  assert.equal(asked, 1, "the first reader joins the early load");
  up = true;
  assert.deepEqual(await catalog.getModelCatalog(), fixture);
  assert.deepEqual(catalog.cachedCatalog(), fixture);
  await catalog.getModelCatalog();
  assert.equal(asked, 2, "a good list is not read again");
});

void test("a failed load falls back to the list of the last visit", async () => {
  up = false;
  assert.ok(store.size > 0, "the good list was stored");
  const again = "./model-catalog.ts?next-visit";
  const catalog = (await import(again)) as typeof import("./model-catalog.ts");
  assert.deepEqual(await catalog.getModelCatalog(), fixture);
});
