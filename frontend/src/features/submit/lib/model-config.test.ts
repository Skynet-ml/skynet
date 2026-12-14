import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { afterEach, test } from "node:test";

const srcUrl = new URL("../../../", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    return nextResolve(specifier, context);
  },
});

const {
  economyEligible,
  keepEconomy,
  prepareModelConfig,
  startingParams,
  temperatureMax,
} = await import("./model-config.ts");

const managed = { name: "openai/gpt-default", economy_mode: true };
const globals = globalThis as { window?: unknown };

afterEach(() => {
  delete globals.window;
});

test("a managed model sends its economy choice", () => {
  assert.equal(economyEligible(managed), true);
  const sent = prepareModelConfig(managed);
  assert.equal(sent.extra?.economy_mode, true);
  assert.equal("economy_mode" in sent, false);
  assert.equal(prepareModelConfig({ name: "openai/gpt-default" }).extra, undefined);
});

test("own-key models never send economy", () => {
  const byok = { ...managed, token_source: "byok" as const, byok_provider: "openrouter" };
  assert.equal(economyEligible(byok), false);
  assert.equal(prepareModelConfig(byok).extra, undefined);
});

test("the Mac app neither offers nor sends economy", () => {
  globals.window = {
    __APP_ENV__: { apiUrl: "http://localhost:8000", appVersion: "1", localMode: true },
  };
  assert.equal(economyEligible(managed), false);
  assert.equal(prepareModelConfig(managed).extra, undefined);
});

test("a model picked in the dialog keeps the picker's economy choice", () => {
  const picked = { name: "anthropic/claude-default" };
  assert.equal(keepEconomy(picked, managed).economy_mode, true);
  assert.equal("economy_mode" in keepEconomy({ ...picked, economy_mode: true }, null), false);
});

void test("a picked model starts at its own temperature and a capped output limit", () => {
  assert.deepEqual(
    startingParams({
      value: "x-ai/grok",
      default_temperature: 0.7,
      max_output_tokens: 8192,
      takes_temperature: true,
    }),
    { temperature: 0.7, max_tokens: 8192 },
  );
  assert.deepEqual(
    startingParams({
      value: "acme/m",
      default_temperature: null,
      max_output_tokens: 128000,
      takes_temperature: true,
    }),
    { temperature: 1, max_tokens: 32768 },
  );
});

void test("a picked model whose listing carries no data starts with both fields empty", () => {
  assert.deepEqual(startingParams({ value: "acme/m" }), {
    temperature: undefined,
    max_tokens: undefined,
  });
  assert.deepEqual(startingParams({ value: "acme/m", takes_temperature: null }), {
    temperature: undefined,
    max_tokens: undefined,
  });
});

void test("a picked model's temperature stays in its range, and none goes to a model that takes none", () => {
  assert.equal(temperatureMax("openrouter/anthropic/claude-opus-4.5"), 1);
  assert.equal(temperatureMax("anthropic/claude-sonnet-5"), 1);
  assert.equal(temperatureMax("openrouter/openai/gpt-6"), 2);
  assert.equal(
    startingParams({
      value: "anthropic/claude-x",
      default_temperature: 1.5,
      takes_temperature: true,
    }).temperature,
    1,
  );
  assert.equal(
    startingParams({ value: "openai/gpt-6", takes_temperature: false }).temperature,
    undefined,
  );
});
