import * as React from "react";
import { formatMsg, msg } from "@/shared/lib/messages";

import type { AgentToolCall } from "@/shared/ui/agent/types";
import type { ActivityKind } from "@/shared/lib/activity-summary";
import { TERMS } from "@/shared/lib/terms";

import { UUID_RE } from "../lib/entry-format";
import { isArtifactTool, nativeToolVerb } from "../lib/tool-meta";
import { hostOf } from "../lib/tool-results";

import { AnalyticsSummaryCard } from "./AnalyticsSummaryCard";
import { listenForBudgetQuestions } from "./ArtifactBudgetCard";
import { ArtifactCard } from "./ArtifactCard";
import { ArtifactJobCard } from "./ArtifactJobCard";
import { ScheduleCard } from "./ScheduleCard";
import { ArtifactQuestionSlot } from "./ArtifactQuestionCard";
import { commandSummary } from "./CommandBox";
import { GithubReposCard } from "./GithubReposCard";
import { JobSummaryCard } from "./JobSummaryCard";
import { SearchResultsCard } from "./SearchResultsCard";
import { SendToUserCard } from "./SendToUserCard";
import {
  AgentModelsCard,
  DatasetProfileCard,
  DiscoverModelsCard,
  EngineCatalogCard,
  LibraryDatasetsCard,
  OptimizerCatalogCard,
  SampleDatasetsCard,
  StagedSampleCard,
  ValidateCodeCard,
  ValidateDatasetCard,
} from "./SetupToolCards";
import { SubmitSummaryCard } from "./SubmitSummaryCard";
import {
  ChatTabCard,
  CreatedRepoCard,
  GithubToolCard,
  JobListCard,
  JobLogsCard,
  LinkResultsCard,
  OpenPageCard,
  RegistryCard,
  RepoFileCard,
  RepoFolderCard,
  RunLifecycleCard,
  SettingsListCard,
  SettingValuesCard,
  SetupCard,
  SetupCheckCard,
  StatusCountsCard,
  ToolCardBoundary,
  UsageStatsCard,
  WebPagesCard,
  WorkspaceWriteCard,
} from "./ToolResultCards";
import { FolderRequestCard } from "./FolderRequestCard";
import { WalletCard } from "./WalletCard";
import { TurnCheckCard } from "./TurnCheckCard";
import { WizardBackCard, WizardContinueCard } from "./WizardNavCard";
import { WizardNoteCard } from "./WizardNoteCard";
import { WizardWriteCard } from "./WizardWriteCard";

export interface ToolRenderer {
  /**
   * The call's rendering once it has finished. A result report is a step row
   * that opens to its result; only the submit summary, which links to the new
   * run, stands apart from the turn's steps.
   */
  card?: (call: AgentToolCall) => React.ReactNode;
  summary?: (call: AgentToolCall) => string | null;
  /** The card also renders while the call runs, for an artifact's live text. */
  live?: boolean;
}

// The budget question of an artifact's Model block (SKY-1050) is one more
// question under its card, so it shows only in the chat.
listenForBudgetQuestions();

// One renderer for every artifact tool, matched by name in `getToolRenderer`.
// The artifact's open question (SKY-1049) shows under its card.
const ARTIFACT_RENDERER: ToolRenderer = {
  card: (call) => (
    <>
      <ArtifactCard call={call} />
      <ArtifactQuestionSlot call={call} />
    </>
  ),
  live: true,
};

// What each tool does, for the summary line over a burst of steps ("Edited
// a file, ran a check, read results"). A tool not listed reads by its name:
// get_/list_ tools read, anything else is a generic tool.
const TOOL_KINDS: Record<string, ActivityKind> = {
  delete_job_optimizations: "act",
  bulk_delete_jobs_optimizations_bulk_delete_post: "act",
  delete_artifact: "act",
  delete_artifacts: "act",
  rename_job_optimizations: "act",
  toggle_pin_job_optimizations: "act",
  bulk_pin_jobs_optimizations_bulk_pin_post: "act",
  cancel_job_optimizations: "act",
  bulk_cancel_jobs_optimizations_bulk_cancel_post: "act",
  clone_job_optimizations: "act",
  retry_job_optimizations: "act",
  pause_job_optimizations: "act",
  resume_job_optimizations: "act",
  restart_job_optimizations: "act",
  create_schedule: "act",
  update_schedule: "act",
  pause_schedule: "act",
  watch_pull_request: "act",
  unwatch_pull_request: "act",
  resume_schedule: "act",
  delete_schedule: "act",
  run_schedule_now: "act",
  start_chat: "act",
  update_chat: "act",
  add_mcp_server: "act",
  send_to_user: "act",
  find_chats: "search",
  read_chat: "read",
  set_next_run: "act",
  job_start: "act",
  job_stop: "act",
  job_message: "act",
  job_list: "read",
  job_output: "read",
  submit_unified_run_optimize_post: "act",
  update_user_preferences: "act",
  update_wizard_state: "act",
  remember_for_later: "act",
  send_feedback: "act",
  continue_to_next_screen: "act",
  go_back_to_screen: "act",
  set_column_roles_datasets_column_roles_post: "act",
  stage_sample_dataset_datasets_samples: "act",
  change_setting: "act",
  set_app_theme: "act",
  list_mods: "read",
  write_mod: "act",
  set_mod_enabled: "act",
  delete_mod: "act",
  change_protected_setting: "act",
  open_page: "act",
  open_tab: "act",
  start_optimization: "act",
  launch_optimization: "act",
  validate_code_validate_code_post: "check",
  check_setup: "check",
  validate_datasets_validate_post: "check",
  public_search_dashboard_search_post: "search",
  web_search: "search",
  search_docs: "search",
  discover_models_models_discover_post: "search",
  crawl_site: "read",
  fetch_url: "read",
  read_repo_file: "read",
  list_repo_folder: "read",
  read_scratch_file: "read",
  terminal_read: "read",
  ui_library_list: "read",
  optimizer_catalog_optimizers_get: "read",
  write_workspace_file: "act",
  edit_workspace_file: "act",
  create_github_repository_connectors_github_repos_post: "act",
  search_repositories: "search",
  search_code: "search",
  search_commits: "search",
  profile_datasets_profile_post: "read",
  blackbox_engines_blackbox_engines_get: "read",
};

/**
 * Say what kind of step a tool is, for the summary line over its burst.
 *
 * Args:
 *   tool: The tool's name.
 *
 * Returns:
 *   Its kind; get_/list_ tools read, a local CLI's tool has its verb's kind,
 *   and an unknown tool is a generic one.
 */
export function getToolKind(tool: string): ActivityKind {
  const kind = TOOL_KINDS[tool];
  if (kind) return kind;
  if (/^(get|list)_/.test(tool)) return "read";
  const verb = nativeToolVerb(tool);
  if (verb === "list") return "read";
  if (verb === "image") return "tool";
  return verb === "web" ? "search" : (verb ?? "tool");
}

function getArgs(call: AgentToolCall): Record<string, unknown> {
  const p = (call.payload ?? {}) as Record<string, unknown>;
  const a = p.arguments;
  return a && typeof a === "object" && !Array.isArray(a) ? (a as Record<string, unknown>) : {};
}

function getResult(call: AgentToolCall): unknown {
  const p = (call.payload ?? {}) as Record<string, unknown>;
  return p.result;
}

function shortId(v: unknown): string | undefined {
  if (typeof v !== "string") return undefined;
  return UUID_RE.test(v) ? v.slice(0, 8) : v;
}

function pickId(args: Record<string, unknown>): string | undefined {
  return shortId(args.id ?? args.optimization_id ?? args.job_id ?? args.sample_id);
}

function pickIds(args: Record<string, unknown>): string[] {
  const raw = args.ids ?? args.optimization_ids;
  if (!Array.isArray(raw)) return [];
  return raw.filter((x): x is string => typeof x === "string");
}

function byStatus(
  call: AgentToolCall,
  map: { running: string; done: string; error?: string },
): string {
  if (call.status === "running") return map.running;
  if (call.status === "error") return map.error ?? map.done;
  return map.done;
}

function truncate(s: string, n: number): string {
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

function argStr(call: AgentToolCall, ...keys: string[]): string {
  const args = getArgs(call);
  for (const k of keys) {
    const v = args[k];
    if (typeof v === "string" && v.trim()) return v.trim();
  }
  return "";
}

/** The step line names what the call looked at: its query, site, path or id. */
function querySummary(call: AgentToolCall): string | null {
  const q = argStr(call, "query", "q");
  return q ? `“${truncate(q, 48)}”` : null;
}

function siteSummary(call: AgentToolCall): string | null {
  const url = argStr(call, "url");
  return url ? hostOf(url) || truncate(url, 48) : null;
}

function pathSummary(call: AgentToolCall): string | null {
  // Old saved repo reads carry the path only in ``reason``.
  const path = argStr(call, "path") || call.reason?.trim();
  return path ? truncate(path, 56) : null;
}

function githubSummary(call: AgentToolCall): string | null {
  const query = querySummary(call);
  if (query) return query;
  const owner = argStr(call, "owner");
  const repo = argStr(call, "repo");
  const where = owner && repo ? `${owner}/${repo}` : repo;
  const ref = argStr(call, "path", "sha", "tag", "branch");
  return [where, ref].filter(Boolean).join(" · ") || null;
}

function idSummary(call: AgentToolCall): string | null {
  return pickId(getArgs(call)) ?? null;
}

const GITHUB_TOOLS = [
  "search_repositories",
  "search_code",
  "search_commits",
  "get_file_contents",
  "list_branches",
  "list_commits",
  "get_commit",
  "list_tags",
  "get_tag",
  "list_releases",
  "get_latest_release",
  "get_release_by_tag",
];

const RENDERERS: Record<string, ToolRenderer> = {
  delete_job_optimizations: {
    summary: (call) => {
      const id = pickId(getArgs(call));
      return byStatus(call, {
        running: id
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.2", { p1: id })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.3", {
              p1: TERMS.optimization,
            }),
        done: id
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.4", { p1: id })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.5", {
              p1: TERMS.optimization,
            }),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.1"),
      });
    },
  },

  bulk_delete_jobs_optimizations_bulk_delete_post: {
    summary: (call) => {
      const n = pickIds(getArgs(call)).length;
      return byStatus(call, {
        running: n
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.6", {
              p1: n,
              p2: TERMS.optimizationPlural,
            })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.7", {
              p1: TERMS.optimizationPlural,
            }),
        done: n
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.8", {
              p1: n,
              p2: TERMS.optimizationPlural,
            })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.9", {
              p1: TERMS.optimizationPlural,
            }),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.2"),
      });
    },
  },

  rename_job_optimizations: {
    summary: (call) => {
      const args = getArgs(call);
      const raw =
        typeof args.new_name === "string"
          ? args.new_name
          : typeof args.name === "string"
            ? args.name
            : undefined;
      const name = raw ? truncate(raw, 26) : undefined;
      return byStatus(call, {
        running: name
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.10", { p1: name })
          : msg("auto.features.agent.panel.lib.tool.renderers.literal.3"),
        done: name
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.11", { p1: name })
          : msg("auto.features.agent.panel.lib.tool.renderers.literal.4"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.5"),
      });
    },
  },

  toggle_pin_job_optimizations: {
    summary: (call) => {
      const args = getArgs(call);
      const pin = Boolean(args.pinned ?? args.value);
      return byStatus(call, {
        running: pin
          ? msg("auto.features.agent.panel.lib.tool.renderers.literal.6")
          : msg("auto.features.agent.panel.lib.tool.renderers.literal.7"),
        done: pin
          ? msg("auto.features.agent.panel.lib.tool.renderers.literal.8")
          : msg("auto.features.agent.panel.lib.tool.renderers.literal.9"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.10"),
      });
    },
  },

  bulk_pin_jobs_optimizations_bulk_pin_post: {
    summary: (call) => {
      const args = getArgs(call);
      const n = pickIds(args).length;
      const pin = Boolean(args.pinned ?? args.value);
      return byStatus(call, {
        running: pin
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.12", { p1: n })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.13", { p1: n }),
        done: pin
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.14", { p1: n })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.15", { p1: n }),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.16"),
      });
    },
  },

  cancel_job_optimizations: {
    summary: (call) => {
      const id = pickId(getArgs(call));
      return byStatus(call, {
        running: msg("auto.features.agent.panel.lib.tool.renderers.literal.18"),
        done: id
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.20", { p1: id })
          : msg("auto.features.agent.panel.lib.tool.renderers.literal.19"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.20"),
      });
    },
  },

  bulk_cancel_jobs_optimizations_bulk_cancel_post: {
    summary: (call) => {
      const n = pickIds(getArgs(call)).length;
      return byStatus(call, {
        running: n
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.39", { p1: n })
          : msg("auto.features.agent.panel.lib.tool.renderers.literal.18"),
        done: n
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.40", { p1: n })
          : msg("auto.features.agent.panel.lib.tool.renderers.literal.19"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.63"),
      });
    },
  },

  clone_job_optimizations: {
    summary: (call) => {
      const args = getArgs(call);
      const n = typeof args.count === "number" && args.count > 0 ? args.count : 1;
      return byStatus(call, {
        running:
          n > 1
            ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.21", { p1: n })
            : msg("auto.features.agent.panel.lib.tool.renderers.literal.21"),
        done:
          n > 1
            ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.22", { p1: n })
            : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.23", {
                p1: TERMS.optimization,
              }),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.22"),
      });
    },
  },

  retry_job_optimizations: {
    summary: (call) =>
      byStatus(call, {
        running: msg("auto.features.agent.panel.lib.tool.renderers.literal.23"),
        done: msg("auto.features.agent.panel.lib.tool.renderers.literal.24"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.25"),
      }),
  },

  submit_unified_run_optimize_post: {
    card: (call) => <SubmitSummaryCard call={call} />,
    summary: (call) => {
      const args = getArgs(call);
      const raw = typeof args.name === "string" ? args.name : undefined;
      const name = raw ? truncate(raw, 24) : undefined;
      return byStatus(call, {
        running: name
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.24", { p1: name })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.25", {
              p1: TERMS.optimizationTypeRun,
            }),
        done: name
          ? formatMsg("auto.features.agent.panel.lib.tool.renderers.template.26", {
              p1: TERMS.optimizationTypeRun,
              p2: name,
            })
          : formatMsg("auto.features.agent.panel.lib.tool.renderers.template.27", {
              p1: TERMS.optimizationTypeRun,
            }),
        error: formatMsg("auto.features.agent.panel.lib.tool.renderers.template.28", {
          p1: TERMS.optimizationTypeRun,
        }),
      });
    },
  },

  update_user_preferences: {
    summary: (call) =>
      byStatus(call, {
        running: msg("settings.agent.settings_tool.updating"),
        done: msg("settings.agent.settings_tool.updated"),
        error: msg("settings.agent.settings_tool.update_failed"),
      }),
  },

  list_jobs_optimizations_get: {
    card: (call) => <JobListCard call={call} />,
    summary: (call) => {
      if (call.status === "running")
        return formatMsg("auto.features.agent.panel.lib.tool.renderers.template.32", {
          p1: TERMS.optimizationPlural,
        });
      if (call.status === "error")
        return msg("auto.features.agent.panel.lib.tool.renderers.literal.26");
      const result = getResult(call);
      let count: number | null = null;
      if (Array.isArray(result)) count = result.length;
      else if (result && typeof result === "object") {
        const r = result as Record<string, unknown>;
        const items = r.items ?? r.jobs ?? r.optimizations;
        if (Array.isArray(items)) count = items.length;
      }
      return count !== null
        ? `${count} ${TERMS.optimizationPlural}`
        : msg("auto.features.agent.panel.lib.tool.renderers.literal.27");
    },
  },

  check_setup: {
    card: (call) => <SetupCheckCard call={call} />,
    summary: (call) => {
      if (call.status === "running") return msg("agent.tool.check_setup.running");
      const result = getResult(call);
      if (result && typeof result === "object") {
        const ok = (result as Record<string, unknown>).ok;
        if (ok === true) return msg("agent.tool.check_setup.ok");
        if (ok === false) return msg("agent.tool.check_setup.failed");
      }
      return null;
    },
  },

  validate_code_validate_code_post: {
    summary: (call) => {
      if (call.status === "running")
        return msg("auto.features.agent.panel.lib.tool.renderers.literal.43");
      const result = getResult(call);
      if (result && typeof result === "object") {
        const valid = (result as Record<string, unknown>).valid;
        if (valid === true) return msg("auto.features.agent.panel.lib.tool.renderers.literal.44");
        if (valid === false) return msg("auto.features.agent.panel.lib.tool.renderers.literal.45");
      }
      return byStatus(call, {
        running: msg("auto.features.agent.panel.lib.tool.renderers.literal.46"),
        done: msg("auto.features.agent.panel.lib.tool.renderers.literal.47"),
      });
    },
    card: (call) => <ValidateCodeCard call={call} />,
  },

  profile_datasets_profile_post: {
    summary: (call) =>
      byStatus(call, {
        running: formatMsg("auto.features.agent.panel.lib.tool.renderers.template.36", {
          p1: TERMS.dataset,
        }),
        done: msg("auto.features.agent.panel.lib.tool.renderers.literal.51"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.52"),
      }),
    card: (call) => <DatasetProfileCard call={call} />,
  },

  discover_models_models_discover_post: {
    summary: (call) =>
      byStatus(call, {
        running: msg("auto.features.agent.panel.lib.tool.renderers.literal.53"),
        done: msg("auto.features.agent.panel.lib.tool.renderers.literal.54"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.55"),
      }),
    card: (call) => <DiscoverModelsCard call={call} />,
  },

  set_column_roles_datasets_column_roles_post: {
    summary: (call) =>
      byStatus(call, {
        running: msg("auto.features.agent.panel.lib.tool.renderers.literal.57"),
        done: msg("auto.features.agent.panel.lib.tool.renderers.literal.58"),
        error: msg("auto.features.agent.panel.lib.tool.renderers.literal.59"),
      }),
    card: (call) => <WizardWriteCard call={call} />,
  },

  public_search_dashboard_search_post: {
    card: (call) => <SearchResultsCard call={call} />,
  },

  get_job_summary_optimizations: {
    card: (call) => <JobSummaryCard call={call} />,
  },

  get_analytics_summary_analytics_summary_get: {
    card: (call) => <AnalyticsSummaryCard call={call} />,
  },

  get_wallet_for_agent: {
    card: (call) => <WalletCard call={call} />,
  },

  update_wizard_state: {
    card: (call) => <WizardWriteCard call={call} />,
  },

  remember_for_later: {
    card: (call) => <WizardNoteCard call={call} />,
  },

  continue_to_next_screen: {
    card: (call) => <WizardContinueCard call={call} />,
  },

  go_back_to_screen: {
    card: (call) => <WizardBackCard call={call} />,
  },

  turn_check: {
    card: (call) => <TurnCheckCard call={call} />,
  },

  list_github_repositories_connectors_github_repos_get: {
    card: (call) => <GithubReposCard call={call} />,
  },

  list_host_repositories_connectors: {
    card: (call) => <GithubReposCard call={call} />,
  },

  optimizer_catalog_optimizers_get: {
    card: (call) => <OptimizerCatalogCard call={call} />,
  },

  blackbox_engines_blackbox_engines_get: {
    card: (call) => <EngineCatalogCard call={call} />,
  },

  list_models_for_agent: {
    card: (call) => <AgentModelsCard call={call} />,
  },

  validate_datasets_validate_post: {
    card: (call) => <ValidateDatasetCard call={call} />,
  },

  list_datasets_for_agent: {
    card: (call) => <LibraryDatasetsCard call={call} />,
  },

  list_sample_datasets_datasets_samples_get: {
    card: (call) => <SampleDatasetsCard call={call} />,
  },

  stage_sample_dataset_datasets_samples: {
    card: (call) => <StagedSampleCard call={call} />,
  },

  web_search: { card: (call) => <LinkResultsCard call={call} />, summary: querySummary },
  search_docs: { card: (call) => <LinkResultsCard call={call} />, summary: querySummary },
  fetch_url: { card: (call) => <WebPagesCard call={call} />, summary: siteSummary },
  crawl_site: { card: (call) => <WebPagesCard call={call} />, summary: siteSummary },

  read_repo_file: { card: (call) => <RepoFileCard call={call} />, summary: pathSummary },
  list_repo_folder: {
    card: (call) => <RepoFolderCard call={call} />,
    summary: (call) => pathSummary(call) ?? "/",
  },
  write_workspace_file: {
    card: (call) => <WorkspaceWriteCard call={call} />,
    summary: pathSummary,
  },
  edit_workspace_file: {
    card: (call) => <WorkspaceWriteCard call={call} />,
    summary: pathSummary,
  },
  exec_command: { summary: (call) => commandSummary(argStr(call, "cmd")) },
  request_folder: { card: (call) => <FolderRequestCard call={call} /> },
  use_folder: { summary: (call) => argStr(call, "path") },
  save_secret_from_command: { summary: (call) => argStr(call, "name") },
  delete_saved_secret: { summary: (call) => argStr(call, "name") },
  set_secret_hosts: { summary: (call) => argStr(call, "name") },
  delete_artifact: { summary: (call) => shortId(argStr(call, "artifact_id")) ?? "" },
  delete_artifacts: {
    summary: (call) => {
      const ids = getArgs(call).artifact_ids;
      const count = Array.isArray(ids) ? ids.length : 0;
      return formatMsg("agent.tool.delete_artifacts.summary", { p1: String(count) });
    },
  },

  ...Object.fromEntries(
    GITHUB_TOOLS.map((tool): [string, ToolRenderer] => [
      tool,
      { card: (call) => <GithubToolCard call={call} />, summary: githubSummary },
    ]),
  ),

  get_job_logs_optimizations: {
    card: (call) => <JobLogsCard call={call} />,
    summary: idSummary,
  },
  pause_job_optimizations: {
    card: (call) => <RunLifecycleCard call={call} />,
    summary: idSummary,
  },
  resume_job_optimizations: {
    card: (call) => <RunLifecycleCard call={call} />,
    summary: idSummary,
  },
  restart_job_optimizations: {
    card: (call) => <RunLifecycleCard call={call} />,
    summary: idSummary,
  },
  get_optimizer_stats_analytics_optimizers_get: {
    card: (call) => <UsageStatsCard call={call} />,
  },
  get_model_stats_analytics_models_get: {
    card: (call) => <UsageStatsCard call={call} />,
  },
  get_optimization_counts_optimizations_counts_get: {
    card: (call) => <StatusCountsCard call={call} />,
  },
  get_registry_snapshot_registry_get: {
    card: (call) => <RegistryCard call={call} />,
  },

  list_settings: { card: (call) => <SettingsListCard call={call} /> },
  get_setting: {
    card: (call) => <SettingValuesCard call={call} />,
    summary: (call) => argStr(call, "key") || null,
  },
  change_setting: {
    card: (call) => <SettingValuesCard call={call} />,
    summary: (call) => argStr(call, "key") || null,
  },
  set_app_theme: {
    summary: (call) => {
      if (getArgs(call).clear === true) {
        return byStatus(call, {
          running: msg("agent.tool.set_app_theme.removing"),
          done: msg("agent.tool.set_app_theme.removed"),
          error: msg("agent.tool.set_app_theme.remove_failed"),
        });
      }
      const label = argStr(call, "label");
      return byStatus(call, {
        running: msg("agent.tool.set_app_theme.setting"),
        done: label
          ? formatMsg("agent.tool.set_app_theme.set_named", { label })
          : msg("agent.tool.set_app_theme.set"),
        error: msg("agent.tool.set_app_theme.failed"),
      });
    },
  },
  list_mods: {
    summary: (call) =>
      byStatus(call, {
        running: msg("agent.tool.list_mods.running"),
        done: msg("agent.tool.list_mods.done"),
        error: msg("agent.tool.list_mods.failed"),
      }),
  },
  write_mod: {
    summary: (call) => {
      const name = argStr(call, "name");
      return byStatus(call, {
        running: msg("agent.tool.write_mod.running"),
        done: name ? formatMsg("agent.tool.write_mod.done", { name }) : msg("agent.tool.write_mod.title"),
        error: msg("agent.tool.write_mod.failed"),
      });
    },
  },
  set_mod_enabled: {
    summary: (call) => {
      const name = argStr(call, "name");
      const on = getArgs(call).enabled !== false;
      return byStatus(call, {
        running: msg("agent.tool.set_mod_enabled.running"),
        done: formatMsg(on ? "agent.tool.set_mod_enabled.on" : "agent.tool.set_mod_enabled.off", { name }),
        error: msg("agent.tool.set_mod_enabled.failed"),
      });
    },
  },
  delete_mod: {
    summary: (call) =>
      byStatus(call, {
        running: msg("agent.tool.delete_mod.running"),
        done: formatMsg("agent.tool.delete_mod.done", { name: argStr(call, "name") }),
        error: msg("agent.tool.delete_mod.failed"),
      }),
  },
  change_protected_setting: {
    card: (call) => <SettingValuesCard call={call} />,
    summary: (call) => argStr(call, "action") || null,
  },
  open_page: {
    card: (call) => <OpenPageCard call={call} />,
    summary: (call) => argStr(call, "tab", "path") || null,
  },
  open_tab: {
    card: (call) => <ChatTabCard call={call} />,
    summary: (call) => argStr(call, "kind") || null,
  },
  start_optimization: {
    card: (call) => <SetupCard call={call} />,
    summary: (call) => argStr(call, "clone_from") || null,
  },
  launch_optimization: { card: (call) => <ChatTabCard call={call} /> },

  create_github_repository_connectors_github_repos_post: {
    card: (call) => <CreatedRepoCard call={call} />,
    summary: (call) => argStr(call, "name") || null,
  },
  create_schedule: {
    card: (call) => <ScheduleCard call={call} />,
    summary: (call) => argStr(call, "title") || null,
  },
  update_schedule: { card: (call) => <ScheduleCard call={call} /> },
  run_schedule_now: { card: (call) => <ScheduleCard call={call} /> },
  start_chat: {
    card: (call) => <ScheduleCard call={call} />,
    summary: (call) => argStr(call, "title") || null,
  },
  find_chats: { summary: querySummary },
  read_chat: {
    summary: (call) => {
      const title = (getResult(call) as { title?: unknown } | null | undefined)?.title;
      return typeof title === "string" && title ? truncate(title, 48) : null;
    },
  },
  update_chat: { summary: (call) => argStr(call, "title") || null },
  add_mcp_server: { summary: (call) => argStr(call, "name") || null },
  send_to_user: { card: (call) => <SendToUserCard call={call} />, live: true },
  job_start: {
    card: (call) => <ArtifactJobCard call={call} />,
    summary: (call) => argStr(call, "title") || null,
  },
  artifact_job_notice: { card: (call) => <ArtifactJobCard call={call} /> },
};

const GUARDED = new Map<string, ToolRenderer>();

export function getToolRenderer(tool: string): ToolRenderer | undefined {
  const renderer = RENDERERS[tool] ?? (isArtifactTool(tool) ? ARTIFACT_RENDERER : undefined);
  const card = renderer?.card;
  if (!renderer || !card) return renderer;
  // One wrapped renderer for each tool, so its card keeps the same identity.
  let guarded = GUARDED.get(tool);
  if (!guarded) {
    guarded = {
      ...renderer,
      card: (call) => <ToolCardBoundary call={call} card={card} />,
    };
    GUARDED.set(tool, guarded);
  }
  return guarded;
}
