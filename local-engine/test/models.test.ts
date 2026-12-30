/** Models and abilities of each CLI, and reply suggestions. */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { startTurnsChat } from "../fake/turns-chat.ts";
import { T3Connection } from "../src/connection.ts";
import { WS_METHODS } from "../src/t3.ts";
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
  assert.equal(byAccount.get("pi")?.replySuggestions, true);
  for (const driver of ["fx", "kiro", "antigravity", "turns_a"]) assert.equal(byAccount.get(driver)?.replySuggestions, null, driver);
  assert.equal(byAccount.get("codex")?.steer, true);
  assert.deepEqual(await run.chat.models.list("turns_a"), byAccount.get("turns_a")?.models);
  await assert.rejects(run.chat.models.list("nobody"), { code: "not_found" });
});

test("favourites, the default model and suggestions are kept in T3's settings", async () => {
  const { models, suggestions } = run.chat;
  assert.deepEqual(await models.preferences(), { favorites: [], defaultModel: null });
  await models.setFavorite("turns_a", "small", true);
  await models.setDefault({ account: "turns_a", model: "small", options: { effort: "high" } });
  assert.deepEqual(await models.preferences(), {
    favorites: [{ account: "turns_a", model: "small" }],
    defaultModel: { account: "turns_a", model: "small", options: { effort: "high" } },
  });
  await models.setFavorite("turns_a", "small", false);
  await models.setDefault();
  assert.deepEqual(await models.preferences(), { favorites: [], defaultModel: null });
  const before = await suggestions.enabled();
  assert.equal(await suggestions.enabled(!before), !before);
  assert.equal(await suggestions.enabled(), !before);
  assert.equal(await suggestions.enabled(before), before);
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
