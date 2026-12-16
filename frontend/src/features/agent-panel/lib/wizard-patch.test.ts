import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

import { storedOptimizerChoice } from "../../../shared/types/unified-run.ts";

const file = "src/features/agent-panel/hooks/use-wizard-state.tsx";
const text = readFileSync(new URL(`../../../../${file}`, import.meta.url), "utf8");
const tree = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

// Run one of the hook file's top-level declarations without mounting React.
function declaration(name: string, context: Record<string, unknown>): any {
  let found: ts.Node | undefined;
  const visit = (node: ts.Node) => {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === name && node.initializer) found = node.initializer;
    if (ts.isFunctionDeclaration(node) && node.name?.text === name) found = node;
    ts.forEachChild(node, visit);
  };
  visit(tree);
  assert.ok(found, name);
  const code = ts.transpileModule(`(${found.getText(tree).replace(/^export /, "")})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  return new Function(...Object.keys(context), `return ${code}`)(...Object.values(context));
}

const isRecord = declaration("isRecord", {});
const extractWizardPatch = declaration("extractWizardPatch", {
  isRecord,
  isStringList: declaration("isStringList", {}),
  parseScreenNotes: declaration("parseScreenNotes", { isRecord }),
  rolesFields: () => null,
  DATA_MODES: declaration("DATA_MODES", {}),
  storedOptimizerChoice,
});

test("repository engines pass through and unknown ids are dropped", () => {
  assert.equal(extractWizardPatch({ optimizer_choice: "shinka_evolve" }).optimizer_choice, "shinka_evolve");
  assert.equal(extractWizardPatch({ optimizer_choice: "grid_search" }).optimizer_choice, undefined);
});

test("a stale artifact kind from an old agent reply is dropped", () => {
  for (const kind of ["repo", "dspy_program"]) {
    assert.deepEqual(extractWizardPatch({ artifact_kind: kind, repository: "acme/bot" }), { repository: "acme/bot" });
  }
});

test("a created repository keeps its created-by-Skynet mark", () => {
  const patch = extractWizardPatch({
    wizard_state: { repository: "acme/new-bot", repo_created_by_skynet: true },
  });
  assert.deepEqual(patch, { repository: "acme/new-bot", repo_created_by_skynet: true });
});

test("the agent's branch passes through, and an empty one picks the default branch", () => {
  assert.deepEqual(extractWizardPatch({ wizard_state: { repository: "acme/bot", repo_branch: "feat/x" } }), {
    repository: "acme/bot",
    repo_branch: "feat/x",
  });
  assert.deepEqual(extractWizardPatch({ wizard_state: { repo_branch: "" } }), { repo_branch: "" });
});

test("another repository with no branch drops the old repository's branch", () => {
  const withoutStaleBranch = declaration("withoutStaleBranch", {});
  const prev = { repository: "me/x", repo_branch: "y" };
  const moved = { repository: "me/z", repo_branch: "y" };
  assert.deepEqual(withoutStaleBranch(prev, moved, { repository: "me/z" }), { repository: "me/z" });
  assert.equal(withoutStaleBranch(prev, moved, { repository: "me/z", repo_branch: "y" }), moved);
  assert.equal(withoutStaleBranch(prev, prev, { repository: "me/x" }), prev);
});

test("an agent's repository files pass through, and only their text values", () => {
  const patch = extractWizardPatch({
    wizard_state: { workspace_files: { "src/app.py": "x = 2\n", "bad.py": 3 } },
  });
  assert.deepEqual(patch, { workspace_files: { "src/app.py": "x = 2\n" } });
  assert.deepEqual(extractWizardPatch({ wizard_state: { workspace_files: { "bad.py": null } } }), {});
});

test("the commit the agent read its drafts at passes through, never an empty one", () => {
  const base = "c".repeat(40);
  const patch = extractWizardPatch({
    wizard_state: { workspace_base: base, workspace_files: { "src/app.py": "x = 2\n" } },
  });
  assert.deepEqual(patch, { workspace_base: base, workspace_files: { "src/app.py": "x = 2\n" } });
  assert.deepEqual(extractWizardPatch({ wizard_state: { workspace_base: "" } }), {});
});
