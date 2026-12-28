import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { ModelConfig } from "@/shared/types/api";
import type {
  InputsSlice,
  MetaSlice,
  OptimizerSlice,
  RepoDraft,
  TaskSlice,
  WizardV2State,
  WorkspaceSlice,
} from "./wizard-v2";

const srcUrl = new URL("../../../", import.meta.url).href;
const contractUrl = new URL("../../../../../contracts/run-setup/", import.meta.url);

const STUBS: Record<string, string> = {
  // The sandbox helpers import React, the icons and the catalog only to draw a label.
  react: "export const createElement = () => null;",
  "@/shared/lib/messages": "export const msg = (key) => key;",
  "@/shared/ui/icons": "export const Cube = 0, Desktop = 0, Globe = 0;",
};

registerHooks({
  resolve(specifier, context, nextResolve) {
    const stub = STUBS[specifier];
    if (stub) return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(stub)}` };
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    if (specifier.startsWith(".") && !specifier.endsWith(".ts")) {
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, context.parentURL).href };
    }
    return nextResolve(specifier, context);
  },
});

const { repoRunRequest } = await import("./repo-run.ts");
const { metricOnCli, runMetricModel, runOptimizer, withoutCliHarness } = await import("./run-cli.ts");
const { aggregateTokenSource, runModels } = await import("./run-floor.ts");
const { scorerCallsModel, withScorerImports } = await import("./scorer-dependencies.ts");
const { withoutRemovedProposerFields } = await import("./clone-payload.ts");
const { requestSandboxProvider } = await import("../../../shared/lib/sandbox-provider.ts");

interface Payment {
  role: "reflection_model" | "metric_model";
  token_source: "managed" | "byok";
  byok_provider?: string;
}

interface Case {
  name: string;
  state: Partial<Record<"task" | "inputs" | "optimizer" | "workspace" | "meta", object>>;
  payments: Payment[];
  repoFiles: Record<string, string>;
  metricCommand: string[] | null;
  savedSecrets: Array<{ id: string; name: string; allowed_hosts: string[] }>;
  maxCostCents: number;
  request: unknown;
}

interface Contract {
  base: WizardV2State;
  username: string;
  sandboxProviders: { providers: Array<{ id: string; label: string }>; default_provider: string };
  cases: Case[];
}

const read = <T>(file: string): T => JSON.parse(readFileSync(new URL(file, contractUrl), "utf8")) as T;

/** A model config with the payment that the person picked for its role. */
function paid(config: ModelConfig | null, role: Payment["role"], payments: Payment[]): ModelConfig | null {
  const payment = payments.find((entry) => entry.role === role);
  return config && payment
    ? { ...config, token_source: payment.token_source, byok_provider: payment.byok_provider }
    : config;
}

/** The setup and the request options as `use-unified-wizard.tsx` makes them for a hosted run. */
function browserRequest(contract: Contract, entry: Case) {
  const { base } = contract;
  const merged: WizardV2State = {
    ...base,
    task: { ...base.task, ...entry.state.task },
    inputs: { ...base.inputs, ...entry.state.inputs },
    optimizer: { ...base.optimizer, ...entry.state.optimizer },
    workspace: { ...base.workspace, ...entry.state.workspace },
    meta: { ...base.meta, ...entry.state.meta },
  };
  const { metricCommand, payments } = entry;
  const empty = !merged.workspace.metricCode.trim() && !metricCommand;
  const workspace: WorkspaceSlice = {
    ...merged.workspace,
    metricCode: empty ? withScorerImports(entry.repoFiles["metric.py"] ?? "") : merged.workspace.metricCode,
    metricModel: paid(merged.workspace.metricModel, "metric_model", payments),
  };
  const optimizer: OptimizerSlice = {
    ...merged.optimizer,
    reflectionModel: paid(merged.optimizer.reflectionModel, "reflection_model", payments),
    proposer: withoutCliHarness(withoutRemovedProposerFields(merged.optimizer.proposer)),
    sandboxProvider: requestSandboxProvider(merged.optimizer.sandboxProvider, {
      status: "ready",
      catalog: contract.sandboxProviders,
    }),
  };
  const models = runModels(
    runOptimizer(optimizer),
    scorerCallsModel(workspace.metricCode) && !metricOnCli(workspace, optimizer),
    workspace.metricCode,
    runMetricModel(workspace, optimizer.proposer),
  );
  return repoRunRequest(
    { ...merged, workspace, optimizer },
    {
      username: contract.username,
      tokenSource: aggregateTokenSource(models),
      maxCostCents: entry.maxCostCents,
      savedSecrets: entry.savedSecrets,
      metricCommand,
    },
  );
}

test("each run setup fixture gives its request in the browser", async (t) => {
  const contract = read<Contract>("cases.json");
  for (const entry of contract.cases) {
    await t.test(entry.name, () => {
      // The request as the server reads it: JSON drops each undefined field.
      assert.deepEqual(JSON.parse(JSON.stringify(browserRequest(contract, entry))), entry.request);
    });
  }
});

// The typecheck fails when a wizard field is missing here, and the test fails
// when the contract file is missing it. The server then refuses or maps it.
const FIELDS: {
  state: Record<keyof WizardV2State, true>;
  task: Record<keyof TaskSlice, true>;
  repo: Record<keyof RepoDraft, true>;
  inputs: Record<keyof InputsSlice, true>;
  optimizer: Record<keyof OptimizerSlice, true>;
  workspace: Record<keyof WorkspaceSlice, true>;
  meta: Record<keyof MetaSlice, true>;
} = {
  state: {
    step: true,
    furthestStep: true,
    level: true,
    task: true,
    inputs: true,
    optimizer: true,
    workspace: true,
    meta: true,
  },
  task: {
    objective: true,
    background: true,
    repo: true,
    repoQuery: true,
    needsData: true,
  },
  repo: {
    provider: true,
    repository: true,
    branch: true,
    commit: true,
    editablePaths: true,
    setupCommand: true,
    createdBySkynet: true,
    secrets: true,
    localPath: true,
    envClashes: true,
    envChoices: true,
  },
  inputs: {
    mode: true,
    cases: true,
    stagedDatasetId: true,
    sourceDatasetId: true,
    datasetLabel: true,
    columns: true,
    sampleRows: true,
    rowCount: true,
    inputFields: true,
    expectedField: true,
    split: true,
    shuffle: true,
    rationale: true,
  },
  optimizer: {
    choice: true,
    taskModel: true,
    reflectionModel: true,
    followsDefaults: true,
    extraReflectionModels: true,
    budget: true,
    maxCostCents: true,
    budgetUncapped: true,
    budgetUncappedForced: true,
    limitSet: true,
    proposer: true,
    shinka: true,
    sandboxProvider: true,
  },
  workspace: {
    runCode: true,
    metricCode: true,
    metricModel: true,
    metricCli: true,
    files: true,
    filesBase: true,
    deleted: true,
    metricTimeoutSeconds: true,
  },
  meta: {
    name: true,
    description: true,
    isPrivate: true,
    tokenSource: true,
  },
};

test("the contract lists each field that a wizard draft can hold", () => {
  const listed = read<Record<string, string[]>>("draft-fields.json");
  const own = Object.fromEntries(Object.entries(FIELDS).map(([part, fields]) => [part, Object.keys(fields)]));
  assert.deepEqual(listed, own);
});
