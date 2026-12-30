import assert from "node:assert/strict";
import { test } from "node:test";
import {
  arrangeCliModels,
  contextChoice,
  menuRowValue,
  moveCliModel,
  typedModelProblem,
  type CliModelPrefs,
} from "./cli-model-list.ts";

const rows = (...values: string[]) => values.map((value) => ({ value }));
const prefs = (change: Partial<CliModelPrefs>): CliModelPrefs => ({
  favoriteModels: [],
  hiddenModels: [],
  modelOrder: [],
  customModels: [],
  ...change,
});
const cliOf = ({ value }: { value: string }) =>
  value.startsWith("openrouter/") ? null : value.slice(0, value.indexOf("/"));
const arrange = (
  values: string[],
  choices: Record<string, Partial<CliModelPrefs>>,
  current: string | null = null,
) =>
  arrangeCliModels(
    rows(...values),
    cliOf,
    new Map(Object.entries(choices).map(([cli, change]) => [cli, prefs(change)])),
    current,
  ).map((row) => row.value);

void test("favorites show first, then the saved order, then the models that the order does not name", () => {
  assert.deepEqual(
    arrange(["codex/a", "codex/b", "codex/c", "codex/d"], {
      codex: { favoriteModels: ["d"], modelOrder: ["c", "a"] },
    }),
    ["codex/d", "codex/c", "codex/a", "codex/b"],
  );
});

void test("each CLI has its own choices, and other rows keep their places", () => {
  assert.deepEqual(
    arrange(["openrouter/x/b", "openrouter/x/a", "codex/a", "codex/b", "acp:kimi/a", "acp:kimi/b"], {
      "acp:kimi": { favoriteModels: ["b"] },
    }),
    ["openrouter/x/b", "openrouter/x/a", "codex/a", "codex/b", "acp:kimi/b", "acp:kimi/a"],
  );
});

void test("a hidden model shows only for the chat that uses it, and a typed model always shows", () => {
  const choices = { codex: { hiddenModels: ["a", "typed"], customModels: ["typed"] } };
  const values = ["codex/a", "codex/b", "codex/typed"];
  assert.deepEqual(arrange(values, choices), ["codex/b", "codex/typed"]);
  assert.deepEqual(arrange(values, choices, "codex/a"), values);
});

void test("the 1M context is a choice of its model, not a row", () => {
  const values = ["claude-code/opus", "claude-code/opus[1m]", "claude-code/only[1m]"];
  assert.deepEqual(arrange(values, {}), ["claude-code/opus", "claude-code/only[1m]"]);
  assert.deepEqual(
    arrange(values, { "claude-code": { hiddenModels: ["opus"] } }, "claude-code/opus[1m]"),
    ["claude-code/opus", "claude-code/only[1m]"],
  );
  assert.equal(menuRowValue("claude-code/opus[1m]", rows(...values)), "claude-code/opus");
  const both = { base: "claude-code/opus", long: "claude-code/opus[1m]" };
  assert.deepEqual(contextChoice("claude-code/opus", rows(...values)), both);
  assert.deepEqual(contextChoice("claude-code/opus[1m]", rows(...values)), both);
  assert.equal(contextChoice("claude-code/only[1m]", rows(...values)), null);
  assert.equal(contextChoice(null, rows(...values)), null);
});

void test("a model moves one place inside its group", () => {
  const list = rows("codex/fav", "codex/a", "codex/b");
  assert.deepEqual(moveCliModel(list, ["fav"], "b", -1), ["fav", "b", "a"]);
  assert.equal(moveCliModel(list, ["fav"], "a", -1), null);
  assert.equal(moveCliModel(list, ["fav"], "fav", 1), null);
  assert.equal(moveCliModel(list, ["fav"], "b", 1), null);
});

void test("a typed id must be new and safe to pass to a CLI", () => {
  const problem = (model: string) => typedModelProblem(model, ["listed"], ["saved"]);
  assert.equal(problem(""), "empty");
  assert.equal(problem("--flag"), "invalid");
  assert.equal(problem("two words"), "invalid");
  assert.equal(problem("x".repeat(257)), "invalid");
  assert.equal(problem("listed"), "listed");
  assert.equal(problem("saved"), "saved");
  assert.equal(problem("vendor/new-model[1m]"), null);
});
