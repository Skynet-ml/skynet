"""The agent engine: which engine runs a local optimization proposer.

Hosted mode always runs on OpenRouter. Agent turns always keep their own
pick, and the model router runs it on an available OpenRouter route or
refuses it. In local mode an optimization proposer with no CLI pick runs on
the first ready engine CLI.
"""

from __future__ import annotations

from typing import Any, Literal, get_args

from ..config import settings
from ..local.cli_probe import CliStatus, probe_clis
from ..models.blackbox import BLACKBOX_HARNESS_CUSTOM

# Droid has no flag that skips the user's own config, hooks and MCP servers,
# so it cannot run like the hosted setup and is never an engine.
AgentEngine = Literal["openrouter", "codex", "claude", "antigravity"]
AGENT_ENGINES: tuple[AgentEngine, ...] = get_args(AgentEngine)
OPENROUTER_ENGINE: AgentEngine = "openrouter"


def _ready(status: CliStatus) -> bool:
    """Return whether a CLI can take an agent turn now.

    Args:
        status: The CLI's probe result.

    Returns:
        ``True`` when it is installed, new enough, not signed out and not capped.
    """
    return (
        status.path is not None
        and status.version_ok
        and status.logged_in is not False
        and status.rate_limited_until is None
    )


def default_agent_engine() -> AgentEngine | None:
    """Return the engine that runs agent turns.

    Returns:
        ``openrouter`` in hosted mode; in local mode the first ready engine
        CLI, or ``None`` when none is ready.
    """
    if not settings.local_mode:
        return OPENROUTER_ENGINE
    return next(
        (status.id for status in probe_clis(settings) if status.id in AGENT_ENGINES and _ready(status)),
        None,
    )


def effective_agent_engine(job_store: object | None, username: str) -> AgentEngine | None:
    """Return the engine the caller's agent turns run on.

    Args:
        job_store: Unused; old stored engine rows no longer apply.
        username: Unused; the engine is the same for every caller.

    Returns:
        The automatic pick (see :func:`default_agent_engine`).
    """
    return default_agent_engine()


def _turn_engine(job_store: object | None, username: str) -> AgentEngine | None:
    """Return the engine that runs a local agent turn or proposer with no pick.

    Args:
        job_store: Passed to :func:`effective_agent_engine`.
        username: The caller.

    Returns:
        The effective engine.
    """
    return effective_agent_engine(job_store, username)


def engine_agent_model(job_store: object | None, username: str, model: str | None) -> str | None:
    """Return an agent turn's model pick; no engine CLI fills an empty one.

    A turn no longer runs on a CLI login (SKY-1208), so the model router
    routes the pick as it is.

    Args:
        job_store: Unused; kept for the callers' signature.
        username: Unused; kept for the callers' signature.
        model: The request's raw ``model`` value.

    Returns:
        ``model`` unchanged.
    """
    return model


def fill_proposer_host_cli(job_store: object | None, username: str, payload: Any) -> None:
    """Run a local proposer with no CLI pick on the caller's engine CLI.

    Args:
        job_store: Passed to :func:`effective_agent_engine`.
        username: The caller.
        payload: A black-box (``proposer``) or unified (``optimizer.proposer``)
            request, mutated in place.
    """
    if not settings.local_mode:
        return
    proposer = getattr(payload, "proposer", None) or getattr(getattr(payload, "optimizer", None), "proposer", None)
    # An explicit pick wins, including an explicit null for the sandbox
    # proposer. A custom harness is the user's own command, which a host CLI
    # would replace. A filled-in CLI that a submit sends back with its mark
    # keeps the check's CLI, and stays filled in (SKY-753).
    if (
        proposer is None
        or "host_cli" in proposer.model_fields_set
        or proposer.host_cli is not None
        or proposer.harness == BLACKBOX_HARNESS_CUSTOM
    ):
        return
    engine = _turn_engine(job_store, username)
    if engine is not None and engine != OPENROUTER_ENGINE:
        proposer.host_cli = engine
        # Filled in, not picked: the stored request marks it, so a repository's
        # [proposer] entry still applies (SKY-753).
        proposer.model_fields_set.discard("host_cli")
