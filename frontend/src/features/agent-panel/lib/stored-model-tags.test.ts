import assert from "node:assert/strict";
import { test } from "node:test";

import { parseStoredModelParts, parseStoredModelTags } from "./stored-model-tags.ts";

test("parseStoredModelTags reads the models of a stored user turn", () => {
  assert.deepEqual(
    parseStoredModelTags([{ value: "codex-cli/gpt", label: "GPT-6 · Codex", extra: 1 }]),
    [{ value: "codex-cli/gpt", label: "GPT-6 · Codex" }],
  );
});

test("parseStoredModelTags drops bad entries and returns undefined when nothing is left", () => {
  assert.equal(parseStoredModelTags(null), undefined);
  assert.equal(parseStoredModelTags("x"), undefined);
  assert.equal(
    parseStoredModelTags([null, { value: "", label: "a" }, { value: "a" }, { value: 1, label: "a" }]),
    undefined,
  );
});

test("a stored turn keeps the places that the user did not write, and drops a broken one", () => {
  assert.deepEqual(parseStoredModelParts([[2, 8], [1], ["a", 2], [-1, 4], null]), [[2, 8]]);
  for (const raw of [null, undefined, {}, [], [[1]]]) assert.equal(parseStoredModelParts(raw), undefined);
});
