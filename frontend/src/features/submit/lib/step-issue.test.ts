import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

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

const { initialWizardV2State } = await import("./wizard-v2.ts");
const { stepPages } = await import("./wizard-pages.ts");
const { computeStepIssue, runBlockedReason } = await import("./step-issue.ts");

type Level = "guided" | "standard" | "expert";

const model = { name: "openai/gpt-default", token_source: "managed" as const };

function readyState(level: Level) {
  const state = initialWizardV2State(level);
  return {
    ...state,
    task: {
      ...state.task,
      objective: "Answer the question.",
      repo: { ...state.task.repo, repository: "acme/agent" },
    },
    inputs: {
      ...state.inputs,
      mode: "pairs" as const,
      cases: Array.from({ length: 12 }, (_, i) => ({
        input: { q: `q${i}` },
        expected: { answer: `a${i}` },
      })),
      inputFields: ["q"],
      expectedField: "answer",
    },
    optimizer: { ...state.optimizer, taskModel: model, reflectionModel: model },
    workspace: {
      ...state.workspace,
      metricCode: "def score(inputs, output, expected): ...",
    },
  };
}

test("the Metric step is the code screen, hardening, then the overview that holds Run", () => {
  for (const level of ["guided", "standard", "expert"] as const) {
    assert.deepEqual(stepPages("metric", readyState(level)), ["metric", "harden", "overview"]);
  }
});

for (const level of ["guided", "standard", "expert"] as const) {
  test(`at ${level} a repository run with a scorer may run`, () => {
    // The server checks the repository setup at submit, so no browser check gates Run.
    assert.equal(computeStepIssue(readyState(level), "metric", null), null);
    assert.equal(runBlockedReason(readyState(level), null), null);
  });
}

test("the task step and Run hold on an unverified repository only when a check is given", () => {
  const state = readyState("standard");
  assert.equal(computeStepIssue(state, "task", null), null);
  assert.equal(
    computeStepIssue(state, "task", null, { repoCheck: { target: "github:acme/agent", ok: false } }),
    "submit.v2.repo.issue.unverified",
  );
  assert.equal(computeStepIssue(state, "task", null, { repoCheck: null }), "submit.v2.repo.issue.checking");
  assert.equal(
    computeStepIssue(state, "task", null, { repoCheck: { target: "github:acme/agent", ok: true } }),
    null,
  );
  assert.equal(
    runBlockedReason(state, null, { repoCheck: { target: "github:acme/agent", ok: false } }),
    "submit.v2.repo.issue.unverified",
  );
  // An empty objective comes first: it is the earlier screen.
  const blank = { ...state, task: { ...state.task, objective: " " } };
  assert.equal(
    computeStepIssue(blank, "task", null, { repoCheck: { target: "github:acme/agent", ok: false } }),
    "submit.v2.task.issue.objective",
  );
  assert.equal(runBlockedReason(blank, null), "submit.v2.task.issue.objective");
});

test("missing code reads as being written while the agent writes it", () => {
  const ready = readyState("standard");
  const noMetric = { ...ready, workspace: { ...ready.workspace, metricCode: "" } };
  assert.equal(runBlockedReason(noMetric, null), "submit.v2.metric.issue.metric_code");
  assert.equal(
    runBlockedReason(noMetric, null, { agentWriting: true }),
    "submit.v2.metric.agent.writing_metric",
  );
});

test("a contract that names a metric command passes the Metric step with no wizard code (SKY-770)", () => {
  const ready = readyState("standard");
  const noMetric = { ...ready, workspace: { ...ready.workspace, metricCode: "" } };
  const command = ["cargo", "run", "--bin", "score"];
  assert.equal(computeStepIssue(noMetric, "metric", null, { metricCommand: command }), null);
  assert.equal(runBlockedReason(noMetric, null, { metricCommand: command }), null);
  // A Python entry, or no entry, comes back from the check as null: metric.py stays required.
  assert.equal(
    computeStepIssue(noMetric, "metric", null, { metricCommand: null }),
    "submit.v2.metric.issue.metric_code",
  );
});

test("a library reference with rows counts as data for the Inputs step (SKY-1197)", () => {
  const ready = readyState("standard");
  const reference = {
    ...ready,
    task: { ...ready.task, needsData: true },
    inputs: { ...ready.inputs, cases: [], sourceDatasetId: "ds-1", columns: ["q", "answer"], rowCount: 40 },
  };
  assert.equal(computeStepIssue(reference, "inputs", null), null);
  const empty = { ...reference, inputs: { ...reference.inputs, rowCount: 0 } };
  assert.notEqual(computeStepIssue(empty, "inputs", null), null);
  const pair = { ...reference, inputs: { ...reference.inputs, rowCount: 1 } };
  assert.equal(computeStepIssue(pair, "inputs", null), "submit.v2.inputs.issue.pairs_need_two");
});
