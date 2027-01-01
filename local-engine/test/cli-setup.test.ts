/** What T3 says of a CLI on this computer, its install with progress and cancel, and a sign-in that stopped halfway. */
import assert from "node:assert/strict";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { createProviders, toAccount } from "../src/providers.ts";
import { WS_METHODS } from "../src/t3.ts";
import { LocalChatError, type CliInstall } from "../src/types.ts";

const provider = { instanceId: "codex", driver: "codex", enabled: true, installed: true, version: "1.0.0", auth: { status: "authenticated" }, models: [], slashCommands: [], skills: [] };
type Provider = Parameters<typeof toAccount>[0];

test("an account has the versions, folders, set-up and picture that T3 reports", () => {
  const plain = toAccount(provider as unknown as Provider, undefined as never);
  assert.deepEqual([plain.installedVersion, plain.latestVersion, plain.folders, plain.setup, plain.icon], ["1.0.0", null, null, null, null]);
  const full = toAccount({
    ...provider,
    installedVersion: "1.1.0",
    versionAdvisory: { status: "behind_latest", currentVersion: "1.0.0", latestVersion: "1.2.0", canUpdate: true, updateCommand: "npm i -g codex" },
    runtimePaths: { homePath: "/accounts/one", shadowHomePath: "/accounts/two" },
    setup: { canAuthenticate: true, canInstall: false, documentationUrl: "https://docs.invalid" },
    iconUrl: "https://icons.invalid/a.svg",
  } as unknown as Provider, undefined as never);
  assert.deepEqual([full.version, full.installedVersion, full.latestVersion], ["1.0.0", "1.1.0", "1.2.0"]);
  assert.deepEqual([full.canUpdate, full.updateCommand, plain.canUpdate, plain.updateCommand], [true, "npm i -g codex", false, null]);
  assert.deepEqual(full.folders, { home: "/accounts/one", shadowHome: "/accounts/two" });
  assert.deepEqual(full.setup, { canSignIn: true, canInstall: false, help: "https://docs.invalid" });
  assert.equal(full.icon, "https://icons.invalid/a.svg");
  // T3 says null when the version on the disk is not known.
  assert.equal(toAccount({ ...provider, installedVersion: null } as unknown as Provider, undefined as never).installedVersion, null);
});

const downloading = { driver: "codex", operationId: "op-1", phase: "downloading", downloadedBytes: 5, totalBytes: 10, version: null, installedVersion: null, canRemove: false, message: "T3 Code downloads it" };

function engine(answer: (method: string, input: unknown) => unknown, stream: (method: string, item: (value: unknown) => void) => void = () => {}) {
  const calls: [string, unknown][] = [];
  let open = 0;
  const providers = createProviders({
    connection: {
      call: async (method: string, input: unknown) => {
        if (method === WS_METHODS.serverGetConfig) return { providers: [provider, { ...provider, instanceId: "claudeAgent", driver: "claudeAgent" }], settings: { providerInstances: {} } };
        calls.push([method, input]);
        return answer(method, input);
      },
      subscribe: (method: string, input: () => unknown, item: (value: unknown) => void) => {
        calls.push([method, input()]);
        open += 1;
        stream(method, item);
        return () => void (open -= 1);
      },
    },
  } as unknown as Context);
  return { providers, calls, open: () => open };
}

test("an install starts, tells its progress and stops", async () => {
  const fake = engine(
    (method) => ({ ...downloading, ...(method === WS_METHODS.providerInstallCancel ? { phase: "cancelled", operationId: null, message: null } : {}) }),
    (_, item) => item(downloading),
  );
  const step: CliInstall = { phase: "downloading", operation: "op-1", downloadedBytes: 5, totalBytes: 10, message: "Skynet downloads it" };
  const seen: CliInstall[] = [];
  const stop = fake.providers.watchInstall("codex", (install) => seen.push(install), assert.fail);
  assert.deepEqual(seen, [step]);
  assert.deepEqual(await fake.providers.startInstall("codex"), step);
  assert.deepEqual(await fake.providers.cancelInstall("codex", "op-1"), { ...step, phase: "cancelled", operation: null, message: null });
  assert.deepEqual(fake.calls, [
    [WS_METHODS.providerInstallSubscribe, { instanceId: "codex" }],
    [WS_METHODS.providerInstallStart, { instanceId: "codex" }],
    [WS_METHODS.providerInstallCancel, { instanceId: "codex", operationId: "op-1" }],
  ]);
  stop();
  assert.equal(fake.open(), 0);
});

test("a refused install says why, without the name of T3", async () => {
  const fake = engine(() => { throw new LocalChatError("refused", "T3 Code cannot install it.", { t3Tag: "ProviderSetupError" }); });
  for (const call of [fake.providers.startInstall("codex"), fake.providers.cancelInstall("codex", "op-1"), fake.providers.removeSignIn("codex", "one")]) {
    await assert.rejects(call, { code: "refused", message: "Skynet cannot install it.", t3Tag: "ProviderSetupError" });
  }
});

test("only sign-ins that stopped halfway can be taken back, and only for Codex", async () => {
  const fake = engine(() => ({}), (_, item) => {
    item({});
    item({ methods: [{ id: "chatgpt", name: "Sign in" }, { id: "done", name: "Done", canRemove: false }, { id: "half", name: "Half", canRemove: true }] });
  });
  assert.deepEqual(await fake.providers.unfinishedSignIns("codex"), [{ id: "half", name: "Half" }]);
  assert.equal(fake.open(), 0);
  assert.deepEqual(await fake.providers.unfinishedSignIns("claudeAgent"), []);
  assert.equal(fake.calls.length, 1);
  await fake.providers.removeSignIn("codex", "half");
  assert.deepEqual(fake.calls[1], [WS_METHODS.providerAuthRemoveMethod, { instanceId: "codex", methodId: "half" }]);
});
