/** The organization's policy, on a real server without one and with a fake stream. */
import assert from "node:assert/strict";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { openLocalChat } from "../src/index.ts";
import { createManagedPolicy } from "../src/managed-policy.ts";
import { createPhoneAccess } from "../src/phone-access.ts";
import { startTestSidecar } from "./harness.ts";

/** A connection whose stream gives these items, and that counts the closed streams. */
const fake = (items: ReadonlyArray<unknown>) => {
  const state = { stopped: 0 };
  const subscribe = (_tag: string, _input: unknown, onItem: (item: unknown) => void) => {
    queueMicrotask(() => items.forEach(onItem));
    return () => void state.stopped++;
  };
  return { state, context: { connection: { subscribe } } as unknown as Context };
};

test("a computer without a policy file has no policy", async () => {
  const { sidecar } = await startTestSidecar();
  try {
    const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    try {
      assert.equal(await chat.managedPolicy.get(), null);
    } finally {
      await chat.close();
    }
  } finally {
    await sidecar.stop();
  }
});

test("the summary has the organization, its help page and the locked settings, but no secret", async () => {
  const managedPolicy = { organization: "Example Ltd", supportUrl: "https://example.invalid/help", lockedSettings: ["mcpServers", "promptSuggestionsEnabled"], limits: { telemetry: false, maxRuntimeMode: "auto-accept-edits", clients: ["desktop"], providers: { allowedDrivers: ["codex"], lockedInstanceFields: { codex: ["config.binaryPath"] } } } };
  const settings = { mcpServers: { docs: { env: { TOKEN: "secret" } } }, promptSuggestionsEnabled: false, telemetryTier: "full" };
  const { context, state } = fake([{ type: "settingsUpdated" }, { type: "snapshot", config: { managedPolicy, settings } }]);
  assert.deepEqual(await createManagedPolicy(context).get(), {
    organization: "Example Ltd",
    supportUrl: "https://example.invalid/help",
    lockedSettings: ["mcpServers", "promptSuggestionsEnabled"],
    values: { promptSuggestionsEnabled: false },
    limits: { telemetry: false, maxRuntimeMode: "auto-accept-edits", allowedDrivers: ["codex"], lockedInstanceFields: { codex: ["config.binaryPath"] } },
  });
  assert.equal(state.stopped, 1);
});

test("no answer in time is an error, not the answer that nothing is locked", async () => {
  const { context, state } = fake([]);
  await assert.rejects(createManagedPolicy(context, 20).get(), { code: "disconnected" });
  assert.equal(state.stopped, 1);
});

test("a policy without remote clients closes the access of other devices, and any other policy does not", async () => {
  const blockedWith = (limits: unknown) =>
    new Promise<boolean>((resolve, reject) => {
      const { context } = fake([
        { type: "snapshot", config: { managedPolicy: { organization: "Example Ltd", lockedSettings: [], limits }, directEndpoints: [] }, payload: { pairingLinks: [], clientSessions: [] } },
      ]);
      createPhoneAccess(context).watch(({ blocked }) => resolve(blocked), reject);
    });
  assert.equal(await blockedWith({ clients: ["desktop", "local-browser"] }), true);
  assert.equal(await blockedWith({ clients: ["desktop", "remote"] }), false);
  assert.equal(await blockedWith({ telemetry: false }), false);
});
