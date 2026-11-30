import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import test from "node:test";
import ts from "typescript";

import { storedOptimizerChoice } from "../../../shared/types/unified-run.ts";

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
const { parsePlanShares } = await import(wizardWriteUrl);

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
  parsePlanShares,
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

test("a plan-share write lands whole; an empty list sets no limit, a bad one changes nothing", () => {
  const shares = [{ cli: "codex", limit: "weekly", percent: 5 }];
  assert.deepEqual(extractWizardPatch({ wizard_state: { plan_shares: shares } }).plan_shares, shares);
  assert.deepEqual(extractWizardPatch({ wizard_state: { plan_shares: [] } }).plan_shares, []);
  const bad = [{ cli: "codex", limit: "weekly", percent: "5" }];
  assert.equal("plan_shares" in extractWizardPatch({ wizard_state: { plan_shares: bad } }), false);
});
