/**
 * The setup wizard applies each agent patch to its setup.
 *
 * The wizard applies a patch in its pulse handler. This test runs the handler and the reducer
 * from the source file, because the file is .tsx and the handler lives in the provider.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

import ts from "typescript";

const srcUrl = new URL("../../../", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    if (specifier.startsWith(".") && !specifier.endsWith(".ts")) {
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, context.parentURL).href };
    }
    return nextResolve(specifier, context);
  },
});

const wizard = await import("../lib/wizard-v2.ts");

const text = readFileSync(new URL("./use-unified-wizard.tsx", import.meta.url), "utf8");
const tree = ts.createSourceFile("wizard.tsx", text, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TSX);

/** Compile one part of the wizard's source with the names that it uses. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function compile(node: ts.Node | undefined, names: Record<string, unknown>): any {
  assert.ok(node, "the wizard's source has the part");
  const code = ts.transpileModule(`(${node.getText(tree)})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return new Function(...Object.keys(names), `return ${code}`)(...Object.values(names));
}

/** Find the first node of the wizard's source that passes a check. */
function find(check: (node: ts.Node) => boolean, from: ts.Node = tree): ts.Node | undefined {
  return check(from) ? from : ts.forEachChild(from, (child) => find(check, child));
}

const pulse = find(
  (node) => ts.isCallExpression(node) && node.expression.getText(tree) === "useAgentPulse",
) as ts.CallExpression | undefined;
const reducer = compile(
  find((node) => ts.isFunctionDeclaration(node) && node.name?.text === "reducer"),
  wizard as unknown as Record<string, unknown>,
);

type Fields = Record<string, unknown>;
type Setup = Record<string, Fields>;

/** Apply one agent patch as the open page does. */
function applied(state: Setup, patch: Fields): Setup {
  let next = state;
  const dispatch = (action: object) => {
    next = reducer(next, action);
  };
  const slice = (name: string) => (value: object) =>
    dispatch({ type: "patch", slice: name, patch: value });
  const patchOptimizer = slice("optimizer");
  compile(pulse?.arguments[1], {
    ...wizard,
    state,
    wizardCtx: { state: patch, agentPulseLog: [] },
    pulseKeysAfter: () => Object.keys(patch),
    agentPulseTick: 1,
    appliedPulseRef: { current: 0 },
    editedRef: { current: false },
    setAppliedPulse: () => {},
    noteAgentWrite: () => {},
    ASCENT_TOML: "ascent.toml",
    emptyModelConfig: () => ({ name: "", token_source: "managed" }),
    patchMeta: slice("meta"),
    patchTask: slice("task"),
    patchInputs: slice("inputs"),
    patchOptimizer,
    patchWorkspace: slice("workspace"),
    setWorkspaceFile: (path: string, value: string | null) =>
      dispatch({ type: "file", path, text: value }),
    // A run on Skynet's server; only a This Mac run also moves the "No limit" choice.
    writeAgentLimit: (cents: number | null) => patchOptimizer({ maxCostCents: cents }),
  })();
  return next;
}

const COMMIT = "b".repeat(40);
const repo = {
  repository: "example/site",
  branch: "",
  commit: "",
  editablePaths: ["."],
  setupCommand: "",
};
const files = { "notes.md": "n", "src/a.py": "A = 1" };
const base = {
  ...wizard.initialWizardV2State("expert"),
  task: { objective: "Make the build faster.", background: "", repo },
} as unknown as Setup;

/** `state` and `result` name only the fields that differ from the base and from the start. */
const cases: Array<{ name: string; state?: Setup; patch: Fields; result: Setup }> = [
  {
    name: "the text fields, the choices and the limit",
    patch: {
      job_name: "Run",
      job_description: "About",
      is_private: false,
      task_objective: "Goal",
      task_background: "Why",
      data_mode: "pairs",
      split_fractions: { train: 1, val: 0, test: 0 },
      shuffle: false,
      optimizer_choice: "gepa",
      max_cost_cents: 700,
      run_code: "R = 1",
      metric_code: "M = 2",
    },
    result: {
      meta: { name: "Run", description: "About", isPrivate: false },
      task: { objective: "Goal", background: "Why" },
      inputs: { mode: "pairs", split: { train: 1, val: 0, test: 0 }, shuffle: false },
      optimizer: { choice: "gepa", maxCostCents: 700 },
      workspace: { runCode: "R = 1", metricCode: "M = 2" },
    },
  },
  {
    name: "new models stop following the defaults",
    state: { optimizer: { followsDefaults: { taskModel: true, reflectionModel: true } } },
    patch: {
      model_config: { name: "a/task" },
      reflection_model_config: { name: "a/reflect", token_source: "byok", byok_provider: "openai" },
    },
    result: {
      optimizer: {
        taskModel: { name: "a/task", token_source: "managed" },
        reflectionModel: { name: "a/reflect", token_source: "byok", byok_provider: "openai" },
        followsDefaults: { taskModel: false, reflectionModel: false },
      },
    },
  },
  {
    name: "a new repository and branch drop the old files",
    state: {
      task: { repo: { ...repo, branch: "old", commit: COMMIT, createdBySkynet: true } },
      workspace: { files, filesBase: COMMIT, deleted: ["old.py"] },
    },
    patch: { repo_branch: "dev", repository: "example/other" },
    result: {
      task: {
        repo: { ...repo, repository: "example/other", branch: "dev", createdBySkynet: false },
      },
      workspace: { files: {}, filesBase: undefined, deleted: undefined },
    },
  },
  {
    name: "the same repository and branch change nothing",
    state: { workspace: { files, filesBase: COMMIT } },
    patch: { repository: "example/site", repo_branch: "" },
    result: {},
  },
  {
    name: "a new branch drops the pinned commit",
    state: {
      task: { repo: { ...repo, commit: COMMIT } },
      workspace: { files, filesBase: COMMIT },
    },
    patch: { repo_branch: "" },
    result: { task: { repo }, workspace: { files: {}, filesBase: undefined } },
  },
  {
    name: "written files leave the deleted list",
    state: {
      workspace: { files, filesBase: COMMIT, deleted: ["b.py", "ascent.toml", "c.py"] },
    },
    patch: {
      workspace_base: COMMIT,
      workspace_files: { "b.py": "B = 1", "metric.py": "M = 3" },
      ascent_toml: "version = 1\n",
    },
    result: {
      workspace: {
        metricCode: "M = 3",
        files: { ...files, "b.py": "B = 1", "ascent.toml": "version = 1\n" },
        deleted: ["c.py"],
      },
    },
  },
  {
    name: "a deleted draft file leaves the files",
    state: { workspace: { files, filesBase: COMMIT } },
    patch: { workspace_deleted: ["notes.md", "old.py"], workspace_base: "c".repeat(40) },
    result: {
      workspace: {
        files: { "src/a.py": "A = 1" },
        filesBase: "c".repeat(40),
        deleted: ["notes.md", "old.py"],
      },
    },
  },
  {
    name: "a write and a delete in one patch",
    state: { workspace: { files, filesBase: COMMIT } },
    patch: {
      workspace_files: { "new.py": "N = 1" },
      workspace_deleted: ["notes.md", "src/a.py"],
      workspace_base: COMMIT,
    },
    result: { workspace: { files: { "new.py": "N = 1" }, deleted: ["notes.md", "src/a.py"] } },
  },
  {
    name: "the last deleted file comes back",
    state: { workspace: { files, filesBase: COMMIT, deleted: ["old.py"] } },
    patch: { workspace_deleted: [], workspace_base: COMMIT },
    result: { workspace: { deleted: [] } },
  },
];

const merged = (setup: Setup, change: Setup = {}): Setup => ({
  ...setup,
  ...Object.fromEntries(
    Object.entries(change).map(([part, fields]) => [part, { ...setup[part], ...fields }]),
  ),
});
const plain = (setup: Setup): unknown => JSON.parse(JSON.stringify(setup));

test("each agent patch gives its setup in the open page", async (t) => {
  for (const { name, state, patch, result } of cases) {
    await t.test(name, () => {
      const start = merged(base, state);
      assert.deepEqual(plain(applied(start, patch)), plain(merged(start, result)));
    });
  }
});
