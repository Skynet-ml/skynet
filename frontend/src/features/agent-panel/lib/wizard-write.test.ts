import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const wizardWriteUrl = new URL("./wizard-write.ts", import.meta.url).href;
const lineDiffUrl = new URL("../../../shared/lib/line-diff.ts", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL === wizardWriteUrl && specifier === "@/shared/lib/line-diff") {
      return { shortCircuit: true, url: lineDiffUrl };
    }
    return nextResolve(specifier, context);
  },
});

const {
  ROLES_WRITE_TOOL,
  fieldValueText,
  isLongText,
  isWizardWrite,
  isWizardWriteStep,
  listChange,
  liveValues,
  lockedCodeFiles,
  mergedPatch,
  parsePlanShares,
  rolesFields,
  wizardWriteChanges,
  writeSummary,
  writingFields,
} = await import(wizardWriteUrl);

const call = (status: "running" | "done" | "error", result?: unknown) => ({
  id: "1",
  tool: "update_wizard_state",
  reason: "",
  status,
  startedAt: 0,
  endedAt: null,
  payload: {
    arguments: { task_objective: "Sort tickets", screen_notes: [], metric_code: "def m(): ..." },
    ...(result ? { result } : {}),
  },
});

test("a write lists each field with what it held before", () => {
  const done = call("done", { previous: { task_objective: "Old goal", metric_code: null } });
  assert.deepEqual(wizardWriteChanges(done), [
    { field: "task_objective", before: "Old goal", after: "Sort tickets" },
    { field: "metric_code", before: null, after: "def m(): ..." },
  ]);
});

test("a field written with the value it already held is left out", () => {
  const done = call("done", {
    previous: { task_objective: "Sort tickets", screen_notes: null, metric_code: "def m(): ..." },
  });
  assert.deepEqual(wizardWriteChanges(done), []);
  const blank = call("done", { previous: { task_objective: "", metric_code: null } });
  assert.deepEqual(
    wizardWriteChanges({ ...blank, payload: { ...blank.payload, arguments: { task_objective: null } } }),
    [],
  );
});

test("the collapsed line names the fields and each code file's line counts", () => {
  assert.equal(
    writeSummary([
      { field: "task_objective", before: null, after: "Sort tickets" },
      { field: "metric_code", before: "a = 1\nb = 2\n", after: "a = 1\nb = 3\nc = 4\n" },
    ]),
    "task_objective, metric.py +2 −1",
  );
  assert.equal(writeSummary([]), "");
});

test("the collapsed line names each field in the given words", () => {
  const label = (field: string) => (field === "task_objective" ? "Objective" : field);
  assert.equal(
    writeSummary([{ field: "task_objective", before: null, after: "Sort tickets" }], label),
    "Objective",
  );
});

test("a list change keeps the new order and puts dropped items last", () => {
  assert.deepEqual(listChange(["a", "b"], ["c", "a"]), [
    { item: "c", state: "add" },
    { item: "a", state: "same" },
    { item: "b", state: "del" },
  ]);
});

test("a line break or a long value reads as a passage", () => {
  assert.equal(isLongText("short"), false);
  assert.equal(isLongText("one\ntwo"), true);
  assert.equal(isLongText("x".repeat(61)), true);
});

test("only a running write in the newest turn holds its fields", () => {
  const user = { role: "user" as const, content: "go" };
  const assistant = (status: "running" | "done") => ({
    role: "assistant" as const,
    content: "",
    toolCalls: [call(status)],
  });
  assert.deepEqual(writingFields([user, assistant("running")]), [
    "task_objective",
    "screen_notes",
    "metric_code",
  ]);
  assert.deepEqual(writingFields([user, assistant("done")]), []);
  assert.deepEqual(writingFields([assistant("running"), user]), []);
});

test("empty values read as empty and objects as JSON", () => {
  assert.equal(fieldValueText(null), null);
  assert.equal(fieldValueText(""), null);
  assert.equal(fieldValueText("x"), "x");
  assert.equal(fieldValueText({ a: 1 }), '{\n  "a": 1\n}');
  assert.equal(fieldValueText(false), "false");
});

test("the form's value when the write landed wins over the turn-start one", () => {
  const done = call("done", { previous: { task_objective: "Old goal", metric_code: "x = 1" } });
  const live = liveValues({ metric_code: "x = 2", other: 1 }, ["metric_code", "task_objective"]);
  assert.deepEqual(live, { metric_code: "x = 2", task_objective: null });
  assert.deepEqual(wizardWriteChanges(done, live), [
    { field: "task_objective", before: null, after: "Sort tickets" },
    { field: "metric_code", before: "x = 2", after: "def m(): ..." },
  ]);
});

test("a running turn on the code screens locks every code file; otherwise only the ones being written", () => {
  assert.deepEqual(lockedCodeFiles(true, []), ["run.py", "metric.py", "ascent.toml"]);
  assert.deepEqual(lockedCodeFiles(false, ["ascent_toml"]), ["ascent.toml"]);
  assert.deepEqual(lockedCodeFiles(false, ["metric_code"]), ["metric.py"]);
  assert.deepEqual(lockedCodeFiles(false, ["task_objective"]), []);
});

const running = (tool: string, args: Record<string, unknown>) => ({
  role: "assistant" as const,
  content: "",
  toolCalls: [{ ...call("running"), tool, payload: { arguments: args } }],
});

test("a running budget write holds the form's budget field", () => {
  assert.deepEqual(writingFields([running("update_wizard_state", { spending_limit_usd: 5 })]), [
    "max_cost_cents",
  ]);
});

test("a running plan-share write holds the form's plan shares", () => {
  const shares = [{ cli: "codex", limit: "weekly", percent: 5 }];
  assert.deepEqual(writingFields([running("update_wizard_state", { plan_shares: shares })]), ["plan_shares"]);
});

// The same cases as the submit feature's normalizePlanShares test, so both parsers keep one rule.
const GOOD_SHARES = [
  { cli: "codex", limit: "weekly", percent: 5 },
  { cli: "claude", limit: "model:Opus 4.1", percent: 2.5 },
  { cli: "codex", limit: "model:gpt", percent: 100 },
];
const BAD_SHARES = [
  { cli: "gemini", limit: "weekly", percent: 5 },
  { cli: "codex", limit: "daily", percent: 5 },
  { cli: "codex", limit: "model:", percent: 5 },
  { cli: "codex", limit: `model:${"x".repeat(200)}`, percent: 5 },
  { cli: "codex", limit: "weekly", percent: "5" },
  { cli: "codex", limit: "weekly", percent: Number.NaN },
  { cli: "codex", limit: "weekly", percent: Number.POSITIVE_INFINITY },
  { cli: "codex", limit: "weekly", percent: 0 },
  { cli: "codex", limit: "weekly", percent: -1 },
  { cli: "codex", limit: "weekly", percent: 100.5 },
  null,
];

test("plan shares parse whole, and an empty list means no limit", () => {
  assert.deepEqual(
    parsePlanShares(GOOD_SHARES.map((share) => ({ ...share, extra: 1 }))),
    GOOD_SHARES,
  );
  assert.deepEqual(parsePlanShares([]), []);
});

test("one malformed plan share drops the whole list", () => {
  for (const bad of BAD_SHARES) {
    assert.equal(parsePlanShares([GOOD_SHARES[0], bad]), null);
  }
  assert.equal(parsePlanShares({ cli: "codex" }), null);
  assert.equal(parsePlanShares(undefined), null);
});

test("a running column-role write holds the roles card's fields", () => {
  const roles = { column_roles: { q: "input", a: "output" }, dataset_columns: ["q", "a"] };
  assert.deepEqual(writingFields([running(ROLES_WRITE_TOOL, roles)]), [
    "input_fields",
    "expected_field",
  ]);
  assert.equal(isWizardWrite(ROLES_WRITE_TOOL), true);
  assert.equal(isWizardWrite("list_models_for_agent"), false);
});

test("a column-role map reads as the inputs and the expected field", () => {
  assert.deepEqual(rolesFields({ ctx: "input", junk: "ignore", q: "input", a: "output", b: "output" }), {
    input_fields: ["ctx", "q"],
    expected_field: "a",
  });
  assert.equal(rolesFields({ q: "input" }), null);
  assert.equal(rolesFields({ a: "output" }), null);
  assert.equal(rolesFields(null), null);
});

test("a column-role write shows the roles card's old and new values", () => {
  const done = {
    ...call("done"),
    tool: ROLES_WRITE_TOOL,
    payload: { arguments: { column_roles: { q: "input", a: "output" }, dataset_columns: ["q", "a"] } },
  };
  assert.deepEqual(wizardWriteChanges(done, { input_fields: ["a"], expected_field: "q" }), [
    { field: "input_fields", before: ["a"], after: ["q"] },
    { field: "expected_field", before: "q", after: "a" },
  ]);
});

test("a file tool's patch merges its file over the files the state holds", () => {
  const state = { workspace_files: { "src/a.py": "a = 1\n", "src/b.py": "b = 1\n" } };
  assert.deepEqual(mergedPatch(state, { workspace_files: { "src/b.py": "b = 2\n" } }), {
    workspace_files: { "src/a.py": "a = 1\n", "src/b.py": "b = 2\n" },
  });
  const plain = { metric_code: "x = 1\n" };
  assert.equal(mergedPatch(state, plain), plain);
});

test("a shell delete takes its file out of the merged files (SKY-997)", () => {
  const state = { workspace_files: { "src/a.py": "a = 1\n", "src/b.py": "b = 1\n" } };
  assert.deepEqual(mergedPatch(state, { workspace_deleted: ["src/a.py"] }), {
    workspace_deleted: ["src/a.py"],
    workspace_files: { "src/b.py": "b = 1\n" },
  });
});

// SKY-743: a finished write keeps its place in its group as a step row; only
// one with nothing to show turns into an (empty) card.
test("a wizard write stays a step unless it finished with no change", () => {
  const changed = call("done", { previous: { task_objective: "Old goal" } });
  assert.equal(isWizardWriteStep(changed), true, "a finished write with changes stays a step");
  assert.equal(isWizardWriteStep(call("running")), true, "a running write is a step");
  assert.equal(isWizardWriteStep(call("error", "boom")), true, "a failed write is a step");
  const same = call("done", {
    previous: { task_objective: "Sort tickets", screen_notes: null, metric_code: "def m(): ..." },
  });
  assert.equal(isWizardWriteStep(same), false, "a finished write with no change is no step");
  // The form's live values win, as on the card itself.
  assert.equal(
    isWizardWriteStep(changed, { task_objective: "Sort tickets", metric_code: "def m(): ..." }),
    false,
  );
});
