import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const inputsModeUrl = new URL("./inputs-mode.ts", import.meta.url).href;
const splitCountsUrl = new URL("./split-example-counts.ts", import.meta.url).href;
const unifiedRunUrl = new URL("../../../shared/types/unified-run.ts", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL === inputsModeUrl) {
      if (specifier === "./split-example-counts") {
        return { shortCircuit: true, url: splitCountsUrl };
      }
      if (specifier === "@/shared/types/unified-run") {
        return { shortCircuit: true, url: unifiedRunUrl };
      }
    }
    return nextResolve(specifier, context);
  },
});

const {
  casesToRows,
  columnRoles,
  heldOutCounts,
  tooFewToHoldOut,
  inputsFromRoles,
  inputsIssue,
  inputsWithRoles,
  normalizedSplit,
  rolesFromFields,
  rowsToCases,
  singleInputCase,
  stagedDatasetRoles,
  withColumnRole,
} = await import(inputsModeUrl);

const split = { train: 0.7, val: 0.15, test: 0.15 };

test("rows become pairs keyed by the expected column, dropping unpicked columns", () => {
  const rows = [
    { q: "2+2", ctx: "math", note: "x", a: "4" },
    { q: "3+3", ctx: "math", note: "y", a: "6" },
  ];
  assert.deepEqual(rowsToCases(rows, ["q", "ctx"], "a"), [
    { input: { q: "2+2", ctx: "math" }, expected: { a: "4" } },
    { input: { q: "3+3", ctx: "math" }, expected: { a: "6" } },
  ]);
});

test("the expected column never leaks into the input, and no expected field means no expected", () => {
  const rows = [{ q: "hi", a: "hello" }];
  assert.deepEqual(rowsToCases(rows, ["q", "a"], "a"), [
    { input: { q: "hi" }, expected: { a: "hello" } },
  ]);
  assert.deepEqual(rowsToCases(rows, ["q"], null), [{ input: { q: "hi" } }]);
});

test("cases round-trip back to the rows they carry", () => {
  const cases = rowsToCases([{ q: "a", a: "b" }], ["q"], "a");
  assert.deepEqual(casesToRows(cases), [{ q: "a", a: "b" }]);
  assert.deepEqual(casesToRows([{ input: { q: "a" }, expected: "plain" }]), [{ q: "a" }]);
});

test("a single input becomes one case with a copied input", () => {
  const input = { input: "hi" };
  const c = singleInputCase(input);
  assert.deepEqual(c, { input: { input: "hi" } });
  assert.notEqual(c.input, input);
});

test("pairs hold out a test portion once there are enough of them", () => {
  assert.deepEqual(heldOutCounts(20, split, "pairs"), { train: 14, val: 3, test: 3, heldOut: true });
  assert.deepEqual(heldOutCounts(10, split, "pairs"), { train: 7, val: 2, test: 1, heldOut: true });
});

test("below the held-out minimum no case is held out", () => {
  const counts = heldOutCounts(4, split, "pairs");
  assert.equal(counts.test, 0);
  assert.equal(counts.heldOut, false);
  assert.equal(counts.train + counts.val, 4);
});

test("setup warns only for pairs below the held-out minimum", () => {
  assert.equal(tooFewToHoldOut(4, "pairs"), true);
  assert.equal(tooFewToHoldOut(5, "pairs"), false);
  assert.equal(tooFewToHoldOut(0, "pairs"), false);
  assert.equal(tooFewToHoldOut(1, "single"), false);
  assert.equal(tooFewToHoldOut(3, null), false);
});

test("single mode and empty data hold nothing out", () => {
  assert.deepEqual(heldOutCounts(1, split, "single"), { train: 1, val: 0, test: 0, heldOut: false });
  assert.deepEqual(heldOutCounts(0, split, "pairs"), { train: 0, val: 0, test: 0, heldOut: false });
  assert.deepEqual(heldOutCounts(12, split, null).heldOut, false);
});

test("a zero test fraction holds nothing out", () => {
  const counts = heldOutCounts(20, { train: 0.8, val: 0.2, test: 0 }, "pairs");
  assert.equal(counts.test, 0);
  assert.equal(counts.heldOut, false);
});

test("a split that sums to one never leaves train empty (SKY-1196)", () => {
  for (const total of [3, 20]) {
    const all = { train: total, val: 0, test: 0, heldOut: false };
    assert.deepEqual(heldOutCounts(total, { train: 1, val: 0, test: 0 }, "pairs"), all);
    assert.deepEqual(heldOutCounts(total, { train: 0, val: 1, test: 0 }, "pairs"), all);
    assert.deepEqual(heldOutCounts(total, { train: 0, val: 0, test: 1 }, "pairs"), all);
  }
  assert.deepEqual(heldOutCounts(20, { train: 0, val: 0.5, test: 0.5 }, "pairs"), {
    train: 10,
    val: 0,
    test: 10,
    heldOut: true,
  });
  assert.deepEqual(heldOutCounts(20, { train: 0.5, val: 0.3, test: 0.2 }, "pairs"), {
    train: 10,
    val: 6,
    test: 4,
    heldOut: true,
  });
});

test("the inputs gate names what is missing", () => {
  const base = { mode: "pairs", caseCount: 10, inputFields: ["q"], expectedField: "a", split };
  assert.equal(inputsIssue(base), null);
  assert.equal(inputsIssue({ ...base, caseCount: 0 }), "submit.v2.inputs.issue.no_data");
  assert.equal(inputsIssue({ ...base, mode: null }), "submit.v2.inputs.issue.no_mode");
  assert.equal(inputsIssue({ ...base, caseCount: 1 }), "submit.v2.inputs.issue.pairs_need_two");
  assert.equal(
    inputsIssue({ ...base, inputFields: ["a"] }),
    "submit.v2.inputs.issue.no_input_fields",
  );
  assert.equal(
    inputsIssue({ ...base, split: { train: 0.5, val: 0.1, test: 0.1 } }),
    "submit.v2.inputs.issue.split_sum",
  );
  assert.equal(inputsIssue({ ...base, mode: "single", caseCount: 1 }), null);
  assert.equal(
    inputsIssue({ ...base, mode: "single", caseCount: 3 }),
    "submit.v2.inputs.issue.single_needs_one",
  );
});

test("the inferred fields preselect the column roles: inputs, the output, the rest ignored", () => {
  assert.deepEqual(columnRoles(["q", "ctx", "note", "a"], ["q", "ctx"], "a"), {
    q: "input",
    ctx: "input",
    note: "ignore",
    a: "output",
  });
});

test("shared fields keep the Output on a staged sample", () => {
  assert.deepEqual(rolesFromFields(["q", "note", "a"], ["q"], "a"), {
    q: "input",
    note: "ignore",
    a: "output",
  });
  assert.deepEqual(rolesFromFields(["q", "note", "a"], [], "a"), {
    q: "input",
    note: "input",
    a: "output",
  });
  assert.equal(rolesFromFields(["q", "a"], ["q"], null), null);
  assert.equal(rolesFromFields(["q", "a"], ["q"], "missing"), null);
});

test("an Output column reads the table as input/output pairs over every row", () => {
  const rows = [
    { q: "2+2", note: "x", a: "4" },
    { q: "3+3", note: "y", a: "6" },
  ];
  const read = inputsFromRoles(["q", "note", "a"], { q: "input", note: "ignore", a: "output" }, rows);
  assert.equal(read.mode, "pairs");
  assert.deepEqual(read.inputFields, ["q"]);
  assert.equal(read.expectedField, "a");
  assert.deepEqual(read.cases, rowsToCases(rows, ["q"], "a"));
});

test("no Output column reads the table as one input from the first row", () => {
  const rows = [
    { q: "2+2", a: "4" },
    { q: "3+3", a: "6" },
  ];
  const read = inputsFromRoles(["q", "a"], { q: "input", a: "ignore" }, rows);
  assert.equal(read.mode, "single");
  assert.deepEqual(read.inputFields, ["q"]);
  assert.equal(read.expectedField, null);
  assert.deepEqual(read.cases, rowsToCases([rows[0]], ["q"], null));
});

test("the roles round-trip through the inputs slice", () => {
  const roles = { q: "input", note: "ignore", a: "output" };
  const read = inputsFromRoles(["q", "note", "a"], roles, [{ q: "1", note: "n", a: "2" }]);
  assert.deepEqual(columnRoles(["q", "note", "a"], read.inputFields, read.expectedField), roles);
});

test("choosing a new Output turns the previous one to Ignore", () => {
  const roles = { q: "input", note: "ignore", a: "output" };
  assert.deepEqual(withColumnRole(roles, "note", "output"), {
    q: "input",
    note: "output",
    a: "ignore",
  });
  assert.deepEqual(withColumnRole(roles, "q", "ignore"), { q: "ignore", note: "ignore", a: "output" });
});

test("one input with no input columns is not done", () => {
  assert.equal(
    inputsIssue({ mode: "single", caseCount: 1, inputFields: [], expectedField: null, split }),
    "submit.v2.inputs.issue.no_input_fields",
  );
});

test("the user setting every column to Input or Ignore still means one input", () => {
  const columns = ["q", "a"];
  const roles = withColumnRole({ q: "input", a: "output" }, "a", "ignore");
  assert.equal(inputsFromRoles(columns, roles, [{ q: "1", a: "2" }, { q: "3", a: "4" }]).mode, "single");
});

test("an agent roles write rebuilds the cases, so the gold answer leaves the input", () => {
  const columns = ["q", "a", "note"];
  const rows = [
    { q: "2+2", a: "4", note: "easy" },
    { q: "3+3", a: "6", note: "easy" },
  ];
  const before = inputsFromRoles(columns, { q: "input", a: "input", note: "output" }, rows);
  assert.deepEqual(before.cases[0], { input: { q: "2+2", a: "4" }, expected: { note: "easy" } });
  const after = inputsWithRoles(columns, ["q", "missing"], "a", casesToRows(before.cases));
  assert.equal(after.mode, "pairs");
  assert.deepEqual(after.inputFields, ["q"]);
  assert.equal(after.expectedField, "a");
  assert.deepEqual(after.cases, [
    { input: { q: "2+2" }, expected: { a: "4" } },
    { input: { q: "3+3" }, expected: { a: "6" } },
  ]);
});

test("an agent roles write that adds an Output turns one input into pairs over every row", () => {
  const columns = ["q", "a"];
  const rows = [
    { q: "2+2", a: "4" },
    { q: "3+3", a: "6" },
  ];
  const single = inputsFromRoles(columns, { q: "input", a: "input" }, rows);
  assert.equal(single.mode, "single");
  assert.equal(single.cases.length, 1);
  const after = inputsWithRoles(columns, ["q"], "a", rows);
  assert.equal(after.mode, "pairs");
  assert.equal(after.cases?.length, 2);
});

test("with no table loaded, an agent roles write changes only the names", () => {
  assert.deepEqual(inputsWithRoles([], ["q"], "a", []), { inputFields: ["q"], expectedField: "a" });
});

test("a wizard that mounts later keeps the agent's roles; the live event gets none", () => {
  const columns = ["address", "lat"];
  const shared = { input_fields: ["address"], expected_field: "lat" };
  assert.deepEqual(stagedDatasetRoles({}, columns, shared), { address: "input", lat: "output" });
  assert.equal(stagedDatasetRoles({}, columns, undefined), null, "the live event sets no roles");
  assert.equal(
    stagedDatasetRoles({}, columns, { input_fields: ["old"], expected_field: "answer" }),
    null,
    "roles of another file do not fit",
  );
  const handoff = { address: "input", lat: "ignore" } as const;
  assert.deepEqual(stagedDatasetRoles({ column_roles: handoff }, columns, shared), handoff);
});

test("a split that only rounds to 1.00 is scaled to sum to exactly 1 (SKY-1196)", () => {
  const split = normalizedSplit({ train: 0.7, val: 0.15, test: 0.149 });
  assert.ok(Math.abs(split.train + split.val + split.test - 1) < 1e-12);
  assert.ok(Math.abs(split.train - 0.7 / 0.999) < 1e-12);
  assert.ok(split.test > 0.149);
  const exact = { train: 0.7, val: 0.15, test: 0.15 };
  assert.equal(normalizedSplit(exact), exact);
  const empty = { train: 0, val: 0, test: 0 };
  assert.equal(normalizedSplit(empty), empty);
});

test("the field counts follow the run: train never empty and the split scaled to 1 (SKY-1196)", () => {
  assert.deepEqual(heldOutCounts(20, { train: 0, val: 0.5, test: 0.5 }, "pairs"), {
    train: 10,
    val: 0,
    test: 10,
    heldOut: true,
  });
  assert.equal(heldOutCounts(1000, { train: 0.7, val: 0.15, test: 0.149 }, "pairs").train, 701);
});

test("a zero part stays zero when the split is scaled (SKY-1196)", () => {
  const split = { train: 0.795, val: 0.2, test: 0 };
  assert.equal(normalizedSplit(split).test, 0);
  assert.equal(heldOutCounts(100, split, "pairs").test, 0);
});
