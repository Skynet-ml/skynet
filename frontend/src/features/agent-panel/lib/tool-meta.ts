import {
  ArrowCounterClockwise,
  ArrowSquareOut,
  BookOpen,
  Books,
  Brain,
  ChartBar,
  ChatCenteredDots,
  Check,
  Clock,
  ClockCounterClockwise,
  Code,
  Copy,
  Cpu,
  Database,
  Engine,
  Eye,
  FadersHorizontal,
  Feather,
  FileCode,
  FileJs,
  FileMagnifyingGlass,
  FileText,
  FloppyDisk,
  FlowArrow,
  FolderOpen,
  Gear,
  GearSix,
  GitBranch,
  GitCommit,
  GithubLogo,
  Globe,
  Hash,
  type Icon,
  Info,
  Key,
  LinkSimple,
  ListBullets,
  ListChecks,
  MagicWand,
  MagnifyingGlass,
  Megaphone,
  Package,
  Palette,
  Pause,
  PencilSimple,
  Play,
  Plug,
  PushPin,
  AgentRobot,
  ChartLineUp,
  Repeat,
  RocketLaunch,
  Scroll,
  ShieldCheck,
  Square,
  Tag,
  TerminalWindow,
  Trash,
  TreeStructure,
  TrendUp,
  UploadSimple,
  Wallet,
  Wrench,
  ArrowLineRight,
  ArrowsOut,
  BracketsCurly,
  Cards,
  Compass,
  Crosshair,
  CursorText,
  Plus,
  Pulse,
  Stack,
  TreeView,
  X,
  ArrowBendDownRight,
  ArrowsDownUp,
  CopySimple,
  Desktop,
  HandPointing,
  Image,
  Keyboard,
  MagnifyingGlassPlus,
  SquaresFour,
  XCircle,
} from "@/shared/ui/icons";
import { HookIcon } from "@/shared/ui/hook-icon";
import { TERMS } from "@/shared/lib/terms";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import type { AgentToolCall } from "@/shared/ui/agent/types";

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
    icon: Check,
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
    icon: ArrowCounterClockwise,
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
    icon: GithubLogo,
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
  create_schedule: {
    title: () => msg("chat_schedule.tool.create"),
    description: () => msg("chat_schedule.tool.create_description"),
    confirmLabel: () => msg("chat_schedule.tool.create_confirm"),
    severity: "warning",
    icon: Repeat,
  },
  watch_pull_request: {
    title: () => msg("agent.follow_up.tool.watch"),
    description: () => msg("agent.follow_up.tool.watch_description"),
    confirmLabel: () => msg("agent.follow_up.tool.watch_confirm"),
    severity: "warning",
    icon: Eye,
  },
  update_schedule: {
    title: () => msg("chat_schedule.tool.update"),
    description: () => msg("chat_schedule.tool.update_description"),
    confirmLabel: () => msg("chat_schedule.tool.update_confirm"),
    severity: "warning",
    icon: Repeat,
  },
  run_schedule_now: {
    title: () => msg("agent.tool.run_schedule_now.title"),
    description: () => msg("agent.tool.run_schedule_now.description"),
    confirmLabel: () => msg("agent.tool.run_schedule_now.confirm"),
    severity: "warning",
    icon: Play,
  },
  start_chat: {
    title: () => msg("agent.tool.start_chat.title"),
    description: () => msg("agent.tool.start_chat.description"),
    confirmLabel: () => msg("agent.tool.start_chat.confirm"),
    severity: "warning",
    icon: Plus,
  },
  update_chat: {
    title: () => msg("agent.tool.update_chat.title"),
    description: () => msg("agent.tool.update_chat.description"),
    confirmLabel: () => msg("agent.tool.update_chat.confirm"),
    severity: "warning",
    icon: PencilSimple,
  },
  add_mcp_server: {
    title: () => msg("agent.tool.add_mcp_server.title"),
    description: () => msg("agent.tool.add_mcp_server.description"),
    confirmLabel: () => msg("agent.tool.add_mcp_server.confirm"),
    severity: "warning",
    icon: Plug,
  },
  resume_schedule: {
    title: () => msg("chat_schedule.tool.resume"),
    description: () => msg("chat_schedule.tool.update_description"),
    confirmLabel: () => msg("chat_schedule.resume"),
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
  launch_optimization: {
    title: () => msg("agent.tool.launch_optimization.title"),
    description: () => msg("agent.tool.launch_optimization.description"),
    confirmLabel: () => msg("agent.tool.launch_optimization.confirm"),
    severity: "warning",
    icon: ChartLineUp,
  },
  restart_job_optimizations: {
    title: () => formatMsg("agent.tool.restart_job.title", { p1: TERMS.optimization }),
    description: () => msg("agent.tool.restart_job.description"),
    confirmLabel: () => msg("agent.tool.restart_job.confirm"),
    severity: "warning",
    icon: ArrowCounterClockwise,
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
  set_app_theme: {
    title: () => msg("agent.tool.set_app_theme.title"),
    description: () => msg("agent.tool.set_app_theme.description"),
    confirmLabel: () => msg("agent.tool.set_app_theme.confirm"),
    severity: "info",
    icon: Palette,
  },
  write_mod: {
    title: () => msg("agent.tool.write_mod.title"),
    description: () => msg("agent.tool.write_mod.description"),
    confirmLabel: () => msg("agent.tool.write_mod.confirm"),
    severity: "info",
    icon: Palette,
  },
  set_mod_enabled: {
    title: () => msg("agent.tool.set_mod_enabled.title"),
    description: () => msg("agent.tool.set_mod_enabled.description"),
    confirmLabel: () => msg("agent.tool.set_mod_enabled.confirm"),
    severity: "info",
    icon: Palette,
  },
  delete_mod: {
    title: () => msg("agent.tool.delete_mod.title"),
    description: () => msg("agent.tool.delete_mod.description"),
    confirmLabel: () => msg("agent.tool.delete_mod.confirm"),
    severity: "destructive",
    icon: Trash,
  },
  // Asks in every chat mode, Full access included (backend _ALWAYS_CONFIRM_TOOLS).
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
  // Asks in every chat mode; its card shows the exact change.
  open_draft_pull_request: {
    title: () => msg("agent.tool.open_draft_pull_request.title"),
    description: () => msg("agent.tool.open_draft_pull_request.description"),
    confirmLabel: () => msg("agent.tool.open_draft_pull_request.confirm"),
    severity: "warning",
    icon: GitBranch,
  },
  // Asks in every chat mode; its card names the host and the environment.
  allow_network_host: {
    title: () => msg("agent.tool.allow_network_host.title"),
    description: () => msg("agent.tool.allow_network_host.description"),
    confirmLabel: () => msg("agent.tool.allow_network_host.confirm"),
    severity: "warning",
    icon: Globe,
  },
  // The MCP servers of the repository's .mcp.json run in the chat's sandbox.
  repository_mcp_tools: {
    title: () => msg("agent.tool.repository_mcp_tools.title"),
    description: () => msg("agent.tool.repository_mcp_tools.description"),
    confirmLabel: () => msg("agent.tool.repository_mcp_tools.confirm"),
    severity: "warning",
    icon: Plug,
  },
  repository_mcp_call: {
    title: () => msg("agent.tool.repository_mcp_call.title"),
    description: () => msg("agent.tool.repository_mcp_call.description"),
    confirmLabel: () => msg("agent.tool.repository_mcp_call.confirm"),
    severity: "warning",
    icon: Plug,
  },
  // FolderAccessCard draws this one; each folder asks on its own, so it has no chat rule.
  use_folder: {
    title: () => msg("agent.tool.use_folder.title"),
    description: () => msg("agent.tool.use_folder.description"),
    confirmLabel: () => msg("agent.tool.use_folder.confirm"),
    severity: "info",
    icon: FolderOpen,
  },
  // A Mac command's output goes straight to the saved secrets; the agent never sees it.
  save_secret_from_command: {
    title: () => msg("agent.tool.save_secret_from_command.title"),
    description: () => msg("agent.tool.save_secret_from_command.description"),
    confirmLabel: () => msg("agent.tool.save_secret_from_command.confirm"),
    severity: "info",
    icon: Key,
  },
  delete_saved_secret: {
    title: () => msg("agent.tool.delete_saved_secret.title"),
    description: () => msg("agent.tool.delete_saved_secret.description"),
    confirmLabel: () => msg("agent.tool.delete_saved_secret.confirm"),
    severity: "destructive",
    icon: Trash,
  },
  delete_artifact: {
    title: () => msg("agent.tool.delete_artifact.title"),
    description: () => msg("agent.tool.delete_artifact.description"),
    confirmLabel: () => msg("agent.tool.delete_artifact.confirm"),
    severity: "destructive",
    icon: Trash,
  },
  delete_artifacts: {
    title: () => msg("agent.tool.delete_artifacts.title"),
    description: () => msg("agent.tool.delete_artifacts.description"),
    confirmLabel: () => msg("agent.tool.delete_artifacts.confirm"),
    severity: "destructive",
    icon: Trash,
  },
  set_secret_hosts: {
    title: () => msg("agent.tool.set_secret_hosts.title"),
    description: () => msg("agent.tool.set_secret_hosts.description"),
    confirmLabel: () => msg("agent.tool.set_secret_hosts.confirm"),
    severity: "warning",
    icon: Globe,
  },
  // The setup agent's file tools ask only in Supervised mode; they change the setup draft, never the repository.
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
  // The setup screen moves ask only in Supervised mode (SKY-755); they move the wizard, never start a run.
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
  run_code: () => msg("agent.code_run.done"),
  stop_command: () => msg("agent.tool.stop_command.title"),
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
  list_scratch_files: () => msg("agent.tool.list_scratch_files.title"),
  read_scratch_file: () => msg("agent.tool.read_scratch_file.title"),
  write_scratch_file: () => msg("agent.tool.write_scratch_file.title"),
  edit_scratch_file: () => msg("agent.tool.edit_scratch_file.title"),
  set_environment: () => msg("agent.tool.set_environment.title"),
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
  open_tab: () => msg("agent.tool.open_tab.title"),
  terminal_run: () => msg("agent.tool.terminal_run.title"),
  terminal_write: () => msg("agent.tool.terminal_write.title"),
  terminal_read: () => msg("agent.tool.terminal_read.title"),
  terminal_stop: () => msg("agent.tool.terminal_stop.title"),
  // A start writes only a draft, so it asks nothing and has no approval card (SKY-1164).
  start_optimization: () => msg("agent.tool.start_optimization.title"),
  list_schedules: () => msg("chat_schedule.tool.list"),
  find_chats: () => msg("agent.tool.find_chats.title"),
  read_chat: () => msg("agent.tool.read_chat.title"),
  send_to_user: () => msg("agent.tool.send_to_user.title"),
  pause_schedule: () => msg("chat_schedule.tool.pause"),
  unwatch_pull_request: () => msg("agent.follow_up.tool.unwatch"),
  resume_schedule: () => msg("chat_schedule.tool.resume"),
  delete_schedule: () => msg("chat_schedule.tool.delete"),
  set_next_run: () => msg("chat_schedule.tool.next"),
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
  send_feedback: () => msg("agent.tool.send_feedback.title"),
  job_stop: () => msg("agent.tool.job_stop.title"),
  job_list: () => msg("agent.tool.job_list.title"),
  job_output: () => msg("agent.tool.job_output.title"),
  job_message: () => msg("agent.tool.job_message.title"),
  artifact_job_notice: () => msg("artifacts.job.notice_title"),
  // The agent's to-do list; its card shows the list, this row marks each update.
  TodoWrite: () => msg("agent.tool.todo_write.title"),
  // Claude Code's own task list, one call for each step.
  TaskCreate: () => msg("agent.tool.task_create.title"),
  TaskUpdate: () => msg("agent.tool.task_update.title"),
  TaskList: () => msg("agent.tool.task_list.title"),
  TaskGet: () => msg("agent.tool.task_get.title"),
  push_pull_request_fix: () => msg("agent.tool.push_pull_request_fix.title"),
  // The Mac app's built-in browser (browser_tools.py).
  navigate: () => msg("agent.tool.browser.navigate.title"),
  read_page: () => msg("agent.tool.browser.read_page.title"),
  find: () => msg("agent.tool.browser.find.title"),
  get_page_text: () => msg("agent.tool.browser.get_page_text.title"),
  form_input: () => msg("agent.tool.browser.form_input.title"),
  computer: () => msg("agent.tool.browser.computer.title"),
  javascript_tool: () => msg("agent.tool.browser.javascript_tool.title"),
  read_console_messages: () => msg("agent.tool.browser.read_console_messages.title"),
  read_network_requests: () => msg("agent.tool.browser.read_network_requests.title"),
  resize_window: () => msg("agent.tool.browser.resize_window.title"),
  browser_batch: () => msg("agent.tool.browser.browser_batch.title"),
  tabs_context: () => msg("agent.tool.browser.tabs_context.title"),
  tabs_create: () => msg("agent.tool.browser.tabs_create.title"),
  tabs_select: () => msg("agent.tool.browser.tabs_select.title"),
  tabs_close: () => msg("agent.tool.browser.tabs_close.title"),
  // computer use (computer_tools.py)
  request_access: () => msg("agent.tool.computer.request_access.title"),
  list_apps: () => msg("agent.tool.computer.list_apps.title"),
  list_granted_applications: () => msg("agent.tool.computer.list_granted_applications.title"),
  open_application: () => msg("agent.tool.computer.open_application.title"),
  app_screenshot: () => msg("agent.tool.computer.app_screenshot.title"),
  app_click: () => msg("agent.tool.computer.app_click.title"),
  app_type: () => msg("agent.tool.computer.app_type.title"),
  app_key: () => msg("agent.tool.computer.app_key.title"),
  app_scroll: () => msg("agent.tool.computer.app_scroll.title"),
  app_drag: () => msg("agent.tool.computer.app_drag.title"),
  app_zoom: () => msg("agent.tool.computer.app_zoom.title"),
  app_menu: () => msg("agent.tool.computer.app_menu.title"),
  app_ax_find: () => msg("agent.tool.computer.app_ax_find.title"),
  app_list_windows: () => msg("agent.tool.computer.app_list_windows.title"),
  app_batch: () => msg("agent.tool.computer.app_batch.title"),
  app_release: () => msg("agent.tool.computer.app_release.title"),
  request_full_control: () => msg("agent.tool.computer.request_full_control.title"),
  release_full_control: () => msg("agent.tool.computer.release_full_control.title"),
  screenshot: () => msg("agent.tool.computer.screenshot.title"),
  left_click: () => msg("agent.tool.computer.left_click.title"),
  type: () => msg("agent.tool.computer.type.title"),
  key: () => msg("agent.tool.computer.key.title"),
  scroll: () => msg("agent.tool.computer.scroll.title"),
  left_click_drag: () => msg("agent.tool.computer.left_click_drag.title"),
  read_clipboard: () => msg("agent.tool.computer.read_clipboard.title"),
  write_clipboard: () => msg("agent.tool.computer.write_clipboard.title"),
};

// Icons for the tools that have only a title above, so every tool row and the
// "What I can do" list show a fitting glyph in place of the wrench fallback.
export const TOOL_ICONS: Record<string, Icon> = {
  share_plan: ListChecks,
  tool_search: MagnifyingGlass,
  call_tool: Wrench,
  write_stdin: TerminalWindow,
  subagent_tasks: AgentRobot,
  skynet_subagent: AgentRobot,
  list_models_for_agent: Cpu,
  get_registry_snapshot_registry_get: Package,
  get_optimization_counts_optimizations_counts_get: Hash,
  get_job_summary_optimizations: FileText,
  get_optimizer_stats_analytics_optimizers_get: TrendUp,
  get_model_stats_analytics_models_get: ChartBar,
  list_sample_datasets_datasets_samples_get: Package,
  validate_datasets_validate_post: Check,
  web_search: Globe,
  search_docs: BookOpen,
  fetch_url: LinkSimple,
  // Only for old saved chats: the hand-off tool is gone.
  hand_off_to_coding_agent: Code,
  read_repo_file: FileCode,
  list_repo_folder: FolderOpen,
  list_scratch_files: FolderOpen,
  read_scratch_file: FileCode,
  write_scratch_file: Code,
  edit_scratch_file: PencilSimple,
  set_environment: FolderOpen,
  write_workspace_file: Code,
  edit_workspace_file: PencilSimple,
  crawl_site: TreeStructure,
  blackbox_engines_blackbox_engines_get: Engine,
  optimizer_catalog_optimizers_get: Engine,
  list_github_repositories_connectors_github_repos_get: GithubLogo,
  list_host_repositories_connectors: GitBranch,
  request_user_dataset_datasets_request_upload_post: UploadSimple,
  list_settings: ListBullets,
  list_schedules: ListBullets,
  find_chats: MagnifyingGlass,
  read_chat: ChatCenteredDots,
  send_to_user: ChatCenteredDots,
  pause_schedule: Pause,
  unwatch_pull_request: Eye,
  resume_schedule: Play,
  delete_schedule: Trash,
  set_next_run: Clock,
  get_setting: GearSix,
  open_page: ArrowSquareOut,
  open_tab: ArrowSquareOut,
  terminal_run: TerminalWindow,
  terminal_write: TerminalWindow,
  terminal_read: TerminalWindow,
  terminal_stop: TerminalWindow,
  start_optimization: FlowArrow,
  remember_for_later: Feather,
  check_setup: Check,
  ask_user: ChatCenteredDots,
  turn_check: HookIcon,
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
  send_feedback: Megaphone,
  job_stop: Square,
  job_list: ListBullets,
  job_output: Scroll,
  job_message: ChatCenteredDots,
  artifact_job_notice: Check,
  TodoWrite: ListChecks,
  TaskCreate: ListChecks,
  TaskUpdate: ListChecks,
  TaskList: ListChecks,
  TaskGet: ListChecks,
  navigate: Compass,
  read_page: TreeView,
  find: MagnifyingGlass,
  get_page_text: FileText,
  form_input: CursorText,
  computer: Crosshair,
  javascript_tool: BracketsCurly,
  run_code: FileJs,
  read_console_messages: TerminalWindow,
  read_network_requests: Pulse,
  resize_window: ArrowsOut,
  browser_batch: Stack,
  tabs_context: Cards,
  tabs_create: Plus,
  tabs_select: ArrowLineRight,
  tabs_close: X,
  // computer use (computer_tools.py)
  request_access: ShieldCheck,
  list_apps: SquaresFour,
  list_granted_applications: SquaresFour,
  open_application: ArrowSquareOut,
  app_screenshot: Image,
  app_click: HandPointing,
  app_type: CursorText,
  app_key: Keyboard,
  app_scroll: ArrowsDownUp,
  app_drag: ArrowBendDownRight,
  app_zoom: MagnifyingGlassPlus,
  app_menu: ListBullets,
  app_ax_find: MagnifyingGlass,
  app_list_windows: Cards,
  app_batch: Stack,
  app_release: XCircle,
  request_full_control: Desktop,
  release_full_control: XCircle,
  screenshot: Image,
  left_click: HandPointing,
  type: CursorText,
  key: Keyboard,
  scroll: ArrowsDownUp,
  left_click_drag: ArrowBendDownRight,
  read_clipboard: CopySimple,
  write_clipboard: CopySimple,
};

function prettifyToolName(tool: string): string {
  // Claude Code names its tools in one word: "ScheduleWakeup" reads "Schedule wakeup".
  if (/^[A-Z][a-z]+([A-Z][a-z]+)*$/.test(tool)) {
    return tool.replace(/(?<=[a-z])[A-Z]/g, (c) => ` ${c.toLowerCase()}`);
  }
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

// The local CLIs' own tools (SKY-1293): Claude Code, Codex, OpenCode,
// Kiro, Copilot, and the ACP tool kinds that Antigravity and the
// other ACP agents send. Keys are lower case, as the CLIs differ in
// case ("Bash", "bash"). A Skynet tool of the same name keeps its own entry.
interface NativeTool {
  verb?: Exclude<keyof typeof VERB_KEYS, "code">;
  title?: MessageKey;
  icon: Icon;
}

const run = (): NativeTool => ({ verb: "run", icon: TerminalWindow });
const read = (): NativeTool => ({ verb: "read", icon: FileCode });
const edit = (): NativeTool => ({ verb: "edit", icon: PencilSimple });
const search = (): NativeTool => ({ verb: "search", icon: MagnifyingGlass });
const list = (): NativeTool => ({ verb: "list", icon: FolderOpen });
const results = (): NativeTool => ({ title: "agent.tool.agent_results.title", icon: AgentRobot });
const message = (): NativeTool => ({ title: "agent.tool.send_message.title", icon: ChatCenteredDots });
const question = (): NativeTool => ({ title: "agent.tools.label.ask_user", icon: ChatCenteredDots });
const plan = (): NativeTool => ({ icon: ListChecks });
const timer = (): NativeTool => ({ icon: ClockCounterClockwise });
const web = (): NativeTool => ({ verb: "web", icon: Globe });

const NATIVE_TOOLS: Record<string, NativeTool> = {
  // Images.
  imagegeneration: { verb: "image", icon: Image },
  imageview: { verb: "read", icon: Image },
  // Commands.
  bash: run(),
  bashoutput: run(),
  killshell: run(),
  shell: run(),
  local_shell: run(),
  shell_command: run(),
  exec_command: run(),
  stop_command: { icon: TerminalWindow },
  run_shell_command: run(),
  execute: run(),
  execute_bash: run(),
  // File reads.
  read: read(),
  read_file: read(),
  read_many_files: read(),
  notebookread: read(),
  view: read(),
  view_image: read(),
  fs_read: read(),
  // File changes.
  write: edit(),
  edit: edit(),
  multiedit: edit(),
  notebookedit: edit(),
  apply_patch: edit(),
  patch: edit(),
  write_file: edit(),
  edit_file: edit(),
  replace: edit(),
  create: edit(),
  str_replace_editor: edit(),
  str_replace_based_edit_tool: edit(),
  fs_write: edit(),
  move: edit(),
  delete: { verb: "edit", icon: Trash },
  // Searches and listings.
  glob: search(),
  grep: search(),
  search: search(),
  search_file_content: search(),
  codebase_search: search(),
  grep_search: search(),
  file_search: search(),
  ls: list(),
  list: list(),
  list_directory: list(),
  list_dir: list(),
  // The web.
  fetch: web(),
  webfetch: web(),
  web_fetch: web(),
  websearch: web(),
  web_search: web(),
  google_web_search: web(),
  // Codex's item types, as the backend names them (codex.py).
  commandexecution: run(),
  filechange: edit(),
  subagent: { icon: AgentRobot },
  // Steps with no verb keep their own name and get an icon.
  todowrite: { icon: ListChecks },
  todoread: { icon: ListChecks },
  write_todos: { icon: ListChecks },
  update_plan: { icon: ListChecks },
  task: { icon: AgentRobot },
  agent: { icon: AgentRobot },
  think: { icon: Brain },
  save_memory: { icon: Brain },
  // Claude Code's and Codex's tools for agents, questions, plans and schedules.
  taskoutput: { title: "agent.tool.task_result.title", icon: Scroll },
  agentoutput: results(),
  agentoutputtool: results(),
  wait_agent: results(),
  wait_agents: results(),
  wait_for_agent: results(),
  wait_for_agents: results(),
  get_agent_result: results(),
  get_subagent_result: results(),
  read_agent: results(),
  spawn_subagent: { icon: AgentRobot },
  spawn_agent: { icon: AgentRobot },
  listagents: { icon: AgentRobot },
  sendmessage: message(),
  send_message: message(),
  send_input: message(),
  askuserquestion: question(),
  request_user_input: question(),
  taskcreate: plan(),
  taskget: plan(),
  tasklist: plan(),
  taskupdate: plan(),
  enterplanmode: plan(),
  exitplanmode: plan(),
  taskstop: { icon: Square },
  toolsearch: search(),
  skill: { icon: BookOpen },
  monitor: { icon: Pulse },
  schedulewakeup: timer(),
  croncreate: timer(),
  crondelete: timer(),
  cronlist: timer(),
  enterworktree: { icon: GitBranch },
  exitworktree: { icon: GitBranch },
};

// T3 Code's icon for each canonical item kind a local CLI's call carries. An
// "other" call keeps its tool's own icon (a to-do list, a thought), else T3's wrench.
const KIND_ICONS: Record<string, Icon> = {
  command: TerminalWindow,
  file_change: PencilSimple,
  file_read: Eye,
  web_search: Globe,
  mcp_tool: Plug,
  subagent: AgentRobot,
  image_generation: Image,
};

/** The icon for a local CLI call's item kind; undefined for any other call. */
export function kindIcon(kind: unknown, tool = ""): Icon | undefined {
  if (kind === "other") return nativeTool(tool)?.icon ?? Wrench;
  return typeof kind === "string" && Object.hasOwn(KIND_ICONS, kind) ? KIND_ICONS[kind] : undefined;
}

// An MCP tool reaches a CLI as `mcp__<server>__<tool>`.
const MCP_PREFIX_RE = /^mcp__.+?__/;

/** The CLI tool a name stands for, with an MCP server prefix removed. */
function nativeTool(tool: string): NativeTool | undefined {
  const name = tool.replace(MCP_PREFIX_RE, "").toLowerCase();
  return Object.hasOwn(NATIVE_TOOLS, name) ? NATIVE_TOOLS[name] : undefined;
}

/** The verb of a local CLI's own tool ("Bash" runs); undefined for any other tool. */
export function nativeToolVerb(tool: string): NativeTool["verb"] {
  return nativeTool(tool)?.verb;
}

/** Whether the call makes an image that the chat shows below its line. */
export function isImageGeneration({ tool, payload }: Pick<AgentToolCall, "tool" | "payload">): boolean {
  return payload?.kind === "image_generation" || nativeToolVerb(tool) === "image";
}

/** Where the making of a call's image stands. A call that ended with no image did not make one. */
export function imageCreationState({
  status,
  payload,
}: Pick<AgentToolCall, "status" | "payload">): "creating" | "done" | "failed" | "cancelled" {
  if (status === "running") return "creating";
  if (payload?.stopped === true) return "cancelled";
  return status === "done" && Array.isArray(payload?.media) ? "done" : "failed";
}

export function getToolMeta(tool: string): ToolMeta {
  const def = TOOL_META[tool];
  if (def) return resolveMeta(def);
  // A read tool has no approval meta; keep its own icon so its running row
  // does not show the default check mark.
  const icon =
    TOOL_ICONS[tool] ??
    (isArtifactTool(tool) ? FileText : undefined) ??
    nativeTool(tool)?.icon ??
    (MCP_PREFIX_RE.test(tool) ? Plug : DEFAULT_META.icon);
  // A tool with a row title keeps it on its approval card instead of the generic "Tool action".
  const title = TOOL_TITLES[tool];
  return { ...resolveMeta(DEFAULT_META), icon, ...(title ? { title: title() } : {}) };
}

/** The title of a tool's approval card. A tool with no title of its own shows its exact name. */
export function getApprovalTitle(tool: string): string {
  // A script did not run yet, so its row's "Ran code" is wrong here.
  if (tool === "run_code") return msg("agent.code_run.title");
  if (tool === "exec_command") return msg("agent.approval.kind.command");
  return TOOL_META[tool]?.title() ?? TOOL_TITLES[tool]?.() ?? tool;
}

// A row title in TOOL_TITLES wins over the approval title, so a screen move's
// row keeps its receipt wording ("Moved to the next screen").
export function getToolTitle(tool: string): string {
  const native = nativeTool(tool)?.title;
  return (
    TOOL_TITLES[tool]?.() ??
    TOOL_META[tool]?.title() ??
    artifactToolTitle(tool) ??
    (native && msg(native)) ??
    prettifyToolName(withoutRepeatedServer(tool.replace(MCP_PREFIX_RE, "")))
  );
}

// A hosted connector tool is `<connection>__<tool>`. When the tool's own name
// already starts with the connection ("tavily__tavily_search"), the row would
// say the server twice, so the prefix goes.
function withoutRepeatedServer(tool: string): string {
  const cut = tool.indexOf("__");
  if (cut <= 0) return tool;
  const rest = tool.slice(cut + 2);
  return rest.startsWith(`${tool.slice(0, cut)}_`) ? rest : tool;
}

// In code marks these name a field, a command or a keyword far more often than a tool.
const CODE_WORDS = new Set(["create", "delete", "find", "key", "list", "move", "replace", "type", "view"]);

// Their row title says that the step is over ("Updated to-do list"), so text uses the plain name.
const RECEIPT_TOOLS = new Set(["TodoWrite", "remember_for_later"]);

/**
 * How a tool shows where the agent's text names it.
 *
 * Args:
 *   name: One word of the text.
 *   marked: The text has it as inline code.
 *   known: The tools the agents have: each name the text can use, with the tool's full name.
 *
 * Returns:
 *   The tool's icon and title; null when the word is no exact tool name, or
 *   an ordinary word ("search") that the text does not mark as code.
 */
export function toolInText(
  name: string,
  marked: boolean,
  known: ReadonlyMap<string, string>,
): { title: string; icon: Icon } | null {
  const tool = known.get(name)?.replace(/^mcp__skynet__/, "");
  if (!tool) return null;
  if (marked ? CODE_WORDS.has(name) : !/[_-]|[a-z][A-Z]/.test(name)) return null;
  const title =
    tool === "run_code"
      ? getApprovalTitle(tool)
      : RECEIPT_TOOLS.has(tool)
        ? prettifyToolName(tool)
        : (TOOL_META[tool]?.title() ?? getToolTitle(tool));
  const { icon } = getToolMeta(tool);
  // The default check mark would read as "done" in a sentence.
  return { title: title.charAt(0).toUpperCase() + title.slice(1), icon: icon === DEFAULT_META.icon ? Wrench : icon };
}

// Codex names a known step by what it does, in the running form while the
// step runs and the done form after ("Reading" / "Read src/app.ts"). A tool
// with no verb here keeps its own title.
const VERB_KEYS = {
  read: ["agent_run.transcript.verb.reading", "agent_run.transcript.verb.read"],
  list: ["agent.tool.verb.list.running", "agent.tool.verb.list.done"],
  search: ["agent.tool.verb.search.running", "agent.tool.verb.search.done"],
  web: ["agent.tool.verb.web.running", "agent.tool.verb.web.done"],
  edit: ["agent_run.transcript.verb.editing", "agent_run.transcript.verb.edited"],
  run: ["agent_run.transcript.verb.running", "agent_run.transcript.verb.ran"],
  code: ["agent.code_run.running", "agent.code_run.done"],
  image: ["agent.tool.verb.image.running", "agent.tool.verb.image.done"],
} as const;

const TOOL_VERBS: Record<string, keyof typeof VERB_KEYS> = {
  read_repo_file: "read",
  get_file_contents: "read",
  fetch_url: "read",
  crawl_site: "read",
  list_repo_folder: "list",
  list_scratch_files: "list",
  read_scratch_file: "read",
  write_scratch_file: "edit",
  edit_scratch_file: "edit",
  search_code: "search",
  search_repositories: "search",
  search_commits: "search",
  search_docs: "search",
  web_search: "web",
  edit_workspace_file: "edit",
  write_workspace_file: "edit",
  exec_command: "run",
  run_code: "code",
};

/** The step's label: its verb for a known tool, in the running or done form, else its title. */
export function getToolLabel(tool: string, status: "running" | "done" | "error"): string {
  const verb = TOOL_VERBS[tool] ?? (TOOL_META[tool] || TOOL_TITLES[tool] ? undefined : nativeTool(tool)?.verb);
  if (!verb) return getToolTitle(tool);
  const [running, done] = VERB_KEYS[verb];
  return msg(status === "running" ? running : done);
}

/**
 * The step's label for one call: "Auto-review denied" once the auto-review
 * stopped it (SKY-706), "Declined" once the user declined it, "Awaiting approval" while it waits for the user, as
 * Codex labels such a step, else its verb or title.
 */
export function getCallLabel(
  call: Pick<AgentToolCall, "tool" | "status" | "payload" | "autoReviewDenied" | "userDeclined">,
  awaitingApproval = false,
): string {
  if (call.autoReviewDenied) return msg("agent.approval.auto_review_denied");
  if (call.userDeclined) return msg("agent.tool.declined");
  if (awaitingApproval) return msg("agent.tool.awaiting_approval");
  if (isImageGeneration(call)) {
    const state = imageCreationState(call);
    if (state === "creating") return msg("agent.tool.verb.image.running");
    // "Created an image" next to a failure mark would say that there is an image.
    return msg(state === "done" ? "agent.tool.verb.image.done" : "agent.tool.verb.image.failed");
  }
  return getToolLabel(call.tool, call.status);
}

/** A step's whole line, label then target, as a live group header shows "Running npm test". */
export function toolStepLabel(
  call: Pick<AgentToolCall, "tool" | "status" | "payload" | "autoReviewDenied" | "userDeclined">,
  summary?: string | null,
): string {
  const label = getCallLabel(call);
  return summary ? `${label} ${summary}` : label;
}
