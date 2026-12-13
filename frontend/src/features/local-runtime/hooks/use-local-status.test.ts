import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

// Each `/local/status` call waits until the test answers it, so a test can
// hold one request open while it starts another.
const stubs: Record<string, string> = {
  "@/shared/lib/api":
    "export const fetchWithAuthRetry = () => new Promise((resolve) => globalThis.__statusCalls.push(resolve));",
  "@/shared/lib/i18n": "export const tI18n = (key) => key;",
  "@/shared/lib/model-catalog":
    "export const cachedCatalog = () => null; export const cachedHostedCatalog = () => null; export const getHostedModelCatalog = async () => ({ models: [] });",
  "@/shared/lib/runtime-env": "export const getRuntimeEnv = () => ({ apiUrl: '' }); export const isLocalMode = () => true;",
  "../lib/subscription-model":
    "const none = () => null; export const isLocalModelRefusal = () => false; export const keyRetryDelayMs = () => 0; export const localMenuModels = () => []; export const replacedPickEffort = none; export const webAgentModel = none; export const webMenuModels = () => ({}); export const resolveLocalAgentModel = async (_m, _p, io) => (await io.loadStatus()).version;",
};

registerHooks({
  resolve(specifier, context, nextResolve) {
    const source = stubs[specifier];
    if (source !== undefined) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(source)}` };
    }
    return nextResolve(specifier, context);
  },
});

type Answer = (response: { ok: boolean; json: () => Promise<unknown> }) => void;
const calls: Answer[] = [];
(globalThis as { __statusCalls?: Answer[] }).__statusCalls = calls;

const { localAgentModel, refreshLocalStatus } = await import("./use-local-status.ts");

const answer = (call: Answer, version: string) => call({ ok: true, json: async () => ({ version }) });

test("a forced refresh does not reuse a request that started before a CLI update", async () => {
  const before = localAgentModel("any");
  assert.equal(calls.length, 1);

  refreshLocalStatus();
  assert.equal(calls.length, 2, "the refresh starts its own request");

  answer(calls[1], "after-update");
  answer(calls[0], "before-update");
  assert.equal(await before, "before-update");

  // The older answer arrived last but does not replace the newer status.
  assert.equal(await localAgentModel("any"), "after-update");
  assert.equal(calls.length, 2, "the cached status answers without a new request");
});
