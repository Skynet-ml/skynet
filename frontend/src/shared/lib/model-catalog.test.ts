import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { CatalogModel } from "@/shared/types/api";

// The catalog module fetches through these at load; the ranking helpers don't need them.
const stubs: Record<string, string> = {
  "@/shared/lib/messages": "export const msg = (key) => key;",
  "@/shared/lib/api":
    "export const getByokModels = async (source, chat) => globalThis.__byokReplies?.[chat ? 'chat' : (source ?? 'local')]?.shift() ?? { providers: [], models: [] }; export const getHostedModels = getByokModels; export const fetchWithAuthRetry = (url, init) => fetch(url, init); export const hostedRunsAvailable = () => true;",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: '' });",
};

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/lib/model-efforts") {
      return { shortCircuit: true, url: new URL("./model-efforts.ts", import.meta.url).href };
    }
    const source = stubs[specifier];
    if (source !== undefined) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(source)}` };
    }
    return nextResolve(specifier, context);
  },
});

const {
  getByokModelCatalog,
  getChatKeyCatalog,
  getHostedByokModelCatalog,
  invalidateByokModelCatalog,
  isSavedKeyPick,
  onByokModelCatalogChange,
  openedChatPick,
  rankModels,
  savedKeyRows,
  storedKeyPick,
} = await import("./model-catalog.ts");

function model(value: string, fields: Partial<CatalogModel> = {}): CatalogModel {
  return {
    value,
    label: value,
    provider: "openrouter",
    supports_thinking: true,
    supports_vision: false,
    available: true,
    ...fields,
  };
}

const values = (models: CatalogModel[]) => models.map((m) => m.value);

test("best value ranks scored models by points per blended dollar, then lists the rest by name", () => {
  const ranked = rankModels(
    [
      model("unrated", { input_cost_per_token: 1e-6, output_cost_per_token: 1e-6 }),
      model("pricey-genius", { intelligence_index: 70, input_cost_per_token: 10e-6, output_cost_per_token: 10e-6 }),
      model("beaten", { intelligence_index: 40, input_cost_per_token: 2e-6, output_cost_per_token: 2e-6 }),
      model("cheap-mid", { intelligence_index: 50, input_cost_per_token: 1e-6, output_cost_per_token: 1e-6 }),
      model("unpriced", { intelligence_index: 60 }),
    ],
    "best_value",
  );
  assert.deepEqual(values(ranked), ["cheap-mid", "beaten", "pricey-genius", "unpriced", "unrated"]);
});

test("best value sorts by points per dollar, not by lab", () => {
  const ranked = rankModels(
    [
      model("glm-flash", { intelligence_index: 42, input_cost_per_token: 0.03e-6, output_cost_per_token: 0.03e-6, lab_tier: 2 }),
      model("grok", { intelligence_index: 46, input_cost_per_token: 2e-6, output_cost_per_token: 2e-6, lab_tier: 1 }),
      model("haiku", { intelligence_index: 43, input_cost_per_token: 0.1e-6, output_cost_per_token: 0.1e-6, lab_tier: 0 }),
      model("sol", { intelligence_index: 52, input_cost_per_token: 2e-6, output_cost_per_token: 2e-6, lab_tier: 0 }),
    ],
    "best_value",
  );
  assert.deepEqual(values(ranked), ["glm-flash", "haiku", "sol", "grok"]);
});

test("best value puts free models first, the higher score first", () => {
  const ranked = rankModels(
    [
      model("cheap-mid", { intelligence_index: 50, input_cost_per_token: 1e-6, output_cost_per_token: 1e-6 }),
      model("free-low", { intelligence_index: 20, input_cost_per_token: 0, output_cost_per_token: 0 }),
      model("free-high", { intelligence_index: 30, input_cost_per_token: 0, output_cost_per_token: 0 }),
    ],
    "best_value",
  );
  assert.deepEqual(values(ranked), ["free-high", "free-low", "cheap-mid"]);
});

test("best value blends input and output prices 3:1, so a dear output is not hidden", () => {
  // Qwen3.8 27B's real prices: a cheap input once ranked it far first.
  const ranked = rankModels(
    [
      model("cheap-in-dear-out", { intelligence_index: 20, input_cost_per_token: 0.035e-6, output_cost_per_token: 1.5e-6 }),
      model("balanced", { intelligence_index: 30, input_cost_per_token: 0.1e-6, output_cost_per_token: 0.2e-6 }),
    ],
    "best_value",
  );
  assert.deepEqual(values(ranked), ["balanced", "cheap-in-dear-out"]);
});

test("best value puts a model without an output price after the ranked ones", () => {
  const models = [
    model("input-only", { intelligence_index: 40, input_cost_per_token: 1e-6 }),
    model("priced", { intelligence_index: 10, input_cost_per_token: 1e-6, output_cost_per_token: 1e-6 }),
  ];
  assert.deepEqual(values(rankModels(models, "best_value")), ["priced", "input-only"]);
});

test("smartest sorts by intelligence index and lists the unrated last", () => {
  const ranked = rankModels(
    [model("none"), model("mid", { intelligence_index: 50 }), model("top", { intelligence_index: 70 })],
    "smartest",
  );
  assert.deepEqual(values(ranked), ["top", "mid", "none"]);
});

test("fastest sorts by throughput and lists the unmeasured last, by name", () => {
  const ranked = rankModels(
    [
      model("unmeasured"),
      model("slow", { throughput_tps: 50 }),
      model("fast", { throughput_tps: 300 }),
      model("zero", { throughput_tps: 0 }),
    ],
    "fastest",
  );
  assert.deepEqual(values(ranked), ["fast", "slow", "unmeasured", "zero"]);
});

test("ties break by score, then by name, never by catalog order", () => {
  const ranked = rankModels(
    [
      model("z-b", { display_name: "Zed", throughput_tps: 100, intelligence_index: 40 }),
      model("a-low", { display_name: "Alpha", throughput_tps: 100, intelligence_index: 30 }),
      model("m-tie", { display_name: "Beta", throughput_tps: 100, intelligence_index: 40 }),
    ],
    "fastest",
  );
  assert.deepEqual(values(ranked), ["m-tie", "z-b", "a-low"]);
});

test("every tab ignores alphabetical and provider order", () => {
  const models = [
    model("anthropic/a", { intelligence_index: 30, input_cost_per_token: 1.6e-6, output_cost_per_token: 1.6e-6, throughput_tps: 40 }),
    model("google/b", { intelligence_index: 60, input_cost_per_token: 3e-6, output_cost_per_token: 3e-6, throughput_tps: 200 }),
    model("openai/c", { intelligence_index: 45, input_cost_per_token: 2e-6, output_cost_per_token: 2e-6, throughput_tps: 90 }),
  ];
  assert.deepEqual(values(rankModels(models, "smartest")), ["google/b", "openai/c", "anthropic/a"]);
  assert.deepEqual(values(rankModels(models, "best_value")), ["openai/c", "google/b", "anthropic/a"]);
  assert.deepEqual(values(rankModels(models, "fastest")), ["google/b", "openai/c", "anthropic/a"]);
});

test("a BYOK list with no scores keeps every model pickable in every tab", () => {
  const byok = [model("openai/gpt-x"), model("anthropic/claude-y"), model("google/gemini-z")];
  for (const tab of ["best_value", "smartest", "fastest"] as const) {
    assert.deepEqual(values(rankModels(byok, tab)), ["anthropic/claude-y", "google/gemini-z", "openai/gpt-x"], tab);
  }
  assert.deepEqual(rankModels([], "best_value"), []);
});

test("the web BYOK catalog fetches again on each open, so a key added on the web shows", async () => {
  const thinker = model("openrouter/openai/gpt-5", { reasoning_efforts: ["low", "medium", "high"] });
  const replies = [
    { providers: [], models: [] },
    { providers: [], models: [thinker] },
  ];
  Object.assign(globalThis, { window: {}, __byokReplies: { hosted: replies } });
  try {
    assert.deepEqual((await getHostedByokModelCatalog()).models, []);
    assert.deepEqual(values((await getHostedByokModelCatalog()).models), ["openrouter/openai/gpt-5"]);
    assert.equal(replies.length, 0);
  } finally {
    Reflect.deleteProperty(globalThis, "window");
    Reflect.deleteProperty(globalThis, "__byokReplies");
  }
});

test("the Mac's BYOK catalog keeps custom-endpoint rows out of the run picker", async () => {
  // A run refuses a custom endpoint's keyed row, so only the chat menu lists it.
  const thinker = model("openai/gpt-5", { provider: "openai", reasoning_efforts: ["low", "medium", "high"] });
  const plain = { supports_thinking: false, reasoning_efforts: [] };
  const silk = model("silk::openai/silk-large", { provider: "silk", byok_provider: "silk", ...plain });
  const silkThinker = model("silk::openai/silk-think", {
    provider: "silk",
    byok_provider: "silk",
    supports_thinking: true,
    reasoning_efforts: ["low", "medium", "high"],
  });
  const vendorPlain = model("openai/gpt-4o-mini", { provider: "openai", ...plain });
  const reply = {
    providers: [
      { slug: "openai", label: "OpenAI", has_env_key: true },
      { slug: "silk", label: "Silk", default_base_url: "https://api.silk.example/v1", has_env_key: true },
    ],
    models: [thinker, silk, silkThinker, vendorPlain],
  };
  Object.assign(globalThis, { window: {}, __byokReplies: { local: [reply] } });
  try {
    assert.deepEqual(values((await getByokModelCatalog()).models), ["openai/gpt-5", "openai/gpt-4o-mini"]);
  } finally {
    invalidateByokModelCatalog();
    Reflect.deleteProperty(globalThis, "window");
    Reflect.deleteProperty(globalThis, "__byokReplies");
  }
});

test("a key change drops the cached BYOK catalog and tells each listener until it unsubscribes", async () => {
  const reply = (slug: string) => ({
    providers: [{ slug, label: slug, has_env_key: true }],
    models: [model(`openai/${slug}-large`, { provider: slug, byok_provider: slug })],
  });
  Object.assign(globalThis, { window: {}, __byokReplies: { local: [reply("first"), reply("second")] } });
  let calls = 0;
  const unsubscribe = onByokModelCatalogChange(() => {
    calls += 1;
  });
  try {
    invalidateByokModelCatalog();
    assert.equal(calls, 1);
    assert.deepEqual(values((await getByokModelCatalog()).models), ["openai/first-large"]);
    assert.deepEqual(values((await getByokModelCatalog()).models), ["openai/first-large"]);
    invalidateByokModelCatalog();
    assert.equal(calls, 2);
    assert.deepEqual(values((await getByokModelCatalog()).models), ["openai/second-large"]);
    unsubscribe();
    invalidateByokModelCatalog();
    assert.equal(calls, 2);
  } finally {
    unsubscribe();
    Reflect.deleteProperty(globalThis, "window");
    Reflect.deleteProperty(globalThis, "__byokReplies");
  }
});

test("each saved key's row names its key once, and never becomes the default model", () => {
  const rows = savedKeyRows({
    providers: [],
    models: [
      model("openai/gpt-4o", { byok_provider: "openai", is_default: true, featured: true }),
      model("openrouter/openai/gpt-4o", { byok_provider: "openrouter" }),
      model("home::openai/local", { byok_provider: "home" }),
      model("openai/off", { byok_provider: "openai", available: false }),
      model("openrouter/acme/credit"),
    ],
  });
  assert.deepEqual(values(rows), [
    "openai::openai/gpt-4o",
    "openrouter::openrouter/openai/gpt-4o",
    "home::openai/local",
  ]);
  assert.ok(rows.every((row) => !row.is_default && !row.featured && isSavedKeyPick(row.value)));
  assert.equal(isSavedKeyPick("openrouter/acme/credit"), false);
  assert.equal(isSavedKeyPick(null), false);
});

test("the chat asks for the custom endpoints' models, and a bad answer is an error", async () => {
  const replies = globalThis as typeof globalThis & { __byokReplies?: Record<string, unknown[]> };
  const listed = { providers: [], models: [model("home::openai/local", { byok_provider: "home" })] };
  replies.__byokReplies = { chat: [listed, "no"], local: [] };
  assert.deepEqual(await getChatKeyCatalog(), listed);
  await assert.rejects(getChatKeyCatalog());
  delete replies.__byokReplies;
});

test("a stored chat gives back the key pick of its last reply that names a model", () => {
  const key = { role: "assistant", model: "openai::openai/gpt-4o" };
  const credit = { role: "assistant", model: "openrouter/acme/credit" };
  assert.equal(storedKeyPick([credit, { role: "user" }, key]), key.model);
  // A stopped reply names no model.
  assert.equal(storedKeyPick([key, { role: "user" }, { role: "assistant" }]), key.model);
  assert.equal(storedKeyPick([key, credit]), null);
  assert.equal(storedKeyPick([]), null);
});

test("a chat opens with its stored key pick one time, and a pick made meanwhile stays", () => {
  const stored = "openai::openai/gpt-4o";
  const messages = [{ role: "user" }, { role: "assistant", model: stored }];
  const loading = openedChatPick(null, "a", null, []);
  assert.equal(loading.pick, null);
  const loaded = openedChatPick(loading.opened, "a", null, messages);
  assert.equal(loaded.pick, stored);
  // The user moves the open chat to credit; new messages do not bring the key back.
  assert.equal(openedChatPick(loaded.opened, "a", "openrouter/acme/credit", messages).pick, null);
  // The messages arrive after the user picked a model.
  assert.equal(openedChatPick(loading.opened, "a", "openrouter/acme/credit", messages).pick, null);
  // The first chat's late state never decides for the next chat.
  assert.equal(openedChatPick(loaded.opened, "b", null, messages).pick, stored);
  assert.equal(openedChatPick(null, "a", stored, messages).pick, null);
});
