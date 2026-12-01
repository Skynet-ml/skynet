import {
  ArrowSquareOut,
  ArrowsClockwise,
  BookOpen,
  Books,
  ChartBar,
  ChatCenteredDots,
  Check,
  CheckCircle,
  ClockCounterClockwise,
  Code,
  Copy,
  Cpu,
  Cube,
  Database,
  FadersHorizontal,
  Feather,
  FileCode,
  FileMagnifyingGlass,
  FileText,
  FloppyDisk,
  FlowArrow,
  FolderOpen,
  Gauge,
  Gear,
  GearSix,
  GitBranch,
  GitCommit,
  GithubLogo,
  Globe,
  Hash,
  Info,
  Key,
  LinkSimple,
  ListBullets,
  ListChecks,
  MagicWand,
  MagnifyingGlass,
  Megaphone,
  Package,
  Pause,
  PencilSimple,
  Play,
  PushPin,
  RocketLaunch,
  Scroll,
  SealCheck,
  ShieldCheck,
  Sparkle,
  Square,
  Stack,
  Tag,
  Target,
  Trash,
  TreeStructure,
  TrendUp,
  UploadSimple,
  Wallet,
  type Icon,
} from "@/shared/ui/icons";
import { TERMS } from "@/shared/lib/terms";
import { formatMsg, msg } from "@/shared/lib/messages";

export type ApprovalSeverity = "destructive" | "warning" | "info";

export interface ToolMeta {
  title: string;
  description: string;
  confirmLabel: string;
  severity: ApprovalSeverity;
  icon: Icon;
}

// Locale strings are stored as thunks, not resolved values: `msg()` reads the
// active locale's catalog, which is delivered out of band and is empty at
// module-eval time on the server (so a bare `msg()` freezes to the raw key,
// process-wide) yet populated in the browser — resolving eagerly here would
// hydrate-mismatch. The accessors below call the thunks per request, where the
// catalog is pinned. `severity`/`icon` are locale-independent and stay concrete.
type LocaleString = () => string;

interface ToolMetaDef {
  title: LocaleString;
  description: LocaleString;
  confirmLabel: LocaleString;
  severity: ApprovalSeverity;
  icon: Icon;
}

export const TOOL_META: Record<string, ToolMetaDef> = {
  delete_job_optimizations: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.1", {
        p1: TERMS.optimization,
      }),
    description: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.2", {
        p1: TERMS.optimization,
      }),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.1"),
    severity: "destructive",
    icon: Trash,
  },
  bulk_delete_jobs_optimizations_bulk_delete_post: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.3", {
        p1: TERMS.optimizationPlural,
      }),
    description: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.4", {
        p1: TERMS.optimizationPlural,
      }),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.2"),
    severity: "destructive",
    icon: Trash,
  },
  cancel_job_optimizations: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.5", {
        p1: TERMS.optimization,
      }),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.6"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.7"),
    severity: "warning",
    icon: Square,
  },
  bulk_cancel_jobs_optimizations_bulk_cancel_post: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.26", {
        p1: TERMS.optimizationPlural,
      }),
    description: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.27", {
        p1: TERMS.optimizationPlural,
      }),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.69"),
    severity: "warning",
    icon: Square,
  },
  rename_job_optimizations: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.11", {
        p1: TERMS.optimization,
      }),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.9"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.10"),
    severity: "info",
    icon: PencilSimple,
  },
  toggle_pin_job_optimizations: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.11"),
    description: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.12", {
        p1: TERMS.optimization,
      }),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.12"),
    severity: "info",
    icon: PushPin,
  },
  validate_code_validate_code_post: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.20"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.21"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.22"),
    severity: "info",
    icon: CheckCircle,
  },
  profile_datasets_profile_post: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.15", { p1: TERMS.dataset }),
    description: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.16", {
        p1: TERMS.dataset,
      }),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.23"),
    severity: "info",
    icon: FileMagnifyingGlass,
  },
  discover_models_models_discover_post: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.24"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.25"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.26"),
    severity: "info",
    icon: MagnifyingGlass,
  },
  clone_job_optimizations: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.17", {
        p1: TERMS.optimization,
      }),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.30"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.31"),
    severity: "warning",
    icon: Copy,
  },
  retry_job_optimizations: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.18", {
        p1: TERMS.optimization,
      }),
    description: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.19", {
        p1: TERMS.optimizationTypeRun,
      }),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.32"),
    severity: "warning",
    icon: ArrowsClockwise,
  },
  bulk_pin_jobs_optimizations_bulk_pin_post: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.21", {
        p1: TERMS.optimizationPlural,
      }),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.35"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.36"),
    severity: "info",
    icon: PushPin,
  },
  set_column_roles_datasets_column_roles_post: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.46"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.47"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.48"),
    severity: "info",
    icon: Tag,
  },
  list_jobs_optimizations_get: {
    title: () =>
      formatMsg("auto.features.agent.panel.lib.tool.meta.template.25", {
        p1: TERMS.optimizationPlural,
      }),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.49"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.50"),
    severity: "info",
    icon: FileMagnifyingGlass,
  },
  update_wizard_state: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.54"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.55"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.56"),
    severity: "info",
    icon: MagicWand,
  },
  update_user_preferences: {
    title: () => msg("settings.agent.settings_tool.title"),
    description: () => msg("settings.agent.settings_tool.description"),
    confirmLabel: () => msg("settings.agent.settings_tool.confirm"),
    severity: "info",
    icon: FadersHorizontal,
  },
  public_search_dashboard_search_post: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.57"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.58"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.59"),
    severity: "info",
    icon: MagnifyingGlass,
  },
  get_job_logs_optimizations: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.63"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.64"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.65"),
    severity: "info",
    icon: Scroll,
  },
  get_analytics_summary_analytics_summary_get: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.66"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.67"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.68"),
    severity: "info",
    icon: ChartBar,
  },
  get_wallet_for_agent: {
    title: () => msg("auto.features.agent.panel.components.walletcard.title"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.80"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.62"),
    severity: "info",
    icon: Wallet,
  },
  list_tagging_sessions_for_agent: {
    title: () => msg("auto.features.agent.panel.components.taggingsessionscard.title"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.81"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.62"),
    severity: "info",
    icon: Tag,
  },
  list_datasets_for_agent: {
    title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.79"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.82"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.62"),
    severity: "info",
    icon: Database,
  },
  create_github_repository_connectors_github_repos_post: {
    title: () => msg("agent.tool.github_create_repo.title"),
    description: () => msg("agent.tool.github_create_repo.description"),
    confirmLabel: () => msg("agent.tool.github_create_repo.confirm"),
    severity: "warning",
    icon: Sparkle,
  },
  pause_job_optimizations: {
    title: () => formatMsg("agent.tool.pause_job.title", { p1: TERMS.optimization }),
    description: () => msg("agent.tool.pause_job.description"),
    confirmLabel: () => msg("agent.tool.pause_job.confirm"),
    severity: "warning",
    icon: Pause,
  },
  resume_job_optimizations: {
    title: () => formatMsg("agent.tool.resume_job.title", { p1: TERMS.optimization }),
    description: () => msg("agent.tool.resume_job.description"),
    confirmLabel: () => msg("agent.tool.resume_job.confirm"),
    severity: "warning",
    icon: Play,
  },
  job_start: {
    title: () => msg("agent.tool.job_start.title"),
    description: () => msg("agent.tool.job_start.description"),
    confirmLabel: () => msg("agent.tool.job_start.confirm"),
    severity: "warning",
    icon: Play,
  },
  restart_job_optimizations: {
    title: () => formatMsg("agent.tool.restart_job.title", { p1: TERMS.optimization }),
    description: () => msg("agent.tool.restart_job.description"),
    confirmLabel: () => msg("agent.tool.restart_job.confirm"),
    severity: "warning",
    icon: ArrowsClockwise,
  },
  submit_unified_run_optimize_post: {
    title: () => formatMsg("agent.tool.submit_blackbox.title", { p1: TERMS.optimization }),
    description: () => msg("agent.tool.submit_blackbox.description"),
    confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.8"),
    severity: "warning",
    icon: Play,
  },
  stage_sample_dataset_datasets_samples: {
    title: () => msg("agent.tool.stage_sample.title"),
    description: () => msg("agent.tool.stage_sample.description"),
    confirmLabel: () => msg("agent.tool.stage_sample.confirm"),
    severity: "info",
    icon: Database,
  },
  request_user_dataset_from_library: {
    title: () => msg("auto.features.agent.panel.components.librarydatasetcard.title"),
    description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.83"),
    confirmLabel: () => msg("auto.features.agent.panel.components.librarydatasetcard.pick"),
    severity: "info",
    icon: Books,
  },
  change_setting: {
    title: () => msg("agent.tool.change_setting.title"),
    description: () => msg("agent.tool.change_setting.description"),
    confirmLabel: () => msg("agent.tool.change_setting.confirm"),
    severity: "warning",
    icon: Gear,
  },
  // Asks in every trust mode, YOLO included (backend _ALWAYS_CONFIRM_TOOLS).
  change_protected_setting: {
    title: () => msg("agent.tool.change_protected_setting.title"),
    description: () => msg("agent.tool.change_protected_setting.description"),
    confirmLabel: () => msg("agent.tool.change_protected_setting.confirm"),
    severity: "destructive",
    icon: ShieldCheck,
  },
  // SecretRequestCard draws this one; the value never goes back to the agent (SKY-641).
  request_secret: {
    title: () => msg("agent.tool.request_secret.title"),
    description: () => msg("agent.tool.request_secret.description"),
    confirmLabel: () => msg("agent.tool.request_secret.confirm"),
    severity: "info",
    icon: Key,
  },
  // The setup agent's file tools ask only in Ask mode; they change the setup draft, never the repository.
  write_workspace_file: {
    title: () => msg("agent.tool.write_workspace_file.title"),
    description: () => msg("agent.tool.write_workspace_file.description"),
    confirmLabel: () => msg("agent.tool.workspace_file.confirm"),
    severity: "info",
    icon: Code,
  },
  edit_workspace_file: {
    title: () => msg("agent.tool.edit_workspace_file.title"),
    description: () => msg("agent.tool.edit_workspace_file.description"),
    confirmLabel: () => msg("agent.tool.workspace_file.confirm"),
    severity: "info",
    icon: PencilSimple,
  },
  // The setup screen moves ask only in Ask mode (SKY-755); they move the wizard, never start a run.
  continue_to_next_screen: {
    title: () => msg("agent.tool.continue_to_next_screen.title"),
    description: () => msg("agent.tool.continue_to_next_screen.description"),
    confirmLabel: () => msg("agent.tool.screen_move.confirm"),
    severity: "info",
    icon: FlowArrow,
  },
  go_back_to_screen: {
    title: () => msg("agent.tool.go_back_to_screen.title"),
    description: () => msg("agent.tool.go_back_to_screen.description"),
    confirmLabel: () => msg("agent.tool.screen_move.confirm"),
    severity: "info",
    icon: ClockCounterClockwise,
  },
};

// Read-only / lookup tools (no TOOL_META entry, no approval card) fall through
// here. The icon is the "done" glyph rendered by ``StatusGlyph`` in
// ``ToolCallRow``; ``running`` shows a pulse and ``error`` shows its own
// triangle, so the default must communicate "completed successfully" — a plain
// check, not a warning triangle which used to mis-render every finished
// read-only call as if it were a danger pill (see PER-?? screenshots).
const DEFAULT_META: ToolMetaDef = {
  title: () => msg("auto.features.agent.panel.lib.tool.meta.literal.51"),
  description: () => msg("auto.features.agent.panel.lib.tool.meta.literal.52"),
  confirmLabel: () => msg("auto.features.agent.panel.lib.tool.meta.literal.53"),
  severity: "warning",
  icon: Check,
};

// Tool row titles. Most are read-only lookup tools with no approval card, so
// they need no icon/severity/description. Keeps tool rows from falling back
// to an English-looking prettified snake_case (e.g. "list models for agent").
const TOOL_TITLES: Record<string, LocaleString> = {
  list_models_for_agent: () =>
    formatMsg("auto.features.agent.panel.lib.tool.meta.template.28", {
      p1: TERMS.modelPlural,
    }),
  get_registry_snapshot_registry_get: () =>
    msg("auto.features.agent.panel.lib.tool.meta.literal.73"),
  get_optimization_counts_optimizations_counts_get: () =>
    formatMsg("auto.features.agent.panel.lib.tool.meta.template.29", {
      p1: TERMS.optimizationPlural,
    }),
  get_job_summary_optimizations: () =>
    formatMsg("auto.features.agent.panel.lib.tool.meta.template.30", { p1: TERMS.optimization }),
  get_optimizer_stats_analytics_optimizers_get: () =>
    formatMsg("auto.features.agent.panel.lib.tool.meta.template.31", { p1: TERMS.optimizer }),
  get_model_stats_analytics_models_get: () =>
    formatMsg("auto.features.agent.panel.lib.tool.meta.template.31", { p1: TERMS.modelPlural }),
  list_sample_datasets_datasets_samples_get: () => msg("agent.tool.list_samples.title"),
  validate_datasets_validate_post: () => msg("agent.tool.validate_datasets.title"),
  web_search: () => msg("agent.tool.web_search.title"),
  search_docs: () => msg("agent.tool.search_docs.title"),
  fetch_url: () => msg("agent.tool.fetch_url.title"),
  // The hand-off tool is gone; this keeps its steps readable in old saved chats only.
  hand_off_to_coding_agent: () => msg("agent.tool.coding_agent.title"),
  read_repo_file: () => msg("agent.tool.read_repo_file.title"),
  list_repo_folder: () => msg("agent.tool.list_repo_folder.title"),
  write_workspace_file: () => msg("agent.tool.write_workspace_file.title"),
  edit_workspace_file: () => msg("agent.tool.edit_workspace_file.title"),
  crawl_site: () => msg("agent.tool.crawl_site.title"),
  blackbox_engines_blackbox_engines_get: () => msg("agent.tool.blackbox_engines.title"),
  optimizer_catalog_optimizers_get: () => msg("agent.tool.optimizers.title"),
  list_github_repositories_connectors_github_repos_get: () => msg("agent.tool.github_repos.title"),
  list_host_repositories_connectors: () => msg("agent.tool.host_repos.any_title"),
  request_user_dataset_datasets_request_upload_post: () =>
    msg("auto.features.agent.panel.lib.tool.meta.literal.76"),
  list_settings: () => msg("agent.tool.list_settings.title"),
  get_setting: () => msg("agent.tool.get_setting.title"),
  open_page: () => msg("agent.tool.open_page.title"),
  remember_for_later: () => msg("agent.note.title"),
  continue_to_next_screen: () => msg("agent.screen_nav.continued"),
  check_setup: () => msg("agent.tool.check_setup.title"),
  go_back_to_screen: () => msg("agent.screen_nav.back_running"),
  turn_check: () => msg("agent.turn_check.title"),
  search_repositories: () => msg("agent.tool.github.search_repositories.title"),
  search_code: () => msg("agent.tool.github.search_code.title"),
  search_commits: () => msg("agent.tool.github.search_commits.title"),
  get_file_contents: () => msg("agent.tool.github.get_file_contents.title"),
  list_branches: () => msg("agent.tool.github.list_branches.title"),
  list_commits: () => msg("agent.tool.github.list_commits.title"),
  get_commit: () => msg("agent.tool.github.get_commit.title"),
  list_tags: () => msg("agent.tool.github.list_tags.title"),
  get_tag: () => msg("agent.tool.github.get_tag.title"),
  list_releases: () => msg("agent.tool.github.list_releases.title"),
  get_latest_release: () => msg("agent.tool.github.get_latest_release.title"),
  get_release_by_tag: () => msg("agent.tool.github.get_release_by_tag.title"),
  get_tagging_guide_for_agent: () => msg("agent.tool.tagging_guide.get.title"),
  save_tagging_guide_for_agent: () => msg("agent.tool.tagging_guide.save.title"),
  send_feedback: () => msg("agent.tool.send_feedback.title"),
  job_stop: () => msg("agent.tool.job_stop.title"),
  job_list: () => msg("agent.tool.job_list.title"),
  job_output: () => msg("agent.tool.job_output.title"),
  job_message: () => msg("agent.tool.job_message.title"),
  artifact_job_notice: () => msg("artifacts.job.notice_title"),
};

// Icons for the tools that have only a title above, so every tool row and the
// "What I can do" list show a fitting glyph in place of the wrench fallback.
export const TOOL_ICONS: Record<string, Icon> = {
  list_models_for_agent: Cpu,
  get_registry_snapshot_registry_get: Stack,
  get_optimization_counts_optimizations_counts_get: Hash,
  get_job_summary_optimizations: FileText,
  get_optimizer_stats_analytics_optimizers_get: TrendUp,
  get_model_stats_analytics_models_get: Gauge,
  list_sample_datasets_datasets_samples_get: Package,
  validate_datasets_validate_post: SealCheck,
  web_search: Globe,
  search_docs: BookOpen,
  fetch_url: LinkSimple,
  // Only for old saved chats: the hand-off tool is gone.
  hand_off_to_coding_agent: Code,
  read_repo_file: FileCode,
  list_repo_folder: FolderOpen,
  write_workspace_file: Code,
  edit_workspace_file: PencilSimple,
  crawl_site: TreeStructure,
  blackbox_engines_blackbox_engines_get: Cube,
  optimizer_catalog_optimizers_get: Target,
  list_github_repositories_connectors_github_repos_get: GithubLogo,
  list_host_repositories_connectors: GitBranch,
  request_user_dataset_datasets_request_upload_post: UploadSimple,
  list_settings: ListBullets,
  get_setting: GearSix,
  open_page: ArrowSquareOut,
  remember_for_later: Feather,
  check_setup: SealCheck,
  ask_user: ChatCenteredDots,
  turn_check: Check,
  search_repositories: GithubLogo,
  search_code: FileMagnifyingGlass,
  search_commits: GitCommit,
  get_file_contents: FileCode,
  list_branches: GitBranch,
  list_commits: GitCommit,
  get_commit: GitCommit,
  list_tags: Tag,
  get_tag: Tag,
  list_releases: RocketLaunch,
  get_latest_release: RocketLaunch,
  get_release_by_tag: RocketLaunch,
  get_tagging_guide_for_agent: ListChecks,
  save_tagging_guide_for_agent: FloppyDisk,
  send_feedback: Megaphone,
  job_stop: Square,
  job_list: ListBullets,
  job_output: Scroll,
  job_message: ChatCenteredDots,
  artifact_job_notice: CheckCircle,
};

function prettifyToolName(tool: string): string {
  return tool
    .replace(/_(post|get|put|delete|patch)$/i, "")
    .replace(/_/g, " ")
    .trim();
}

/** Resolve a def's locale thunks into concrete strings for the active request. */
function resolveMeta(def: ToolMetaDef): ToolMeta {
  return {
    title: def.title(),
    description: def.description(),
    confirmLabel: def.confirmLabel(),
    severity: def.severity,
    icon: def.icon,
  };
}

// The artifact tools (SKY-1047) are matched by their operation id's start,
// as the route's full name is set by the backend.
const ARTIFACT_TOOL_RE = /^(create|rewrite|update)_artifact/;

/** Whether a tool writes an artifact, so its call shows the artifact card. */
export function isArtifactTool(tool: string): boolean {
  return ARTIFACT_TOOL_RE.test(tool);
}

function artifactToolTitle(tool: string): string | undefined {
  const verb = ARTIFACT_TOOL_RE.exec(tool)?.[1];
  if (verb === "create") return msg("artifacts.tool.create");
  if (verb === "rewrite") return msg("artifacts.tool.rewrite");
  if (verb === "update") return msg("artifacts.tool.update");
  return undefined;
}

export function getToolMeta(tool: string): ToolMeta {
  const def = TOOL_META[tool];
  if (def) return resolveMeta(def);
  // A read tool has no approval meta; keep its own icon so its running row
  // does not show the default check mark.
  const icon = TOOL_ICONS[tool] ?? (isArtifactTool(tool) ? FileText : DEFAULT_META.icon);
  return { ...resolveMeta(DEFAULT_META), icon };
}

// A row title in TOOL_TITLES wins over the approval title, so a screen move's
// row keeps its receipt wording ("Moved to the next screen").
export function getToolTitle(tool: string): string {
  return (
    TOOL_TITLES[tool]?.() ??
    TOOL_META[tool]?.title() ??
    artifactToolTitle(tool) ??
    prettifyToolName(tool)
  );
}
