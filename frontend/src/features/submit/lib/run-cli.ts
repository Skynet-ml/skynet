import { runCliId } from "@/shared/lib/cli-providers";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { BlackboxProposer, ModelConfig } from "@/shared/types/api";
import { resolveOptimizer, type OptimizerChoice } from "@/shared/types/unified-run";

import { scanMetricDeclarations, scanMetricModel, storedMetricModel } from "./run-floor";
import type { OptimizerSlice, WorkspaceSlice } from "./wizard-v2";

/** The parts of the user's own CLI setup that a run can leave out. */
export const CLI_SETUP_PARTS = ["instructions", "skills", "hooks", "mcp_servers"] as const;
export type CliSetupPart = (typeof CLI_SETUP_PARTS)[number];

/** What a run leaves out of the CLI's setup. An absent field means the full setup. */
export type CliSetup = Partial<Record<CliSetupPart, boolean>> & { mcp_servers_off?: string[] };

/** One CLI of the run's CLI list. */
export interface RunCliRow {
  id: string;
  label: string;
  available: boolean;
  /** Null when the Mac cannot tell; only false is signed out. */
  signed_in: boolean | null;
  models: Array<{ id: string; label: string }>;
  efforts: string[];
  /** The parts that this CLI can turn off. */
  setup: Partial<Record<CliSetupPart | "mcp_servers_off", boolean>>;
}

/** The CLI that answers the metric's model calls; no model means the CLI's default. */
export interface MetricCli {
  cli: string;
  model: string | null;
}

/**
 * The most agent sessions a run opens at once on one CLI. Keep it in step with
 * `SUBSCRIPTION_MAX_PARALLEL_SESSIONS` in backend/core/models/blackbox.py.
 */
export function sessionCap(cli: string): number {
  return ["antigravity", "claude-code"].includes(runCliId(cli)) ? 2 : 1;
}

/** The proposer of a run that uses none of the user's CLIs, such as a hosted run. */
export function withoutCliFields(proposer: BlackboxProposer): BlackboxProposer {
  const {
    subscription_cli: cli,
    subscription_model: _model,
    subscription_effort: _effort,
    cli_setup: _setup,
    harness,
    ...rest
  } = proposer;
  // The harness of a CLI run belongs to the CLI, not to a pick of the user.
  return harness && !cli ? { ...rest, harness } : rest;
}

/** The proposer with no harness beside a CLI: the server names that harness itself. */
export function withoutCliHarness(proposer: BlackboxProposer): BlackboxProposer {
  if (!proposer.subscription_cli || !("harness" in proposer)) return proposer;
  const { harness: _harness, ...rest } = proposer;
  return rest;
}

/** The proposer after a CLI pick. Another CLI has other models, efforts and setup. */
export function pickRunCli(proposer: BlackboxProposer, cli: string | null): BlackboxProposer {
  const rest = withoutCliFields(proposer);
  if (!cli) return rest;
  if (proposer.subscription_cli && runCliId(proposer.subscription_cli) === cli)
    return withoutCliHarness(proposer);
  return { ...rest, subscription_cli: cli };
}

/** The setup with only the values that differ from the default, or null for the full setup. */
export function compactSetup(setup: CliSetup): CliSetup | null {
  const kept: CliSetup = {};
  for (const part of CLI_SETUP_PARTS) if (setup[part] === false) kept[part] = false;
  // With every server off, the names add nothing.
  if (setup.mcp_servers !== false && setup.mcp_servers_off?.length)
    kept.mcp_servers_off = setup.mcp_servers_off;
  return Object.keys(kept).length > 0 ? kept : null;
}

type MetricFields = Pick<WorkspaceSlice, "metricCode" | "metricModel" | "metricCli">;

/** Whether the metric calls a model without a name, so the run can choose the model. */
export function metricModelIsOpen(code: string): boolean {
  const scan = scanMetricModel(code);
  return scan.uses && !scan.unknown && scanMetricDeclarations(code).names.length === 0;
}

/**
 * The API model the run sends for the metric. On a CLI run the user can pick
 * one for a metric that names none; any other run keeps only a stored model
 * that the metric code asks for.
 */
export function runMetricModel(
  workspace: MetricFields,
  proposer: BlackboxProposer,
): ModelConfig | null {
  if (proposer.subscription_cli) {
    if (workspace.metricCli) return null;
    if (workspace.metricModel && metricModelIsOpen(workspace.metricCode))
      return workspace.metricModel;
  }
  return storedMetricModel(workspace.metricModel, workspace.metricCode);
}

/**
 * Whether the user's CLI answers the metric's model calls, so they use no API
 * model. Keep it in step with `cli_metric_model` in the backend: a model that
 * the metric names goes to the API only when the run sends an API model.
 */
export function metricOnCli(workspace: MetricFields, optimizer: OptimizerSlice): boolean {
  if (!optimizer.proposer.subscription_cli) return false;
  if (workspace.metricCli) return true;
  const scan = scanMetricModel(workspace.metricCode);
  if (!scan.uses || scan.unknown || runMetricModel(workspace, optimizer.proposer)) return false;
  return (
    metricModelIsOpen(workspace.metricCode) || !runOptimizer(optimizer).reflectionModel?.name.trim()
  );
}

/**
 * Whether the agent's CLI can answer the optimizer's own model calls, so the
 * run needs no API model. ShinkaEvolve needs embeddings and more than one
 * model, which no CLI gives. Only the Mac app has the user's CLIs.
 */
export function cliReflects(proposer: BlackboxProposer, choice: OptimizerChoice): boolean {
  return (
    isLocalMode() && !!proposer.subscription_cli && resolveOptimizer(choice) !== "shinka_evolve"
  );
}

/** The reflection model that the user picked for a CLI run; a default is no pick. */
export function pickedReflection(optimizer: OptimizerSlice): ModelConfig | null {
  const { followsDefaults, reflectionModel } = optimizer;
  return !followsDefaults?.reflectionModel && reflectionModel?.name.trim() ? reflectionModel : null;
}

/** The optimizer as the run sends it. A CLI run sends only a model that the user picked. */
export function runOptimizer(optimizer: OptimizerSlice): OptimizerSlice {
  if (!cliReflects(optimizer.proposer, optimizer.choice)) return optimizer;
  return {
    ...optimizer,
    taskModel: null,
    reflectionModel: pickedReflection(optimizer),
    extraReflectionModels: [],
  };
}
