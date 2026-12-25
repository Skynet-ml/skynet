import assert from "node:assert/strict";
import { test } from "node:test";

import { sameData } from "./same-data.ts";

const call = { id: "c1", payload: { arguments: { q: [1, 2] } } };

test("data with equal members is the same", () => {
  for (const make of [
    () => [1, "a", null, undefined, Number.NaN],
    () => new Set(["a", "b"]),
    () => new Map([["a", [call]]]),
    () => ({ id: "c1", payload: { arguments: { q: [1, 2] } } }),
  ])
    assert.equal(sameData(make(), make()), true);
});

test("any changed, added or missing member makes a difference", () => {
  const pairs: Array<[unknown, unknown]> = [
    [[1], [1, 2]],
    [[1], { 0: 1 }],
    [new Set(["a"]), new Set(["b"])],
    [new Map([["a", 1]]), new Map([["a", 2]])],
    [new Map([["a", [call]]]), new Map([["a", [{ ...call, status: "done" }]]])],
    [{ a: undefined }, { b: undefined }],
    [{ a: 1 }, null],
    [null, undefined],
    [0, "0"],
    [new Date(1), new Date(2)],
  ];
  for (const [a, b] of pairs) {
    assert.equal(sameData(a, b), false);
    assert.equal(sameData(b, a), false);
  }
});
