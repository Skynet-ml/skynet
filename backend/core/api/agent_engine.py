"""The agent engine: the model pick of agent turns, and the CLI subscription check of runs.

Agent turns always keep their own pick, and the model router runs it on an
available OpenRouter route or refuses it. A proposer or task model on a CLI
subscription runs only in the Mac app's Apple container boxes, with a
signed-in login folder (SKY-1217).
"""

from __future__ import annotations

from typing import Any

from ..config import settings
from ..exceptions import AppError
from ..local.cli_login_folders import login_state
from ..sandbox.bridge import default_provider

# The one provider whose boxes can mount a login folder (SKY-1215).
SUBSCRIPTION_PROVIDER = "apple_container"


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


def _refuse_unusable_subscription(proposer: Any, payload: Any) -> None:
    """Refuse a CLI subscription that this run's boxes cannot use.

    Args:
        proposer: The request's proposer, or ``None``.
        payload: The request, with its ``task_subscription_cli`` and ``sandbox_provider`` when it has them.

    Raises:
        AppError: 422 when the run is not local, its provider is not
            ``apple_container``, or the CLI's login folder is not signed in.
    """
    clis = {
        cli
        for cli in (getattr(proposer, "subscription_cli", None), getattr(payload, "task_subscription_cli", None))
        if cli is not None
    }
    if not clis:
        return
    if not settings.local_mode:
        problem = "A CLI subscription runs only in the Mac app."
    elif (getattr(payload, "sandbox_provider", None) or default_provider(settings)) != SUBSCRIPTION_PROVIDER:
        problem = f"A CLI subscription runs only in {SUBSCRIPTION_PROVIDER} boxes."
    else:
        signed_out = sorted(cli for cli in clis if login_state(cli, settings)["status"] != "signed_in")
        if not signed_out:
            return
        problem = f"Sign in to {', '.join(signed_out)} in the Mac app before a run uses its subscription."
    raise AppError(problem, status_code=422, error_code="SUBSCRIPTION_CLI_UNAVAILABLE")


def check_subscription_clis(payload: Any) -> None:
    """Refuse a proposer or task model on a CLI subscription that the run cannot use.

    Args:
        payload: A black-box (``proposer``) or unified (``optimizer.proposer``) request.

    Raises:
        AppError: 422 when the request names a CLI subscription that the run cannot use.
    """
    proposer = getattr(payload, "proposer", None) or getattr(getattr(payload, "optimizer", None), "proposer", None)
    _refuse_unusable_subscription(proposer, payload)
