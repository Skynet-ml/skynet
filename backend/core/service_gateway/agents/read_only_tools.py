"""Name the agent tools whose calls may run at the same time, because they only read.

A tool belongs here only when a call changes nothing, asks the user nothing,
and needs no approval in any chat mode. Connector tools are not in the list: a
third party's read-only hint is not proof. The two repository-host listings are
not in it either, because a parallel refresh can spend a one-time host token.
"""

from __future__ import annotations

from .github_mcp import READ_TOOLS

READ_ONLY_TOOLS = READ_TOOLS | frozenset(
    {
        "blackbox_engines_blackbox_engines_get",
        "get_analytics_summary_analytics_summary_get",
        "get_artifact",
        "get_job_logs_optimizations",
        "get_job_summary_optimizations",
        "get_model_stats_analytics_models_get",
        "get_optimization_counts_optimizations_counts_get",
        "get_optimizer_stats_analytics_optimizers_get",
        "get_registry_snapshot_registry_get",
        "get_setting",
        "get_wallet_for_agent",
        "job_list",
        "job_output",
        "list_artifacts",
        "list_datasets_for_agent",
        "list_jobs_optimizations_get",
        "list_mods",
        "list_models_for_agent",
        "list_repo_folder",
        "list_sample_datasets_datasets_samples_get",
        "list_saved_secrets",
        "list_scratch_files",
        "list_settings",
        "optimizer_catalog_optimizers_get",
        "public_search_dashboard_search_post",
        "read_repo_file",
        "read_scratch_file",
        "search_docs",
        "terminal_read",
        "ui_library_list",
    }
)
