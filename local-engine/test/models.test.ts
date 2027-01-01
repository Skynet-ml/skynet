/** Models and abilities of each CLI, and reply suggestions. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { T3Connection } from "../src/connection.ts";
import { WS_METHODS } from "../src/t3.ts";
import { createModels, toModel } from "../src/models.ts";
import { Shell } from "../src/shell.ts";
import { createSuggestions } from "../src/suggestions.ts";

let run: Awaited<ReturnType<typeof startTurnsChat>>;
before(async () => { run = await startTurnsChat(); });
after(() => run?.close());

test("listClis names every CLI account with its models and abilities", async () => {
  const view = await run.open("models");
  await view.send("hello");
  await view.ends(1);
  const clis = await run.chat.models.listClis();
  if (process.env["DUMP"]) for (const { models, ...cli } of clis) console.log(JSON.stringify(cli), models.length, JSON.stringify(models[0]));
  const byAccount = new Map(clis.map((cli) => [cli.account, cli]));
  assert.deepEqual([byAccount.get("turns_a")?.driver, byAccount.get("turns_a")?.name, byAccount.get("turns_a")?.steer], ["acpRegistry", "agent-a", null]);
  // The session says it: this CLI has no way to join a running turn.
  await view.until(() => view.updates.some((update) => update.type === "chat" && update.snapshot.steer === false && update.snapshot.steerFiles === false) || undefined, "the steering of the session");
  assert.equal(byAccount.get("turns_a")?.planMode, true);
  assert.deepEqual(byAccount.get("turns_a")?.models.find((model) => model.id === "small")?.options.find((option) => option.id === "effort"), {
    id: "effort", label: "Effort", type: "select", current: "low", role: "reasoning",
    choices: [{ id: "low", label: "Low", isDefault: false }, { id: "high", label: "High", isDefault: false }],
  });
  assert.equal(byAccount.get("pi")?.planMode, false);
  for (const driver of ["claudeAgent", "codex", "githubCopilot", "opencode", "cursor", "muse", "pi", "kiro", "antigravity", "fx"]) {
    assert.ok(clis.some((cli) => cli.driver === driver), driver);
  }
  assert.equal(byAccount.get("turns_b")?.name, "agent-b");
  assert.equal(byAccount.get("claudeAgent")?.enabled, false);
  assert.equal(byAccount.get("claudeAgent")?.replySuggestions, true);
  // T3 goes on with a session only in an account of the same driver and key.
  for (const account of ["claudeAgent", "codex", "turns_a"]) assert.ok(byAccount.get(account)?.continuation, account);
  assert.notEqual(byAccount.get("turns_a")?.continuation, byAccount.get("turns_b")?.continuation);
  assert.equal(byAccount.get("pi")?.replySuggestions, true);
  for (const driver of ["fx", "kiro", "antigravity", "turns_a"]) assert.equal(byAccount.get(driver)?.replySuggestions, null, driver);
  assert.equal(byAccount.get("codex")?.steer, true);
  assert.deepEqual(await run.chat.models.list("turns_a"), byAccount.get("turns_a")?.models);
  await assert.rejects(run.chat.models.list("nobody"), { code: "not_found" });
});

test("a CLI tells the service of each model, and the models that need an update", async () => {
  const model = { slug: "m", name: "M", isCustom: false, capabilities: null };
  assert.equal(toModel(model as never).service, undefined);
  assert.equal(toModel({ ...model, supportsAudioInput: false } as never).acceptsAudio, undefined);
  assert.equal(toModel({ ...model, supportsAudioInput: true } as never).acceptsAudio, true);
  const provider = {
    instanceId: "fx", driver: "fx", enabled: true, installed: true,
    models: [{ ...model, subProvider: "Vertex" }],
    subProviders: [{ name: "Vertex", unavailableReason: "signed out" }, { name: "Bedrock" }],
    updateRequiredModels: [{ slug: "n", name: "N", minVersion: "3.0.0" }],
  };
  const connection = { call: async () => ({ providers: [provider] }) } as never;
  const [cli] = await createModels({ connection, shell: null as never }).listClis();
  assert.equal(cli!.models[0]!.service, "Vertex");
  assert.deepEqual(cli!.services, [{ name: "Vertex", unavailable: "signed out" }, { name: "Bedrock", unavailable: null }]);
  assert.deepEqual(cli!.needsUpdate, [{ id: "n", name: "N", minVersion: "3.0.0" }]);
});

test("only a name from the vendor's own list is public, and every other one is custom", async () => {
  const model = (slug: string, more = {}) => ({ slug, name: slug, isCustom: false, capabilities: null, ...more });
  const cli = (instanceId: string, driver: string, type: string | undefined, models: object[], more: object = {}, auth: object = {}) =>
    ({ instanceId, driver, status: "ready", auth: { status: "authenticated", type, ...auth }, models, ...more });
  const own = model("acme-secret", { isCustom: true });
  const providers = [
    cli("codex", "codex", "chatgpt", [model("gpt-5.5", { aliases: ["best"] }), own]),
    cli("codex-work", "codex", undefined, [model("acme-gateway")], {}, { endpoint: "gateway.example.invalid" }),
    cli("codex-late", "codex", "apiKey", [model("acme-late")], { modelsIncomplete: true }),
    cli("codex-off", "codex", "apiKey", [model("acme-off")], { status: "error" }),
    cli("claudeAgent", "claudeAgent", "bedrock", [model("acme-bedrock")]),
    cli("opencode", "opencode", "apiKey", [model("acme/open")]),
    cli("else", "acme-driver", "apiKey", [model("acme-x")]),
  ];
  const { publicName } = createModels({ connection: { call: async () => ({ providers }) } as never, shell: null as never });
  for (const name of ["gpt-5.5", "best", "openai/gpt-5.5", "gpt-5.5-20260101", "gpt-5.5-high"]) assert.equal(await publicName("codex", name), "gpt-5.5", name);
  // Another account of the same CLI can use the vendor's list.
  assert.equal(await publicName("codex-work", "gpt-5.5"), "gpt-5.5");
  for (const [account, name] of [["codex", "acme-secret"], ["codex", "not-in-a-list"], ["codex-work", "acme-gateway"], ["codex-late", "acme-late"], ["codex-off", "acme-off"], ["claudeAgent", "acme-bedrock"], ["opencode", "acme/open"]] as const) {
    assert.equal(await publicName(account, name), `custom:${providers.find((one) => one.instanceId === account)!.driver}`, name);
  }
  for (const account of ["else", "nobody"]) assert.equal(await publicName(account, "gpt-5.5"), "custom:unknown");
});

test("favourites, the default model and suggestions are kept in T3's settings", async () => {
  const { models, suggestions } = run.chat;
  assert.deepEqual(await models.preferences(), { favorites: [], defaultModel: null, fallbackModel: null });
  await models.setFavorite("turns_a", "small", true);
  await models.setDefault({ account: "turns_a", model: "small", options: { effort: "high" } });
  assert.deepEqual(await models.preferences(), {
    favorites: [{ account: "turns_a", model: "small" }],
    defaultModel: { account: "turns_a", model: "small", options: { effort: "high" } },
    fallbackModel: null,
  });
  assert.deepEqual(await models.forNewChat("/no/project"), { model: { account: "turns_a", model: "small", options: { effort: "high" } }, usedUp: null });
  await models.setFallback({ account: "turns_b", model: "small" });
  assert.deepEqual((await models.preferences()).fallbackModel, { account: "turns_b", model: "small" });
  await models.setFallback(null);
  await models.setFavorite("turns_a", "small", false);
  await models.setDefault();
  assert.deepEqual(await models.preferences(), { favorites: [], defaultModel: null, fallbackModel: null });
  const before = await suggestions.enabled();
  assert.equal(await suggestions.enabled(!before), !before);
  assert.equal(await suggestions.enabled(), !before);
  assert.equal(await suggestions.enabled(before), before);
});

test("the lists of an older app are copied once; later lists replace only what they name", async () => {
  const own = await startTurnsChat();
  try {
    const { models } = own.chat;
    assert.deepEqual(await models.lists(), { favorites: null, accounts: null });
    // Nothing to copy does not count as a choice.
    await models.copyLists([{ account: "turns_a", favorites: [], hidden: [], order: [] }]);
    assert.deepEqual(await models.lists(), { favorites: null, accounts: null });
    await models.copyLists([
      { account: "turns_a", favorites: ["small", "big"], hidden: ["old"], order: ["big", "small"] },
      { account: "turns_b", favorites: ["small"], hidden: [], order: [] },
    ]);
    const copied = {
      favorites: [{ account: "turns_a", model: "small" }, { account: "turns_a", model: "big" }, { account: "turns_b", model: "small" }],
      accounts: [{ account: "turns_a", hidden: ["old"], order: ["big", "small"] }],
    };
    assert.deepEqual(await models.lists(), copied);
    await models.copyLists([{ account: "turns_a", favorites: ["late"], hidden: ["late"], order: ["late"] }]);
    assert.deepEqual(await models.lists(), copied, "a second copy changes nothing");

    await models.setLists("turns_a", { favorites: ["big"], hidden: ["older"] });
    assert.deepEqual(await models.lists(), {
      favorites: [{ account: "turns_a", model: "big" }, { account: "turns_b", model: "small" }],
      accounts: [{ account: "turns_a", hidden: ["older"], order: ["big", "small"] }],
    });
    await models.setLists("turns_a", { order: ["small"] });
    assert.deepEqual((await models.lists()).accounts, [{ account: "turns_a", hidden: ["older"], order: ["small"] }]);
  } finally {
    await own.close();
  }
});

test("a new chat takes the fallback model only while the account of its default model has no usage left", async () => {
  const provider = (instanceId: string, usedPercent: number, more: object = {}) => ({
    instanceId, driver: "codex", enabled: true, installed: true, auth: { status: "authenticated" }, models: [],
    usageLimits: { checkedAt: "", windows: [{ id: "session", kind: "session", label: "Session", usedPercent, resetsAt: "2999-01-01T00:00:00.000Z" }] }, ...more,
  });
  const selection = (instanceId: string) => ({ instanceId, model: "small" });
  const start = (providers: object[], more: object = {}, folder?: string) => createModels({
    connection: {
      call: async () => ({ providers, settings: { defaultModelSelection: selection("a"), fallbackModelSelection: selection("b"), projectSettingsOverrides: {}, providerInstances: Object.fromEntries(["a", "b", "c"].map((each) => [each, { driver: "codex", enabled: true }])), textGenerationModelSelection: selection("a"), textGenerators: {}, ...more } }),
    } as never,
    shell: { ready: async () => {}, projectIdForFolder: (path: string) => (path === "/work/own" ? "p1" : undefined) } as never,
  }).forNewChat(folder);
  const [a, b] = [{ account: "a", model: "small" }, { account: "b", model: "small" }];
  assert.deepEqual(await start([provider("a", 40), provider("b", 0)]), { model: a, usedUp: null });
  assert.deepEqual(await start([provider("a", 100), provider("b", 0)]), { model: b, usedUp: { account: "a", resetsAt: "2999-01-01T00:00:00.000Z" } });
  assert.deepEqual((await start([provider("a", 100), provider("b", 100)])).model, a);
  assert.deepEqual((await start([provider("a", 100), provider("b", 0, { auth: { status: "unauthenticated" } })])).model, a);
  assert.deepEqual((await start([provider("a", 100), provider("b", 0)], { fallbackModelSelection: null })).model, a);
  const own = { projectSettingsOverrides: { p1: { defaultModelSelection: selection("c") } } };
  assert.deepEqual(await start([provider("a", 100), provider("b", 0), provider("c", 0)], own, "/work/own/"), { model: { account: "c", model: "small" }, usedUp: null });
});

test("suggestions: a CLI without them gives null", async () => {
  const connection = await T3Connection.connect({ httpBaseUrl: run.sidecar.httpBaseUrl, credential: run.sidecar.bootstrapToken }).catch(() => null);
  if (!connection) return assert.fail("no second connection");
  try {
    const config = await connection.call(WS_METHODS.serverGetConfig, {});
    if (process.env["DUMP"]) console.log("promptSuggestionsEnabled", config.settings.promptSuggestionsEnabled);
    const shell = new Shell(connection);
    const first = await new Promise((resolve, reject) => createSuggestions({ connection, shell }).watch("models", resolve, reject));
    assert.equal(first, null);
    shell.close();
  } finally {
    await connection.close();
  }
});
