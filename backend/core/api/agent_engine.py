"""The agent engine: the model pick of agent turns, and the CLI subscription check of runs.

Agent turns always keep their own pick, and the model router runs it on an
available OpenRouter route or refuses it. The proposer and the metric model of
a local run can use the user's own CLI on this Mac, with the sign-in that the
user's chats use (SKY-1217).
"""

from __future__ import annotations

from typing import Any

from ..config import settings
from ..exceptions import AppError
from ..local.cli_turn_runner import default_model
from ..local.run_clis import cli_problem
from ..models.blackbox import BOX_LOGIN_RETIRED, BlackboxMetricModel, BlackboxRunRequest
from ..service_gateway.optimization.unified.metric_model import cli_metric_model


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


def check_subscription_clis(payload: Any) -> None:
    """Refuse a run whose CLI cannot do its work on this Mac.

    Args:
        payload: A black-box (``proposer``) or unified (``optimizer.proposer``) request.

    Raises:
        AppError: 422 when the proposer or the metric model names a CLI that the run cannot use.
    """
    proposer: Any = getattr(payload, "proposer", None) or getattr(getattr(payload, "optimizer", None), "proposer", None)
    cli = getattr(proposer, "subscription_cli", None)
    metric_model = getattr(payload, "metric_model", None)
    problem = None
    if not settings.local_mode:
        if cli is not None or metric_model is not None:
            problem = "A CLI subscription runs only in the desktop app."
    elif cli is not None and proposer.uses_box_login:
        problem = BOX_LOGIN_RETIRED
    elif cli is not None:
        problem = cli_problem(cli, proposer.cli_setup)
    if problem is None and metric_model is not None:
        problem = cli_problem(metric_model.cli)
    if problem is not None:
        raise AppError(problem, status_code=422, error_code="SUBSCRIPTION_CLI_UNAVAILABLE")


def pin_default_cli_models(payload: BlackboxRunRequest) -> None:
    """Write the default model of a run's CLIs into the run, when the CLI cannot start without a model id.

    The run then records the model it uses, and a resume uses the same one.

    Args:
        payload: The checked run request, changed in place.

    Raises:
        AppError: 422 when a CLI does not name its default model.
    """
    if not settings.local_mode:
        return
    proposer = payload.proposer
    metric = cli_metric_model(
        payload.model_dump(include={"metric_model", "proposer", "scorer", "reflection_model_settings"}, by_alias=True)
    )
    try:
        if proposer.subscription_cli and proposer.subscription_model is None:
            proposer.subscription_model = default_model(proposer.subscription_cli)
        if metric is not None and metric[1] is None and (model := default_model(metric[0])):
            payload.metric_model = BlackboxMetricModel(cli=metric[0], model=model)
    except ValueError as exc:
        raise AppError(str(exc), status_code=422, error_code="SUBSCRIPTION_CLI_UNAVAILABLE") from exc
