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
  const text = "> Which? No";
  assert.deepEqual(parseStoredModelParts(text, [[2, 8], [1], ["a", 2], [-1, 4], null]), [[2, 8]]);
  for (const raw of [null, undefined, {}, [], [[1]]]) assert.equal(parseStoredModelParts(text, raw), undefined);
  // The server counts characters, and the app counts UTF-16 units.
  assert.deepEqual(parseStoredModelParts("🙂 $a b", [[2, 4]]), [[3, 5]]);
});

test("parseStoredModelTags keeps the effort of a tag, and an old tag stays without one", () => {
  assert.deepEqual(
    parseStoredModelTags([
      { value: "a", label: "A", effort: "high" },
      { value: "b", label: "B" },
      { value: "c", label: "C", effort: 3 },
    ]),
    [
      { value: "a", label: "A", effort: "high" },
      { value: "b", label: "B" },
      { value: "c", label: "C" },
    ],
  );
});

test("parseStoredModelTags keeps the places of a tag and drops places that are not valid", () => {
  const tag = { value: "a", label: "A" };
  assert.deepEqual(parseStoredModelTags([{ ...tag, at: [[4, 6], [9, 11]] }]), [
    { ...tag, at: [[4, 6], [9, 11]] },
  ]);
  for (const at of ["4", [[4]], [[4, "6"]], [[-1, 2]], [[1.5, 2]]])
    assert.deepEqual(parseStoredModelTags([{ ...tag, at }])?.[0]?.at ?? [], [], JSON.stringify(at));
});
