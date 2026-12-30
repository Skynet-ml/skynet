"""FastAPI application factory for the backend API.

This module now contains *only* the app-lifecycle concerns:

* DI wiring (``ServiceRegistry`` + ``job_store``)
* Background worker lifespan + SIGTERM handling
* CORS middleware + cache headers
* Consistent JSON error response shape
* Two "infra" endpoints that reference the worker directly: ``/health``
  and ``/queue``
* Scalar API reference mounted at ``/scalar`` with bundled static assets

Every other route has been extracted into ``backend/core/api/routers/``
and wired up via ``app.include_router``. See ``AGENTS.md`` for the
extraction rules.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import gc
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from copy import deepcopy
from functools import partial
from pathlib import Path
from types import FrameType
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg2 import errors as pg_errors
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware, GZipResponder
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

try:
    from scalar_fastapi import AgentScalarConfig, DocumentDownloadType, get_scalar_api_reference
except ImportError:  # Optional dep: tests/CI can run without the Scalar docs UI installed.
    AgentScalarConfig = None  # type: ignore[assignment, misc]
    DocumentDownloadType = None  # type: ignore[assignment, misc]
    get_scalar_api_reference = None  # type: ignore[assignment]

from ..async_tasks import closing_tasks
from ..billing import (
    StripeBillingService,
    start_issuing_funding_sweeper,
    start_openrouter_float_sweeper,
    warn_if_local_key_uncapped,
)
from ..billing.data_policy import configure_data_policy
from ..billing.mcp_oauth_client import configure_mcp_connections
from ..brand import APP_NAME
from ..config import LOCAL_MODE_LOOPBACK_HOSTS, settings
from ..connectors.registry import oauth_config_problems
from ..error_reporting import capture_exception
from ..exceptions import AppError
from ..i18n_en import t_en
from ..local import app_terminal, cli_update, login_env
from ..local.chat_providers import kept_clis
from ..local.chat_secrets import get_chat_secrets
from ..local.cli_auto_update import CliAutoUpdater
from ..local.cli_probe import probe_env
from ..local.skills_sync import SkillsSyncTimer
from ..local.storage_cleanup import StorageCleanupTimer
from ..local.t3.engine import get_engine as get_chat_engine
from ..models import HEALTH_STATUS_OK, HealthResponse, QueueStatusResponse
from ..notifications import configure_notification_preferences, start_notification_hold_sweeper
from ..registry import ServiceRegistry
from ..service_gateway.agents.attachment_sandbox import close_all_chat_boxes
from ..service_gateway.agents.background_calls import clear_crash_records
from ..service_gateway.agents.chat_stop import allow_detached_turns, end_detached_turns, lose_turns
from ..service_gateway.agents.command_groups import sweep_crashed
from ..service_gateway.agents.folder_workspace import sweep_stale_copies
from ..service_gateway.agents.local_command_runner import allow_commands, quit_commands
from ..service_gateway.agents.tokenizer_job import start_tokenizer_job
from ..service_gateway.agents.vendor_count_store import configure_vendor_counts
from ..service_gateway.embedding_pipeline import (
    backfill_missing_conversation_embeddings,
    purge_orphan_conversation_embeddings,
    purge_orphan_embeddings,
    start_embedding_index_sweeper,
)
from ..service_gateway.language_models import (
    install_openrouter_provider_patch,
    install_openrouter_served_model_patch,
)
from ..service_gateway.service_builder import wire_registry_aliases
from ..storage import get_job_store
from ..storage.tree_compactor import start_tree_compactor
from ..worker.chat_restart import RestartContinuer
from ..worker.chat_schedule_runner import ChatScheduleRunner
from ..worker.continuous import start_continuous_sweeper
from ..worker.engine import BackgroundWorker, get_worker
from ..worker.pull_request_follow_up import PullRequestFollowUpRunner
from .account_export_job import stop_exports
from .auth import refuse_phone_off_list
from .cli_mcp import mount_cli_mcp
from .cli_mcp_tunnel import mount_tunnel
from .directory_client import build_directory_client
from .errors import DomainError
from .mcp_mount import mount_mcp_on_app
from .mcp_relay import mount_relay, relay_enabled
from .model_catalog import prewarm_catalog
from .observability import (
    STARTUP_WORK_LOCK_KEY,
    advisory_lock,
    get_request_id,
    install_metrics,
    install_request_id_middleware,
    start_event_loop_lag_monitor,
    start_orphan_recovery_sweeper,
    start_queue_metrics_refresher,
    start_staged_dataset_sweeper,
    start_stale_conversation_sweeper,
)
from .remote_mcp import mount_remote_mcp
from .remote_mcp_repo import drain_judge_scores, register_repo_tools
from .remote_mcp_routes import register_route_tools
from .routers.account_data import create_account_data_router
from .routers.account_security import create_account_security_router
from .routers.accounts import create_accounts_router
from .routers.admin import create_admin_router
from .routers.admin_dashboard import create_admin_dashboard_router
from .routers.agent_history import create_agent_history_router
from .routers.agent_ide_completion import create_agent_ide_completion_router
from .routers.agent_instructions import create_agent_instructions_router
from .routers.agent_settings import create_agent_settings_router
from .routers.agent_tabs import create_agent_tabs_router
from .routers.analytics import create_analytics_router
from .routers.api_tokens import create_api_tokens_router
from .routers.app_theme import create_app_theme_router
from .routers.artifact_bridge import create_artifact_bridge_router
from .routers.artifact_jobs import create_artifact_jobs_router
from .routers.artifact_library import create_artifact_library_router
from .routers.artifact_library_share import create_artifact_library_share_router
from .routers.artifact_runtime import FramePreflightMiddleware, create_artifact_runtime_router
from .routers.artifacts import create_artifacts_router
from .routers.billing import create_billing_router
from .routers.chat_changes import create_chat_changes_router
from .routers.chat_environments import create_chat_environments_router
from .routers.chat_media import create_chat_media_router
from .routers.chat_pull_requests import create_chat_pull_requests_router
from .routers.chat_rewind import create_chat_rewind_router
from .routers.chat_row_actions import create_chat_row_actions_router
from .routers.chat_schedules import create_chat_schedules_router
from .routers.chat_share import create_chat_share_router
from .routers.code_validation import create_code_validation_router
from .routers.connectors import create_connectors_router
from .routers.continuous import create_continuous_router
from .routers.dashboard import create_dashboard_router
from .routers.dataset_library import create_dataset_library_router
from .routers.dataset_share import create_dataset_share_router
from .routers.datasets import create_datasets_router
from .routers.desktop_link import create_desktop_link_router
from .routers.desktop_updates import create_desktop_updates_router
from .routers.docs_agent import create_docs_agent_router
from .routers.execution_budgets import create_execution_budgets_router
from .routers.execution_runtimes import create_execution_runtimes_router
from .routers.experience import create_experience_router
from .routers.generalist_agent import create_generalist_agent_router, finish_end_saves
from .routers.hardening import create_hardening_router
from .routers.local_accounts import create_local_accounts_router
from .routers.local_activity import create_local_activity_router
from .routers.local_chat_secrets import create_local_chat_secrets_router
from .routers.local_cli_mcp import create_local_cli_mcp_router
from .routers.local_cli_usage import create_local_cli_usage_router
from .routers.local_dictation import create_local_dictation_router
from .routers.local_engine import create_local_engine_router
from .routers.local_host_status import create_local_host_status_router
from .routers.local_hosted_link import create_local_hosted_link_router
from .routers.local_hosted_proxy import create_local_hosted_proxy_router
from .routers.local_mcp import create_local_mcp_router
from .routers.local_notifications import create_local_notifications_router
from .routers.local_pasted_secrets import create_local_pasted_secrets_router
from .routers.local_project_actions import create_local_project_actions_router
from .routers.local_runtime import create_local_runtime_router
from .routers.local_session_import import create_local_session_import_router
from .routers.local_terminal import create_local_terminal_router
from .routers.local_upkeep import create_local_upkeep_router
from .routers.local_workspace import create_local_workspace_router
from .routers.local_worktrees import create_local_worktrees_router
from .routers.managed_inference import create_managed_inference_router
from .routers.mcp_connections import create_mcp_connections_router
from .routers.mcp_oauth import create_mcp_oauth_router
from .routers.mcp_probe import create_mcp_probe_router
from .routers.mcp_proxy import create_mcp_proxy_router
from .routers.model_privacy import create_model_privacy_router
from .routers.models import create_models_router
from .routers.mods import create_mods_router
from .routers.notification_preferences import create_notification_preferences_router
from .routers.notifications import create_notifications_router
from .routers.optimizations import create_optimizations_router
from .routers.optimizations_meta import create_optimizations_meta_router
from .routers.registry import create_registry_router
from .routers.remote_control import create_remote_control_router
from .routers.saved_secrets import create_saved_secrets_router
from .routers.scorer_dependencies import create_scorer_dependencies_router
from .routers.setup_billing import create_setup_billing_router
from .routers.setup_draft import create_setup_draft_router
from .routers.share import create_share_router
from .routers.shared_with_me import create_shared_with_me_router
from .routers.skills import create_skills_router
from .routers.submissions import create_submissions_router
from .routers.telemetry import create_telemetry_router
from .routers.transcription import close_http_client as close_transcription_http_client
from .routers.transcription import create_transcription_router
from .routers.turn_events import create_turn_events_router
from .routers.usage import create_usage_router
from .routers.user_preferences import create_user_preferences_router
from .routers.wizard import create_wizard_router
from .routers.wizard_preflight import create_wizard_preflight_router
from .routers.workflows import create_workflows_router
from .setup_draft_request import create_setup_draft_submit_router

logger = logging.getLogger(__name__)

_SCALAR_STATIC_DIR = Path(__file__).parent / "static" / "scalar"

# Allowlist of routes shown in the *public* Scalar API reference. Every
# route is still live and still appears in /openapi.json — the filter is
# applied only to the copy served at /openapi.public.json, which is what
# Scalar fetches. The cut is aimed at developers integrating with Skynet:
# discover the available optimizers/modules/models, submit a job, poll
# status, fetch the artifact. Anything not on this list is
# treated as internal (dashboard plumbing, SSE streams, analytics
# aggregations, per-pair readers, admin tooling) and auto-hidden from the
# docs without any further action.
_SCALAR_PUBLIC_PATHS = frozenset(
    {
        # Service health
        "/health",
        "/queue",
        # Discover valid optimizers, modules, and models for a submission
        "/registry",
        "/models",
        "/optimizers",
        "/blackbox/engines",
        # Submit work
        "/optimize",
        "/blackbox/run",
        # Browse + read results
        "/optimizations",
        "/optimizations/{optimization_id}",
        "/optimizations/{optimization_id}/summary",
        "/optimizations/{optimization_id}/logs",
        "/optimizations/{optimization_id}/payload",
        # Live progress
        "/optimizations/{optimization_id}/stream",
        # Lifecycle
        "/optimizations/{optimization_id}/cancel",
        "/optimizations/{optimization_id}/clone",
        "/optimizations/{optimization_id}/retry",
        "/optimizations/{optimization_id}/restart",
        "/optimizations/{optimization_id}/resume",
    }
)

# Custom CSS for Scalar that (a) hides UI chrome that calls out to
# Scalar's hosted services, (b) renders the Skynet logo next to the API
# title, and (c) retints the reference in the same warm beige/brown
# palette as the main app (see frontend/src/app/globals.css light mode).
_SCALAR_CUSTOM_CSS = """
/* Hide Generate/Connect MCP sidebar block — needs Scalar's hosted service */
.scalar-mcp-layer { display: none !important; }

/* Hide all toolbar popover buttons (Share, Deploy, Configure, Developer Tools).
   HeadlessUI IDs are dynamic, so match the stable prefix. */
[id^="headlessui-popover-button"] { display: none !important; }

/* Hide the version + OAS chips and the "Skynet" h1 from the intro */
.introduction-section .badge,
.introduction-section .section-header-label {
  display: none !important;
}

/* Sidebar: hide "Introduction" link (visible at page top anyway)
   and the auto-generated "Models" schemas section (duplicate of the
   tagged Models group — devs see schemas inline per endpoint). */
[data-sidebar-id="api-1/description/introduction"],
[data-sidebar-id="api-1/models"] {
  display: none !important;
}

/* Animate sidebar group expand/collapse — chevron rotates and
   child list slides open with height transition. */
.group\/group-button > button .size-4 {
  transition: transform 200ms cubic-bezier(0.4, 0, 0.2, 1);
}
.group\/group-button > button[aria-expanded="true"] .size-4 {
  transform: rotate(90deg);
}
.group\/group-button + ul,
.group\/group-button + div {
  display: grid;
  grid-template-rows: 0fr;
  transition: grid-template-rows 250ms cubic-bezier(0.4, 0, 0.2, 1);
  overflow: hidden;
}
.group\/group-button > button[aria-expanded="true"] ~ ul,
.group\/group-button > button[aria-expanded="true"] ~ div {
  grid-template-rows: 1fr;
}
.group\/group-button + ul > *,
.group\/group-button + div > * {
  min-height: 0;
}

/* Hide "Powered by Scalar" footer and dark mode toggle in sidebar */
.t-doc__sidebar [href*="scalar.com"],
.t-doc__sidebar [href*="scalar.com"] ~ button,
.t-doc__header [href*="scalar.com"],
.t-doc__header [href*="scalar.com"] ~ button {
  display: none !important;
}

/* Remove the empty client-libraries / server-url bar above the
   description so the intro paragraph sits higher on the page. */
.introduction-section .custom-scroll {
  display: none !important;
}
.introduction-section .section-column {
  padding-top: 0 !important;
}
.introduction-section {
  padding-top: 16px !important;
  gap: 0 !important;
}

/* ── Toolbar brand button ─────────────────────────────────────────
   The brand button sits in the top-left of the toolbar. When the
   sidebar is hidden, hovering the button fades the SKYNET wordmark
   out and reveals a sidebar-toggle icon in the same spot — click to
   open. When the sidebar is open, the brand button is hidden entirely
   (the wordmark + close button move into the sidebar header instead).
   This mirrors chatgpt.com's sidebar UX. */
.api-reference-toolbar {
  position: sticky !important;
  top: 0;
  z-index: 40;
}

.app-toolbar-brand {
  position: absolute;
  left: 16px;
  top: 50%;
  transform: translateY(-50%);
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 32px;
  padding: 4px 8px;
  border: 0;
  background: transparent;
  color: #3D2E22;
  cursor: pointer;
  border-radius: 8px;
  transition: background-color 140ms ease;
  overflow: visible;
}
.app-toolbar-brand:hover { background: #f0ebe4; }
.app-toolbar-brand:focus-visible {
  outline: 2px solid #3D2E22;
  outline-offset: 2px;
}

.app-toolbar-brand .app-toolbar-icon {
  flex-shrink: 0;
  display: block;
}
.app-toolbar-brand .app-wordmark {
  flex-shrink: 0;
}
.app-wordmark { color: #3D2E22; user-select: none; }
.app-wordmark svg { overflow: visible; }

/* When the sidebar is open, the brand moves into the sidebar header */
html[data-app-sidebar="visible"] .app-toolbar-brand {
  display: none;
}

/* ── Sidebar header (only shown while sidebar is visible) ─────────── */
.app-sidebar-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 10px 10px 16px;
  border-bottom: 1px solid #ddd6cc;
  flex-shrink: 0;
}
html[data-app-sidebar="hidden"] .app-sidebar-header {
  display: none;
}

.app-sidebar-home {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 8px;
  color: #3D2E22;
  text-decoration: none;
  transition: background-color 120ms ease;
}
.app-sidebar-home:hover { background: #ede7dd; }
.app-sidebar-home:focus-visible {
  outline: 2px solid #3D2E22;
  outline-offset: 2px;
}

.app-sidebar-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 0;
  background: transparent;
  color: #3D2E22;
  cursor: pointer;
  border-radius: 8px;
  transition: background-color 120ms ease;
}
.app-sidebar-close:hover { background: #ede7dd; }
.app-sidebar-close:focus-visible {
  outline: 2px solid #3D2E22;
  outline-offset: 2px;
}

/* ── Animated collapsible sidebar (desktop only) ───────────────────
   Only override Scalar's grid on viewports wide enough for the
   sidebar. Below 1024px Scalar's own responsive layout takes over. */
@media (min-width: 1024px) {
  .references-layout {
    grid-template-columns: 288px minmax(0, 1fr) !important;
    transition: grid-template-columns 320ms cubic-bezier(0.4, 0, 0.2, 1);
  }
  .t-doc__sidebar {
    min-width: 0 !important;
    transition:
      transform 320ms cubic-bezier(0.4, 0, 0.2, 1),
      opacity 220ms ease;
  }
  html[data-app-sidebar="hidden"] .references-layout {
    grid-template-columns: 0px minmax(0, 1fr) !important;
    overflow: hidden;
  }
  html[data-app-sidebar="hidden"] .t-doc__sidebar {
    transform: translateX(-100%);
    opacity: 0;
    pointer-events: none;
    width: 0 !important;
    min-width: 0 !important;
    overflow: hidden;
  }
}

/* Let the content fill the full width on wide viewports */
.scalar-api-reference {
  --refs-content-max-width: none !important;
}

/* Skynet warm-beige light theme to match the main app */
.light-mode {
  --scalar-background-1: #faf8f5;
  --scalar-background-2: #f5f1ec;
  --scalar-background-3: #f0ebe4;
  --scalar-background-accent: #ede7dd;
  --scalar-background-card: #ffffff;
  --scalar-color-1: #1c1612;
  --scalar-color-2: #5c4f42;
  --scalar-color-3: #8c7a6b;
  --scalar-color-accent: #3d2e22;
  --scalar-border-color: #ddd6cc;
}
.light-mode .t-doc__sidebar {
  --scalar-sidebar-background-1: #f5f1ec;
  --scalar-sidebar-item-hover-background: #ede7dd;
  --scalar-sidebar-item-active-background: #e3dcd0;
  --scalar-sidebar-border-color: #ddd6cc;
  --scalar-sidebar-color-1: #1c1612;
  --scalar-sidebar-color-2: #8c7a6b;
  --scalar-sidebar-color-active: #3d2e22;
  --scalar-sidebar-search-background: #ffffff;
  --scalar-sidebar-search-border-color: #ddd6cc;
  --scalar-sidebar-search--color: #8c7a6b;
}

/* ── Mobile sidebar slide animation ────────────────────────────────
   Scalar's mobile menu lives inside .t-doc__header (NOT .t-doc__sidebar).
   When the hamburger is tapped, the header expands to full screen.
   We animate that expansion with a slide-in from the left. The desktop
   .t-doc__sidebar stays hidden on mobile (Tailwind's `hidden` class). */
@media (max-width: 1023px) {
  .app-toolbar-brand { display: none !important; }

  .t-doc__header {
    transform-origin: left top;
    transition:
      transform 320ms cubic-bezier(0.4, 0, 0.2, 1),
      opacity 200ms ease;
  }

  /* When the mobile menu is closed, the header is just the toolbar bar */
  .references-layout:not(.references-sidebar-mobile-open) .t-doc__header {
    /* no extra styles — Scalar handles the collapsed state */
  }

  /* When open, slide in from left */
  .references-sidebar-mobile-open .t-doc__header {
    animation: app-slide-in 320ms cubic-bezier(0.4, 0, 0.2, 1) both;
  }
}

@keyframes app-slide-in {
  from {
    transform: translateX(-40px);
    opacity: 0;
  }
  to {
    transform: translateX(0);
    opacity: 1;
  }
}
@media (max-width: 1023px) and (min-width: 769px) {
  .section-container,
  .endpoint-container {
    padding-inline: 16px !important;
  }
}
@media (max-width: 768px) {
  .section-container,
  .endpoint-container {
    padding-inline: 12px !important;
  }
  .api-reference-toolbar {
    padding-inline: 8px !important;
  }
}

/* ── Cross-platform viewport adaptation ──────────────────────────
   Reserve scrollbar width on Windows (classic scrollbars) to prevent
   layout shift. On macOS overlay scrollbars this is a no-op. */
.scalar-api-reference {
  scrollbar-gutter: stable;
}

/* Fluid padding for narrow desktop windows (split-screen, snapped) */
@media (max-width: 600px) {
  .section-container,
  .endpoint-container {
    padding-inline: 8px !important;
  }
  /* Prevent code blocks from overflowing */
  pre, code {
    font-size: 12px !important;
    word-break: break-all;
  }
}

/* Sensible content width on ultrawides so lines stay readable */
@media (min-width: 1800px) {
  .scalar-api-reference {
    --refs-content-max-width: 1600px !important;
  }
}
"""

# The Mac app kills a backend that still runs 15 s after the stop signal. Uvicorn may wait 5 s
# (``main.run_server``), so each step that can wait gets this long in local mode.
_LOCAL_STOP_STEP_SECONDS = 3.0
# The cloud kills the process 120 s after the stop signal (infra/terraform/modules/environment/services.tf,
# stop_timeout). Every wait at the lifespan's end shares this one deadline, which counts from the signal.
_STOP_SECONDS = 105.0
# A provider that does not answer may not take the worker's part of the time that ECS gives a stopping task.
_CHAT_BOX_STOP_SECONDS = 10.0

_OPENAPI_TAGS = [
    {
        "name": "Optimizations",
        "description": (
            "Submit, list, inspect, and manage optimization runs. Every run optimizes the code in a repository."
        ),
    },
    {"name": "Analytics", "description": "Aggregate stats across jobs, optimizers, and models."},
    {"name": "Models", "description": "Model catalog and provider discovery."},
    {"name": "Registry", "description": "Optimizers and modules you can reference by name in a submission."},
    {"name": "Datasets", "description": "Profile uploaded datasets and recommend split plans."},
    {"name": "Code Validation", "description": "Format and validate user-supplied Python code."},
    {"name": "System", "description": "Health and queue status for readiness probes."},
]


def _end_turns_first(then: Callable[[], object] | None) -> None:
    """End the turns that run without their client, then start the server's own stop, which waits for followers.

    Args:
        then: Starts the server's stop, or ``None`` when something else does.
    """
    end_detached_turns()
    if then is not None:
        then()


def _graceful_shutdown_handler(
    worker: BackgroundWorker | None,
    loop: asyncio.AbstractEventLoop,
    close_schedules: Callable[..., None],
    original_handler: Any,
    signum: int,
    _frame: FrameType | None,
) -> None:
    """Stop the background worker on SIGTERM, let the scheduled chats finish, then chain to the original handler.

    Uvicorn's handler closes the server at once, and with it the tools of every running
    turn. So it waits until the scheduled chats ended or their time is over. Without a
    running scheduled chat it follows immediately. The turns that run without their client
    end just before it. The time counts from here, also while the worker's stop blocks the
    event loop.

    Any prior handler that is neither ``SIG_DFL`` nor ``SIG_IGN`` is invoked
    so an outer process supervisor can still respond.

    Args:
        worker: The background worker to stop, or ``None`` when not yet started.
        loop: The app's event loop.
        close_schedules: Starts the end of the scheduled chats and calls ``then`` after their time; runs on the loop.
        original_handler: The previously installed SIGTERM handler.
        signum: The signal number forwarded by the runtime.
        _frame: Unused; the original handler runs later, outside this frame.
    """
    lose_turns()
    logger.info("SIGTERM received, stopping worker gracefully")
    chained = callable(original_handler) and original_handler not in (signal.SIG_DFL, signal.SIG_IGN)
    then = partial(original_handler, signum, None) if chained else None
    loop.call_soon_threadsafe(partial(close_schedules, then=partial(_end_turns_first, then), since=time.monotonic()))
    if worker:
        worker.stop()


def _local_stop_handler(
    loop: asyncio.AbstractEventLoop,
    close_schedules: Callable[[], None],
    original_handler: Any,
    signum: int,
    frame: FrameType | None,
) -> None:
    """Close the Mac app's shells and commands on a stop signal, then chain to uvicorn's handler.

    Uvicorn waits for open requests before the lifespan ends, and a request can wait on a
    shell for longer than the Mac app waits for the backend. The worker stops in the
    lifespan: a join here would hold that wait back.

    Args:
        loop: The app's event loop. It starts the threads, because a signal handler can
            interrupt code that holds a lock which a thread start needs.
        close_schedules: Starts the end of the scheduled chats; runs on the loop.
        original_handler: The previously installed handler of the signal.
        signum: The signal number forwarded by the runtime.
        frame: The current stack frame at signal delivery, or ``None``.
    """
    lose_turns()
    for end in (app_terminal.close_all, quit_commands):
        loop.call_soon_threadsafe(threading.Thread(target=end, daemon=True).start)
    # The end of its open streams lets uvicorn finish their requests.
    loop.call_soon_threadsafe(get_chat_engine().request_stop)
    loop.call_soon_threadsafe(close_schedules)
    if callable(original_handler):
        original_handler(signum, frame)


def _format_validation_loc(loc: Iterable[Any]) -> str:
    """Flatten a pydantic ``loc`` tuple into a dotted path.

    Translates e.g. ``("body", "items", 0, "name")`` → ``"items[0].name"``.
    The synthetic ``"body"`` / ``"__root__"`` entries pydantic emits at the
    top of request-body errors are stripped so the path matches the user's
    actual schema.

    Args:
        loc: Iterable of path segments (strings and ints) from pydantic's error.

    Returns:
        A dotted path string, or ``"body"`` when only synthetic prefixes were present.
    """
    parts: list[str] = []
    for entry in loc:
        if entry in {"body", "__root__"}:
            continue
        if isinstance(entry, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{entry}]"
            else:
                parts.append(f"[{entry}]")
        else:
            parts.append(str(entry))
    return ".".join(parts) if parts else "body"


# psycopg2 raises this class for SQLSTATE 53100. Its type stubs do not
# declare ``errors.DiskFull``, so look the class up by code.
_PG_DISK_FULL = pg_errors.lookup("53100")
_PG_UNTRANSLATABLE = pg_errors.lookup("22P05")
_PG_INVALID_TEXT = pg_errors.lookup("22P02")


def _is_disk_full(exc: BaseException) -> bool:
    """Return whether ``exc`` or an exception it wraps reports a full disk.

    Args:
        exc: The unhandled exception.

    Returns:
        True for an ``ENOSPC`` ``OSError`` or a Postgres ``disk_full`` error
        (SQLSTATE 53100), also when SQLAlchemy wraps it (``.orig``) or it is a
        cause or context.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OSError) and current.errno == errno.ENOSPC:
            return True
        if isinstance(current, _PG_DISK_FULL) or isinstance(getattr(current, "orig", None), _PG_DISK_FULL):
            return True
        current = current.__cause__ or current.__context__
    return False


def _is_unstorable_text(exc: BaseException) -> bool:
    """Return whether ``exc`` reports text that PostgreSQL or UTF-8 cannot hold: a NUL or half a character.

    Args:
        exc: The unhandled exception.

    Returns:
        True for the server's refusal of either in JSONB (SQLSTATE 22P05 and
        22P02), the driver's refusal of a NUL, and an encode of half a character,
        in the driver or in the answer.
    """
    error = getattr(exc, "orig", None) or exc
    if isinstance(error, _PG_UNTRANSLATABLE):
        return True
    # The server gives 22P02 for each bad literal, so only its text names half a character.
    if isinstance(error, _PG_INVALID_TEXT):
        return "surrogate" in str(error)
    # Pydantic wraps an encode error in its own ValueError and keeps only the text.
    return isinstance(error, ValueError) and (
        "cannot contain NUL" in str(error) or "surrogates not allowed" in str(error)
    )


def _cache_control_for(path: str, query_string: bytes) -> str | None:
    """Return the ``Cache-Control`` value for a GET path, or ``None`` to skip.

    Args:
        path: Request path.
        query_string: Raw query-string bytes (used to detect a ``status`` filter
            on the job list, which must not be cached).

    Returns:
        The ``Cache-Control`` header value, or ``None`` when the path is not
        cached.
    """
    if path == "/models":
        return "public, max-age=300, stale-while-revalidate=600"
    if path == "/health":
        return "no-cache, max-age=0"
    if path == "/queue":
        return "private, max-age=5"
    if path == "/optimizations" and b"status" not in query_string:
        return "private, max-age=2, stale-while-revalidate=10"
    return None


class CacheControlMiddleware:
    """Attach ``Cache-Control`` to selected GET endpoints.

    Pure ASGI rather than ``@app.middleware("http")`` (which is
    ``BaseHTTPMiddleware``) so it never buffers response bodies and stays out of
    the way of SSE/streaming endpoints — see :class:`RequestIDMiddleware` for the
    framing-corruption this avoids.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app`` to stamp cache headers on matching GET responses.

        Args:
            app: The downstream ASGI application.
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Stamp ``Cache-Control`` on matching GET responses; pass others through.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return
        cache_value = _cache_control_for(scope["path"], scope.get("query_string", b""))
        if cache_value is None:
            await self.app(scope, receive, send)
            return

        async def send_with_cache(message: Message) -> None:
            """Stamp the resolved ``Cache-Control`` value on the response start message."""
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = cache_value
            await send(message)

        await self.app(scope, receive, send_with_cache)


class UnstorableTextMiddleware:
    """Answer text that cannot be stored with a 422, and report the fault without the text.

    A handler for ``Exception`` cannot do this: Starlette raises the original
    error again after it, so Sentry and the server would record the user's text.
    Handlers for ``ValueError`` and ``DBAPIError`` would change the error that every
    other fault of these types gives once a response started. Every other error
    passes through unchanged.
    """

    def __init__(self, app: ASGIApp, respond: Callable[[Request], Response]) -> None:
        """Wrap ``app``.

        Args:
            app: The downstream ASGI application.
            respond: Builds the 422 answer to a request.
        """
        self.app = app
        self.respond = respond

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the request, and replace an error that can hold the user's text.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.

        Raises:
            RuntimeError: The report without the text, when the answer already started.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_and_note(message: Message) -> None:
            """Note that the answer started, and forward the message."""
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, send_and_note)
            return
        except Exception as exc:
            if not _is_unstorable_text(exc):
                raise
            kind = type(exc).__name__
        # Outside the ``except``, so the report has no ``__context__``. A model or the server itself can make
        # the text, so a fault must not stay hidden. Name only the type and the route's template: the error's
        # text, its causes and the path can hold the user's text.
        route = getattr(scope.get("route"), "path", "?")
        fault = RuntimeError(f"Text that cannot be stored in {scope['method']} {route} ({kind})")
        if started:
            # The server must cut the answer off, and the generic handler reports this error.
            raise fault
        capture_exception(fault)
        logger.warning("%s", fault)
        await self.respond(Request(scope))(scope, receive, send)


class _SSEFriendlyGZipResponder(GZipResponder):
    """GZip responder that forwards ``text/event-stream`` and ``application/x-ndjson`` bodies verbatim.

    Starlette's stock responder compresses streaming bodies chunk-by-chunk,
    which would buffer every SSE flush. This bypasses compression entirely once
    the response declares an event-stream content type.
    """

    def __init__(self, app: ASGIApp, minimum_size: int, compresslevel: int = 9) -> None:
        """Track whether the in-flight response opted out of compression.

        Args:
            app: The downstream ASGI application.
            minimum_size: Smallest body (bytes) still worth compressing.
            compresslevel: zlib level forwarded to the gzip stream.
        """
        super().__init__(app, minimum_size, compresslevel=compresslevel)
        self._passthrough = False

    async def send_with_compression(self, message: Message) -> None:
        """Forward SSE responses raw; defer everything else to the gzip path.

        Args:
            message: The outgoing ASGI response message.
        """
        if message["type"] == "http.response.start":
            content_type = Headers(raw=message["headers"]).get("content-type", "")
            self._passthrough = content_type.startswith(("text/event-stream", "application/x-ndjson"))
        if self._passthrough:
            await self.send(message)
            return
        await super().send_with_compression(message)


class SSEFriendlyGZipMiddleware(GZipMiddleware):
    """``GZipMiddleware`` variant that never buffers ``text/event-stream``.

    Compresses the large, highly repetitive trajectory/log JSON the read
    endpoints return while leaving the dashboard / per-job / agent SSE streams
    flushing incrementally and uncompressed.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Gzip compressible HTTP responses; pass SSE and non-HTTP through.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] == "http" and "gzip" in Headers(scope=scope).get("Accept-Encoding", ""):
            responder = _SSEFriendlyGZipResponder(self.app, self.minimum_size, compresslevel=self.compresslevel)
            await responder(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_app(
    registry: ServiceRegistry | None = None,
) -> FastAPI:
    """Assemble and return the fully-configured FastAPI application.

    Args:
        registry: Optional pre-built :class:`ServiceRegistry`; a fresh one is
            created when omitted.

    Returns:
        The fully wired :class:`FastAPI` application.
    """
    install_openrouter_served_model_patch()
    install_openrouter_provider_patch()
    registry = registry or ServiceRegistry()
    # Mirror the alias-backed factories from the resolver into the registry
    # so ``get_registry_snapshot`` reflects the actually-supported names
    # rather than empty lists (shared with the standalone worker entrypoint,
    # which needs identical wiring).
    wire_registry_aliases(registry)

    job_store = get_job_store()
    configure_notification_preferences(job_store.engine)
    configure_data_policy(job_store.engine)
    configure_vendor_counts(getattr(job_store, "engine", None))
    configure_mcp_connections(job_store.engine)

    worker: BackgroundWorker | None = None
    queue_metrics_refresher = None
    orphan_sweeper = None
    stale_conversation_sweeper = None
    staged_dataset_sweeper = None
    tokenizer_job = None
    openrouter_float_sweeper = None
    issuing_funding_sweeper = None
    embedding_sweeper = None
    notification_hold_sweeper = None
    skills_sync_timer = None
    cli_auto_updater = None
    storage_cleanup_timer = None
    continuous_sweeper = None
    schedule_runner = ChatScheduleRunner(job_store)
    # Reads the pull requests that a chat follows up; the chat router gives it the start of a turn.
    follow_up_runner = PullRequestFollowUpRunner(job_store)
    # Continues the local turns that a restart cut; the chat router gives it the start of a turn.
    restart_continuer = RestartContinuer(getattr(job_store, "engine", None))
    tree_compactor = None
    loop_lag_monitor = None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Recover orphan jobs, start the background worker, and install a SIGTERM handler.

        Args:
            app: The FastAPI application whose lifespan is being managed.

        Yields:
            ``None`` once the worker is running; stops the worker on exit.
        """
        nonlocal \
            loop_lag_monitor, \
            orphan_sweeper, \
            queue_metrics_refresher, \
            staged_dataset_sweeper, \
            tokenizer_job, \
            stale_conversation_sweeper, \
            openrouter_float_sweeper, \
            issuing_funding_sweeper, \
            embedding_sweeper, \
            notification_hold_sweeper, \
            skills_sync_timer, \
            cli_auto_updater, \
            storage_cleanup_timer, \
            continuous_sweeper, \
            tree_compactor, \
            worker
        if settings.local_mode and sys.platform == "darwin":
            login_env.start(probe_env())
        app_terminal.reopen()
        allow_commands()
        allow_detached_turns()
        # Reclaim jobs whose worker lease has expired. Under multi-pod scaling
        # this only fails rows whose ``lease_expires_at`` is in the past — a
        # peer pod's in-flight job is not orphaned and is left alone. The
        # periodic sweeper (below) covers steady-state; this one-shot keeps
        # boot latency low when a single replica restarts.
        job_store.recover_orphaned_jobs()
        if settings.local_mode:
            # The Mac setup agent's folder copies (SKY-997) do not outlive the app process that made them.
            await asyncio.to_thread(sweep_stale_copies)
            await asyncio.to_thread(get_chat_secrets().sweep_hourly)
            await asyncio.to_thread(sweep_crashed)
            await asyncio.to_thread(clear_crash_records, getattr(job_store, "engine", None))
        for problem in oauth_config_problems():
            logger.warning("Connector OAuth misconfigured: %s", problem)
        # ``recover_pending_jobs`` is no longer required for correctness because
        # any pod can claim a pending row via ``claim_next_job`` on its next
        # tick, but we still pass the IDs as a same-pod hint so a fresh restart
        # resumes work without waiting a full poll interval.
        pending_ids = []
        if settings.worker_enabled:
            pending_ids = job_store.recover_pending_jobs()
            worker = get_worker(job_store, pending_optimization_ids=pending_ids)
            # Hosted, worker_main.py runs the compactor; the Mac app has no worker process (SKY-977).
            if settings.local_mode:
                tree_compactor = start_tree_compactor(job_store.engine)
        else:
            # Split deployment: this pod serves the API only; job execution
            # runs in dedicated worker replicas (worker_main.py) so request
            # traffic and job memory can't sink each other.
            logger.info("In-process worker disabled (WORKER_ENABLED=0); expecting external worker replicas")
        queue_metrics_refresher = start_queue_metrics_refresher(job_store)
        # Without a periodic sweeper, a pod that dies mid-job leaves its
        # leases ticking down with no peer scanning for them — the row is
        # only requeued at the next pod restart. The sweeper is gated by a
        # Postgres advisory lock so only one replica per tick does the work.
        orphan_sweeper = start_orphan_recovery_sweeper(job_store)
        stale_conversation_sweeper = start_stale_conversation_sweeper(getattr(job_store, "engine", None))
        staged_dataset_sweeper = start_staged_dataset_sweeper(getattr(job_store, "engine", None))
        if not settings.local_mode:
            tokenizer_job = start_tokenizer_job(getattr(job_store, "engine", None))
        # The Stripe webhook only checks the OpenRouter float when someone tops
        # up; this loop catches a declined Auto Top-Up card on a quiet day.
        openrouter_float_sweeper = start_openrouter_float_sweeper(
            job_store.engine, StripeBillingService(engine=job_store.engine).total_outstanding_cents
        )
        # Keeps the Issuing balance behind the provider card funded, so upstream
        # top-ups charged to that card don't decline.
        issuing_funding_sweeper = start_issuing_funding_sweeper(job_store.engine)
        # Releases notifications held for the user's hold window (non-urgent
        # email/push/Slack wait so reading the inbox first can cancel them).
        notification_hold_sweeper = start_notification_hold_sweeper(getattr(job_store, "engine", None))
        local_engine = getattr(job_store, "engine", None)
        if settings.local_mode and local_engine is not None:
            skills_sync_timer = SkillsSyncTimer(local_engine)
            skills_sync_timer.start()
            cli_auto_updater = CliAutoUpdater()
            cli_auto_updater.start()
            storage_cleanup_timer = StorageCleanupTimer(local_engine)
            storage_cleanup_timer.start()
        # Runs due continuous-optimization checks; one replica per tick holds its lock.
        continuous_sweeper = start_continuous_sweeper(job_store)
        schedule_runner.start()
        if settings.local_mode:
            # The engine first: before its start it looks as if it were off, and a cut turn must wait for it.
            await get_chat_engine().start()
            restart_continuer.start()
        follow_up_runner.start()
        warn_if_local_key_uncapped()
        if settings.event_loop_lag_monitor_enabled:
            loop_lag_monitor = start_event_loop_lag_monitor()
            logger.info("Event-loop lag monitor enabled (threshold %.0fms)", settings.event_loop_lag_threshold_ms)
        if pending_ids:
            logger.info("Re-queued %d pending jobs from previous run (local hint)", len(pending_ids))
        if worker is not None:
            logger.info("Background worker started")

        # Probe every provider's /v1/models endpoint in a background thread
        # so the catalog is hot by the time the first agent turn arrives.
        # Without this the first ``list_models_for_agent`` request waits
        # ~15-20s for the cold-cache parallel probe to settle.
        prewarm_catalog()

        # Embedding orphan cleanup is idempotent but redundantly expensive
        # across a rolling deploy. The advisory lock makes one replica the
        # leader so the cleanup runs once per restart, not once per pod.
        # Continuous missing/stale-row repair runs below on every replica and
        # uses its own advisory lock so it survives leader restarts.
        engine = getattr(job_store, "engine", None)
        with advisory_lock(engine, STARTUP_WORK_LOCK_KEY) as is_startup_leader:
            if is_startup_leader and settings.embeddings_enabled:
                # The periodic sweeper owns embedding retries; this startup
                # pass only removes rows whose source job was deleted.
                try:
                    purge_orphan_embeddings(job_store)
                except Exception as exc:
                    logger.warning("Embedding orphan cleanup failed: %s", exc)
                if engine is not None:
                    try:
                        purge_orphan_conversation_embeddings(engine)
                        conv_queued = backfill_missing_conversation_embeddings(engine)
                        if conv_queued:
                            logger.info(
                                "Conversation embedding backfill queued for %d row(s)",
                                conv_queued,
                            )
                    except Exception as exc:
                        logger.warning("Conversation embedding backfill scan failed: %s", exc)
            elif is_startup_leader:
                logger.info("Embedding maintenance skipped — embeddings disabled (lexical backend)")
            else:
                logger.info("Embedding maintenance skipped — peer replica is leader")

        if settings.embeddings_enabled:
            embedding_sweeper = start_embedding_index_sweeper(job_store)

        # SIGTERM handler can only be registered on the main interpreter
        # thread. ``threading.current_thread()`` lets us detect when the
        # lifespan is running inside a worker thread (e.g. uvicorn reload).
        can_register_signal = threading.current_thread() is threading.main_thread()
        stop_signals = (signal.SIGTERM, signal.SIGINT) if settings.local_mode else (signal.SIGTERM,)
        original_handlers = {sig: signal.getsignal(sig) for sig in stop_signals} if can_register_signal else {}
        loop = asyncio.get_running_loop()
        for sig, original_handler in original_handlers.items():
            stop_handler = (
                # The Mac app kills the backend after 15 s, so its runs get no time to finish.
                partial(_local_stop_handler, loop, partial(schedule_runner.close, 0.0), original_handler)
                if settings.local_mode
                else partial(_graceful_shutdown_handler, worker, loop, schedule_runner.close, original_handler)
            )
            signal.signal(sig, stop_handler)

        # The worker forks a child process per optimization job, and CPython's
        # GC writes to every tracked object's header during collection —
        # dirtying copy-on-write pages in the parent AND all live children.
        # Freezing the fully-initialized startup heap moves it to the
        # permanent generation neither side ever scans, keeping the
        # import-heavy base (dspy/litellm, ~hundreds of MB) physically shared
        # across every fork instead of duplicated per job.
        gc.collect()
        gc.freeze()

        try:
            yield
        finally:
            for sig, original_handler in original_handlers.items():
                if original_handler is not None:
                    signal.signal(sig, original_handler)
            # Also here, for a server that stops without the signal.
            end_detached_turns()
            engine_stop = loop.create_task(get_chat_engine().stop())
            stop_at = loop.time() + _STOP_SECONDS - schedule_runner.seconds_closed
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout_at(stop_at):
                    # First, because the Mac app kills a backend that takes too long to stop.
                    await asyncio.to_thread(stop_exports)
                    await asyncio.to_thread(app_terminal.close_all)
                    await asyncio.to_thread(quit_commands)
                    kept_clis.quit_all()
                    await finish_end_saves(_LOCAL_STOP_STEP_SECONDS)
                    if cli_auto_updater:
                        cli_auto_updater.stop()
                    await asyncio.to_thread(cli_update.stop_updates)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.to_thread(close_all_chat_boxes), timeout=_CHAT_BOX_STOP_SECONDS)
                    # A background judge score needs the app's database to store its outcome, so it ends first.
                    await asyncio.wait_for(
                        # The scores also ran while the scheduled chats finished, and the platform counts that time.
                        asyncio.to_thread(drain_judge_scores, schedule_runner.seconds_closed),
                        timeout=_LOCAL_STOP_STEP_SECONDS if settings.local_mode else None,
                    )
            if worker:
                if settings.local_mode:
                    worker.stop(timeout=_LOCAL_STOP_STEP_SECONDS)
                else:
                    worker.stop(timeout=min(30.0, max(0.0, stop_at - loop.time())))
                logger.info("Background worker stopped")
            # Not ``wait_for``: its cancel would reach the cut turns a second time, while they store their cost.
            runners = (schedule_runner, follow_up_runner, restart_continuer)
            runner_stops = {loop.create_task(runner.stop()) for runner in runners}
            await asyncio.wait({*runner_stops, *closing_tasks, engine_stop}, timeout=max(0.0, stop_at - loop.time()))
            for sweeper in (
                queue_metrics_refresher,
                orphan_sweeper,
                stale_conversation_sweeper,
                staged_dataset_sweeper,
                tokenizer_job,
                openrouter_float_sweeper,
                issuing_funding_sweeper,
                embedding_sweeper,
                notification_hold_sweeper,
                skills_sync_timer,
                storage_cleanup_timer,
                continuous_sweeper,
                tree_compactor,
                loop_lag_monitor,
            ):
                # Each stop can wait 2 s for a daemon thread, which the exit ends anyway.
                if sweeper and loop.time() < stop_at:
                    sweeper.stop()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout_at(stop_at):
                    await close_transcription_http_client()

    app = FastAPI(
        title=APP_NAME,
        lifespan=lifespan,
        openapi_tags=_OPENAPI_TAGS,
        servers=[{"url": "/", "description": "This server"}],
        # Disable FastAPI's built-in Swagger UI and ReDoc — Scalar at
        # /scalar replaces both. The app serves /openapi.json itself (below),
        # because FastAPI's route builds the document on the event loop.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(refuse_phone_off_list)],
        description=(
            f"HTTP API for **{APP_NAME}**. Submit optimization runs for "
            "the code in a repository, poll "
            "their status, read the results, and run the optimized "
            "artifact. Send an API token "
            "from Settings > API as a Bearer token. Guides: "
            f"{settings.public_origins[0]}/docs/api"
        ),
    )

    # Mount before middleware so the instrumentator wraps every request.
    install_metrics(app)
    install_request_id_middleware(app)

    app.mount(
        "/scalar-static",
        StaticFiles(directory=_SCALAR_STATIC_DIR),
        name="scalar-static",
    )

    openapi_lock = asyncio.Lock()

    async def full_openapi() -> dict[str, Any]:
        """Return the OpenAPI document of all routes, built on the first call.

        The build takes more than a second of CPU, so it runs in a thread and
        the event loop keeps serving. The lock lets concurrent first requests
        share one build.

        Returns:
            The document that ``app.openapi()`` stores. Do not change it.
        """
        # A stored document needs no thread, so a full thread pool cannot delay it.
        if app.openapi_schema:
            return app.openapi_schema
        async with openapi_lock:
            return await asyncio.to_thread(app.openapi)

    # HEAD as well, as FastAPI's own route has it.
    @app.api_route("/openapi.json", methods=["GET", "HEAD"], include_in_schema=False)
    async def openapi_document() -> JSONResponse:
        """Serve the OpenAPI document of all routes.

        Returns:
            A :class:`JSONResponse` with the full document.
        """
        return JSONResponse(await full_openapi())

    @app.get("/openapi.public.json", include_in_schema=False)
    async def public_openapi() -> JSONResponse:
        """Filtered copy of /openapi.json restricted to the public dev surface.

        Returns:
            A :class:`JSONResponse` containing the trimmed OpenAPI document.
        """
        base = await full_openapi()
        spec = deepcopy(base)
        paths = spec.get("paths", {})
        for path in list(paths.keys()):
            if path not in _SCALAR_PUBLIC_PATHS:
                del paths[path]
        used_tags: set[str] = set()
        for methods in paths.values():
            if not isinstance(methods, dict):
                continue
            for op in methods.values():
                if not isinstance(op, dict):
                    continue
                # ``agent`` is an internal MCP-projection marker, not a public
                # docs group; strip it so each endpoint renders once under its
                # real section instead of also appearing in an undocumented
                # ``agent`` group.
                if "tags" in op:
                    op["tags"] = [t for t in op["tags"] if t != "agent"]
                for tag in op.get("tags", []):
                    used_tags.add(tag)
        if "tags" in spec:
            spec["tags"] = [t for t in spec["tags"] if t.get("name") in used_tags]
        # Declare bearer auth on the public surface so the Scalar reference shows
        # an Authorize button and Try-It sends the token, instead of every call
        # returning 401 against an otherwise-unauthenticated-looking spec.
        spec.setdefault("components", {})["securitySchemes"] = {"bearerAuth": {"type": "http", "scheme": "bearer"}}
        spec["security"] = [{"bearerAuth": []}]
        return JSONResponse(spec)

    @app.get("/scalar", include_in_schema=False)
    async def scalar_docs() -> HTMLResponse:
        """Render the Scalar API reference HTML, patched with the animated wordmark script.

        Returns:
            An :class:`HTMLResponse` with the patched Scalar reference page.

        Raises:
            HTTPException: 503 when ``scalar-fastapi`` is not installed.
        """
        if get_scalar_api_reference is None:
            raise HTTPException(status_code=503, detail="scalar-fastapi is not installed")
        base = get_scalar_api_reference(
            openapi_url="/openapi.public.json",
            title=f"{app.title} API",
            scalar_favicon_url="/scalar-static/favicon.png",
            scalar_js_url="/scalar-static/standalone.js",
            agent=AgentScalarConfig(disabled=True),
            telemetry=False,
            document_download_type=DocumentDownloadType.NONE,
            persist_auth=True,
            default_open_all_tags=False,
            dark_mode=False,
            custom_css=_SCALAR_CUSTOM_CSS,
        )
        # Inject the animated wordmark script. scalar-fastapi only exposes
        # custom_css, so we append our own <script> tag just before </body>.
        html = bytes(base.body).decode("utf-8")
        script_tag = '<script src="/scalar-static/wordmark.js" defer></script>'
        html = html.replace("</body>", f"{script_tag}</body>")
        return HTMLResponse(content=html)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "Idempotency-Key"],
    )
    # Added after CORS, so it runs first: an app frame's origin is "null" (SKY-1055).
    app.add_middleware(FramePreflightMiddleware)

    # Error envelope follows RFC 9457 (Problem Details) with stable English
    # ``detail`` strings and a ``code`` extension member for client-side i18n.
    # Legacy ``error`` field is retained for backwards compatibility.
    status_to_error_type = {
        400: "validation_error",
        404: "not_found",
        409: "conflict",
        422: "invalid_request",
        500: "internal_error",
        503: "service_unavailable",
    }

    def _problem_response(
        request: Request,
        *,
        status: int,
        error_type: str,
        detail: object,
        code: str | None = None,
        params: dict[str, Any] | None = None,
        title: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> JSONResponse:
        """Build an RFC 9457 ``application/problem+json`` response.

        Args:
            request: The incoming HTTP request used to populate ``instance``.
            status: HTTP status code to return.
            error_type: Legacy ``error`` slug retained for backward compatibility.
            detail: Stable English string (or list, for validation issues).
            code: Optional i18n key identifying the problem class.
            params: Optional substitution params attached to ``code``.
            title: Optional human-readable title; derived from ``code`` when omitted.
            headers: Optional response headers (e.g. ``WWW-Authenticate``).

        Returns:
            A :class:`JSONResponse` with media type ``application/problem+json``.
        """
        body: dict[str, Any] = {
            "type": f"{settings.public_origins[1]}/errors/{code}" if code else "about:blank",
            "title": title
            or (
                code.replace("_", " ").replace(".", " ").capitalize()
                if code
                else error_type.replace("_", " ").capitalize()
            ),
            "status": status,
            "detail": detail,
            "instance": request.url.path,
            "trace_id": get_request_id(),
            "error": error_type,
        }
        if code:
            body["code"] = code
            body["params"] = params or {}
        return JSONResponse(
            status_code=status,
            content=body,
            headers=headers,
            media_type="application/problem+json",
        )

    def _cors_headers_for(request: Request) -> dict[str, str]:
        """Return the CORS headers ``CORSMiddleware`` would add for this request.

        Mirrors the middleware config above (specific-origin echo with
        credentials, or a literal ``*`` when the allowlist is open) so the
        generic 500 handler — which runs outside CORSMiddleware — can re-attach
        them. Returns an empty dict for same-origin / non-CORS requests (no
        ``Origin`` header) and for disallowed origins, matching the middleware's
        "stay silent" behavior so error responses never widen access.

        Args:
            request: The incoming HTTP request.

        Returns:
            The CORS response headers to merge onto the error response.
        """
        origin = request.headers.get("origin")
        if not origin:
            return {}
        allowed = settings.cors_origins_list
        if "*" in allowed:
            return {"Access-Control-Allow-Origin": "*"}
        if origin in allowed:
            return {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Credentials": "true",
                "Vary": "Origin",
            }
        return {}

    @app.exception_handler(AppError)
    async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        """Serialize ``AppError`` instances to the RFC 9457 problem envelope.

        Args:
            request: The incoming HTTP request.
            exc: The raised :class:`AppError` to render.

        Returns:
            A :class:`JSONResponse` with the shared error envelope.
        """
        return _problem_response(
            request,
            status=exc.status_code,
            error_type=exc.error_code.lower(),
            detail=exc.message,
            code=getattr(exc, "code", None),
            params=getattr(exc, "params", None),
        )

    @app.exception_handler(HTTPException)
    async def _http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
        """Serialize Starlette ``HTTPException`` into the RFC 9457 problem envelope.

        Args:
            request: The incoming HTTP request.
            exc: The raised :class:`HTTPException` to render.

        Returns:
            A :class:`JSONResponse` with the shared error envelope.
        """
        return _problem_response(
            request,
            status=exc.status_code,
            error_type=status_to_error_type.get(exc.status_code, "error"),
            detail=exc.detail,
            code=getattr(exc, "code", None),
            params=getattr(exc, "params", None),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        """Convert FastAPI ``RequestValidationError`` into a list of ``{field, message, type}`` issues.

        Args:
            request: The incoming HTTP request.
            exc: The raised :class:`RequestValidationError`.

        Returns:
            A 422 :class:`JSONResponse` with one entry per failed field.
        """
        issues = [
            {
                "field": _format_validation_loc(error.get("loc", [])),
                "message": error.get("msg", "Invalid value"),
                "type": error.get("type", "validation_error"),
            }
            for error in exc.errors()
        ]
        return _problem_response(
            request,
            status=422,
            error_type="invalid_request",
            detail=issues,
            title="Invalid request",
        )

    @app.exception_handler(Exception)
    async def _generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
        """Catch-all handler that logs unhandled exceptions and returns a 500 envelope.

        Args:
            request: The incoming HTTP request.
            exc: The unhandled exception.

        Returns:
            A 500 :class:`JSONResponse` with a generic ``internal_error`` envelope,
            or a 507 ``local.disk_full`` envelope when the Mac app's disk is full.
        """
        if settings.local_mode and _is_disk_full(exc):
            # The Mac app has no storage budget (SKY-1187), so a full disk is
            # the one storage limit. The user can fix it, so it is not a crash.
            logger.error("Disk full in %s %s: %s", request.method, request.url.path, exc)
            return _problem_response(
                request,
                status=507,
                error_type="insufficient_storage",
                detail="The disk is full. Free up space on this computer and try again.",
                code="local.disk_full",
                headers=_cors_headers_for(request),
            )
        capture_exception(exc)
        logger.error(
            "Unhandled exception in %s %s: %s",
            request.method,
            request.url.path,
            exc,
            exc_info=True,
        )
        return _problem_response(
            request,
            status=500,
            error_type="internal_error",
            detail="An internal server error occurred. Please contact support.",
            title="Internal server error",
            # Starlette runs the generic-Exception handler in its outermost
            # ServerErrorMiddleware, above CORSMiddleware, so this 500 never
            # passes back through CORS. Without the allow-origin header a browser
            # reports the error as a CORS/network failure ("Failed to fetch") —
            # i.e. a real backend 500 masquerades as "can't reach the server".
            # Re-attach the headers CORSMiddleware would have added so the actual
            # error surfaces to cross-origin callers. Other handlers (AppError,
            # HTTPException, validation) run inside CORSMiddleware and don't need this.
            headers=_cors_headers_for(request),
        )

    def _unstorable_text_response(request: Request) -> JSONResponse:
        """Build the 422 answer for text that cannot be stored.

        Args:
            request: The incoming HTTP request.

        Returns:
            A 422 ``artifacts.text_unstorable`` envelope.
        """
        return _problem_response(
            request,
            status=422,
            error_type="invalid_request",
            detail=t_en("artifacts.text_unstorable"),
            code="artifacts.text_unstorable",
        )

    # Appended, so it is the innermost: CORS, request id and metrics see the 422.
    app.user_middleware.append(Middleware(UnstorableTextMiddleware, respond=_unstorable_text_response))

    worker_stale_threshold = float(os.getenv("WORKER_STALE_THRESHOLD", "600"))

    @app.get(
        "/health",
        response_model=HealthResponse,
        tags=["System"],
        summary="Liveness and readiness probe",
    )
    def healthcheck() -> HealthResponse:
        """Return registered-asset inventory and worker health for liveness/readiness probes.

        Returns:
            A :class:`HealthResponse` snapshot of the registered assets.

        Raises:
            DomainError: 503 when the in-process worker is enabled and its
                threads are dead or stuck longer than
                ``WORKER_STALE_THRESHOLD`` seconds (default 600).
        """
        # An API-only pod (WORKER_ENABLED=0) has no in-process worker by
        # design — job-execution health belongs to the worker service — so
        # the thread probes only run where a worker is supposed to exist.
        if settings.worker_enabled:
            if worker is None or not worker.threads_alive():
                logger.error("Health check failed: worker threads are not alive")
                raise DomainError("health.workers_dead", status=503)

            stale_seconds = worker.seconds_since_last_activity()
            if stale_seconds is not None and stale_seconds > worker_stale_threshold:
                stack_dump = worker.dump_thread_stacks()
                logger.error(
                    "Health check failed: workers stuck for %.0fs. Thread stacks:\n%s",
                    stale_seconds,
                    stack_dump,
                )
                raise DomainError(
                    "health.workers_stuck",
                    status=503,
                    seconds=f"{stale_seconds:.0f}",
                )

        snapshot = registry.snapshot()
        logger.debug("Health check requested; registered assets: %s", snapshot)
        return HealthResponse(
            status=HEALTH_STATUS_OK,
            registered_assets=snapshot,
            vector_search_enabled=getattr(job_store, "vector_search_enabled", None),
            commit=settings.app_git_sha or None,
        )

    app.add_middleware(CacheControlMiddleware)
    # Outermost so it compresses the fully-assembled response body. Skips
    # text/event-stream to keep SSE streams flushing incrementally.
    app.add_middleware(SSEFriendlyGZipMiddleware, minimum_size=1024, compresslevel=6)
    if settings.local_mode:
        # DNS rebinding: a web page can point its own hostname at 127.0.0.1 and
        # call this API from the browser, but its Host header keeps naming that
        # page's domain. Added last, so it wraps GZip and refuses the request first.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=sorted(LOCAL_MODE_LOOPBACK_HOSTS))

    @app.get(
        "/queue",
        response_model=QueueStatusResponse,
        tags=["System"],
        summary="Current worker queue depth and health",
    )
    def get_queue_status() -> QueueStatusResponse:
        """Return pending/active job counts and worker health.

        All counts are zero before the lifespan context starts. On an
        API-only pod (``WORKER_ENABLED=0``) the counts come from the shared
        store and ``workers_alive`` reflects queue liveness instead of local
        threads.

        Returns:
            A :class:`QueueStatusResponse` describing the current worker queue.
        """
        if worker is None:
            if not settings.worker_enabled:
                # Job execution lives in the worker service, whose threads
                # this process can't see. The user-relevant failure is "work
                # is waiting and nobody claims it", so liveness is inferred
                # from pending-queue staleness in the shared store — a false
                # "workers offline" banner on every dashboard would be worse
                # than the ~stale-threshold detection delay.
                pending_jobs = 0
                active_jobs = 0
                stalled = False
                get_metrics = getattr(job_store, "get_queue_metrics", None)
                if get_metrics is not None:
                    pending_jobs, queue_age_seconds = get_metrics()
                    stalled = pending_jobs > 0 and queue_age_seconds > worker_stale_threshold
                count_by_status = getattr(job_store, "count_jobs_by_status", None)
                if count_by_status is not None:
                    counts = count_by_status()
                    active_jobs = int(counts.get("running", 0)) + int(counts.get("validating", 0))
                return QueueStatusResponse(
                    pending_jobs=pending_jobs,
                    active_jobs=active_jobs,
                    worker_threads=0,
                    workers_alive=not stalled,
                )
            return QueueStatusResponse(
                pending_jobs=0,
                active_jobs=0,
                worker_threads=0,
                workers_alive=False,
            )

        return QueueStatusResponse(
            pending_jobs=worker.queue_size(),
            active_jobs=worker.active_jobs(),
            worker_threads=worker.thread_count(),
            workers_alive=worker.threads_alive(),
        )

    # Expose the store on app.state so the auth dependency can resolve
    # personal access tokens against the api_tokens table at request time —
    # the only request-reachable handle to the store (routers otherwise get it
    # via closure, which a module-level dependency can't reach).
    app.state.job_store = job_store
    app.include_router(create_models_router(), tags=["Models"])
    app.include_router(create_managed_inference_router(job_store=job_store), tags=["Models"])
    app.include_router(
        create_admin_router(job_store=job_store, directory_client=build_directory_client()),
        tags=["Admin"],
    )
    app.include_router(create_admin_dashboard_router(job_store=job_store), tags=["Admin"])
    app.include_router(create_registry_router(registry=registry), tags=["Registry"])
    app.include_router(create_code_validation_router(), tags=["Code Validation"])
    app.include_router(create_mcp_probe_router(), tags=["Code Validation"])
    app.include_router(create_transcription_router(job_store=job_store), tags=["Transcription"])
    app.include_router(create_docs_agent_router(), tags=["Docs"])
    app.include_router(create_chat_media_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(
        create_generalist_agent_router(
            job_store=job_store,
            schedule_runner=schedule_runner,
            follow_up_runner=follow_up_runner,
            restart_continuer=restart_continuer,
        ),
        tags=["Optimizations"],
    )
    app.include_router(create_chat_schedules_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_turn_events_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_agent_history_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_chat_row_actions_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_artifacts_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_artifact_bridge_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_artifact_jobs_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_artifact_library_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_artifact_library_share_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_artifact_runtime_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_agent_ide_completion_router(job_store=job_store), tags=["Wizard"])
    app.include_router(create_api_tokens_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_desktop_link_router(job_store=job_store), tags=["Desktop link"])
    app.include_router(create_remote_control_router(job_store=job_store), tags=["Phone control"])
    app.include_router(create_desktop_updates_router(), tags=["Desktop link"])
    app.include_router(create_mcp_oauth_router(job_store=job_store), tags=["MCP connection"])
    app.include_router(create_billing_router(job_store=job_store), tags=["Billing"])
    app.include_router(create_execution_budgets_router(job_store=job_store), tags=["Billing"])
    app.include_router(create_execution_runtimes_router(), tags=["Wizard"])
    app.include_router(create_wizard_preflight_router(job_store=job_store), tags=["Wizard"])
    app.include_router(
        create_accounts_router(job_store=job_store),
        tags=["Auth"],
    )
    app.include_router(create_account_security_router(job_store=job_store), tags=["Auth"])
    app.include_router(create_local_runtime_router(), tags=["Auth"])
    app.include_router(create_local_terminal_router(job_store=job_store))
    app.include_router(create_local_project_actions_router())
    app.include_router(create_local_worktrees_router(job_store=job_store))
    app.include_router(create_local_engine_router())
    app.include_router(create_local_upkeep_router(job_store=job_store))
    app.include_router(create_local_pasted_secrets_router())
    app.include_router(create_local_activity_router(job_store=job_store), tags=["Auth"])
    app.include_router(create_local_host_status_router(), tags=["Auth"])
    app.include_router(create_local_accounts_router(job_store=job_store))
    app.include_router(create_local_chat_secrets_router())
    app.include_router(create_local_dictation_router())
    app.include_router(create_local_workspace_router(), tags=["Auth"])
    app.include_router(create_local_cli_usage_router(job_store=job_store), tags=["Auth"])
    app.include_router(create_local_session_import_router(job_store=job_store), tags=["Auth"])
    app.include_router(create_local_hosted_link_router(job_store=job_store), tags=["Auth"])
    app.include_router(create_local_hosted_proxy_router(job_store=job_store), tags=["Auth"])
    app.include_router(create_local_mcp_router(), tags=["Auth"])
    app.include_router(create_local_cli_mcp_router(job_store=job_store), tags=["Auth"])
    app.include_router(create_account_data_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_notification_preferences_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_local_notifications_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_notifications_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_experience_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_model_privacy_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_agent_instructions_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_setup_billing_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_scorer_dependencies_router(job_store=job_store), tags=["Wizard"])
    app.include_router(create_datasets_router(job_store=job_store), tags=["Datasets"])
    app.include_router(create_dataset_library_router(job_store=job_store), tags=["Datasets"])
    app.include_router(create_dataset_share_router(job_store=job_store), tags=["Datasets"])
    app.include_router(create_chat_environments_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_skills_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_chat_changes_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_chat_pull_requests_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_chat_rewind_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_chat_share_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_shared_with_me_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_continuous_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(create_connectors_router(job_store=job_store), tags=["Connectors"])
    app.include_router(create_mcp_connections_router(), tags=["Connectors"])
    app.include_router(create_mcp_proxy_router(), tags=["Connectors"])
    app.include_router(create_saved_secrets_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_usage_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_user_preferences_router(), tags=["Settings"])
    app.include_router(create_agent_settings_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_app_theme_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_mods_router(job_store=job_store), tags=["Settings"])
    app.include_router(create_agent_tabs_router(job_store=job_store), tags=["Wizard"])
    app.include_router(create_telemetry_router(job_store=job_store), tags=["Telemetry"])
    app.include_router(create_wizard_router(), tags=["Wizard"])
    app.include_router(create_setup_draft_router(job_store=job_store), tags=["Wizard"])
    app.include_router(create_setup_draft_submit_router(job_store=job_store), tags=["Wizard"])
    app.include_router(create_hardening_router(job_store=job_store), tags=["Hardening"])
    app.include_router(create_workflows_router(job_store=job_store), tags=["Workflows"])
    app.include_router(
        create_submissions_router(job_store=job_store),
        tags=["Optimizations"],
    )
    app.include_router(create_analytics_router(job_store=job_store), tags=["Analytics"])
    app.include_router(
        create_optimizations_router(job_store=job_store, get_worker_ref=lambda: worker),
        tags=["Optimizations"],
    )
    app.include_router(create_share_router(job_store=job_store), tags=["Optimizations"])
    app.include_router(
        create_dashboard_router(job_store=job_store),
        tags=["Dashboard"],
    )
    app.include_router(
        create_optimizations_meta_router(job_store=job_store),
        tags=["Optimizations"],
    )

    # Mount FastMCP AFTER routers so agent_openapi() sees every agent route.
    # Only endpoints tagged "agent" are projected into tools; every
    # other REST route is unaffected. The sub-app handles Streamable HTTP
    # at POST /mcp. Tolerated import error so the backend still boots in
    # environments where the dep hasn't been reinstalled yet.
    try:
        mount_mcp_on_app(app)
    except ImportError as exc:
        logger.warning("FastMCP not available, skipping /mcp mount: %s", exc)
    mount_remote_mcp(
        app,
        job_store=job_store,
        get_worker=lambda: worker,
        extensions=[
            partial(register_repo_tools, job_store=job_store),
            register_route_tools(app),
        ],
    )
    # The CLI-control MCP server and its public address: the Mac's end, or the hosted end (off by default).
    if settings.local_mode:
        mount_cli_mcp(app, job_store=job_store)
        mount_tunnel(app, job_store=job_store)
    elif relay_enabled():
        mount_relay(app, job_store=job_store)

    return app
