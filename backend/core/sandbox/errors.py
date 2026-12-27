"""Sandbox error groups, phase timeout errors and the error classifier.

Adapted from Harbor (harbor-framework/harbor), Apache-2.0: the groups come
from ``harbor/error_policy.py``. Changes: one class for each group instead of
one class for each provider error, one class for each phase timeout, and
:func:`classify` returns ``None`` for an unknown error so that the retry
policy never retries it by default (SKY-406 D10). Skynet's billing errors
map to the no-retry group.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar

from .environment import HealthcheckError


class Grading(StrEnum):
    """Say how a failed attempt counts when Skynet grades the trial."""

    EXCLUDED = "excluded"
    FAILED = "failed"
    REWARD = "reward"


class ErrorGroup(StrEnum):
    """Name the five groups of the error policy table."""

    INFRA = "infra"
    TRANSIENT = "transient"
    REJECTED = "rejected"
    FATAL = "fatal"
    RUN_OUTCOME = "run_outcome"


@dataclass(frozen=True)
class GroupRule:
    """Hold whether an error group can retry and how its attempt counts."""

    retryable: bool
    grading: Grading


GROUP_RULES: dict[ErrorGroup, GroupRule] = {
    ErrorGroup.INFRA: GroupRule(retryable=True, grading=Grading.EXCLUDED),
    ErrorGroup.TRANSIENT: GroupRule(retryable=True, grading=Grading.FAILED),
    ErrorGroup.REJECTED: GroupRule(retryable=False, grading=Grading.FAILED),
    ErrorGroup.FATAL: GroupRule(retryable=False, grading=Grading.EXCLUDED),
    ErrorGroup.RUN_OUTCOME: GroupRule(retryable=False, grading=Grading.REWARD),
}

# Matched by module and name, not by import: ``core.billing`` imports Stripe,
# SQLAlchemy and the storage models, and the sandbox package must stay a leaf.
_BILLING_MODULE_PREFIX = "core.billing"
_BILLING_ERROR_NAMES = frozenset(
    {"BudgetError", "UsagePendingError", "UnpricedOperationError", "OperationCompletedError"}
)


class SandboxError(Exception):
    """Base class for every sandbox error that carries an error group."""

    group: ClassVar[ErrorGroup]


class SandboxInfraError(SandboxError):
    """Report an infra failure: start timeout, build, healthcheck or OOM."""

    group = ErrorGroup.INFRA


class KillUnconfirmedError(SandboxInfraError):
    """Report that nothing proved the end of a cancelled command's processes.

    It is the cause of the ``CancelledError`` that ``exec`` raises then.
    """


class SandboxTransientError(SandboxError):
    """Report a transient provider failure: rate limit, 5xx or connection."""

    group = ErrorGroup.TRANSIENT


class SandboxRejectedError(SandboxError):
    """Report a rejected request: bad request, budget exceeded or verifier timeout."""

    group = ErrorGroup.REJECTED


class SandboxFatalError(SandboxError):
    """Report a fatal failure: auth, not found, scope, missing extra or cancel."""

    group = ErrorGroup.FATAL


class SandboxRunOutcomeError(SandboxError):
    """Report a run outcome: agent timeout, non-zero exit or context window."""

    group = ErrorGroup.RUN_OUTCOME


class PhaseTimeoutError(SandboxError):
    """Base class for a phase that ran past its timeout."""

    phase: ClassVar[str]

    def __init__(self, seconds: float) -> None:
        """Store the timeout that the phase ran past.

        Args:
            seconds: The effective timeout of the phase, in seconds.
        """
        super().__init__(f"{self.phase} phase timed out after {seconds:g} s")
        self.seconds = seconds

    def __reduce__(self) -> tuple[type[PhaseTimeoutError], tuple[float]]:
        """Rebuild the error from its timeout for pickle and copy.

        The default reduce passes the formatted message back to ``__init__``
        as ``seconds``, which fails.

        Returns:
            The error class and the ``seconds`` argument.
        """
        return (type(self), (self.seconds,))


class StartTimeoutError(PhaseTimeoutError, SandboxInfraError):
    """Report that the sandbox did not start in time."""

    phase = "start"


# Harbor has no setup row in its table. Setup installs the workload before
# the run starts, so a timeout there is an infra failure like a build.
class SetupTimeoutError(PhaseTimeoutError, SandboxInfraError):
    """Report that the workload setup did not finish in time."""

    phase = "setup"


class RunTimeoutError(PhaseTimeoutError, SandboxRunOutcomeError):
    """Report that the agent run did not finish in time."""

    phase = "run"


class ScoreTimeoutError(PhaseTimeoutError, SandboxRejectedError):
    """Report that the scorer did not finish in time."""

    phase = "score"


def is_billing_error(exc: BaseException) -> bool:
    """Say whether an error is one of Skynet's budget errors.

    Args:
        exc: The error to check.

    Returns:
        True when a class in the error's MRO is ``BudgetError``,
        ``UsagePendingError``, ``UnpricedOperationError`` or
        ``OperationCompletedError`` from ``core.billing``.
    """
    return any(
        cls.__name__ in _BILLING_ERROR_NAMES and cls.__module__.startswith(_BILLING_MODULE_PREFIX)
        for cls in type(exc).__mro__
    )


def classify(exc: BaseException) -> ErrorGroup | None:
    """Find the error group of an error.

    Args:
        exc: The error to classify.

    Returns:
        The error group, or ``None`` when the error is unknown.
    """
    if isinstance(exc, SandboxError):
        # The base classes SandboxError and PhaseTimeoutError set no group, so
        # they stay unknown.
        return getattr(exc, "group", None)
    if is_billing_error(exc):
        return ErrorGroup.REJECTED
    if isinstance(exc, asyncio.CancelledError):
        return ErrorGroup.FATAL
    if isinstance(exc, HealthcheckError):
        return ErrorGroup.INFRA
    return None


def sandbox_api_error(error: BaseException) -> BaseException | None:
    """Find the Vercel SDK's ``SandboxApiError`` in an error's cause chain.

    The class is matched by name and module, so the backend does not load the
    Vercel SDK for this check.

    Args:
        error: The error to check.

    Returns:
        The first API error with an integer HTTP status, raw or as a cause at any depth, or ``None``.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(getattr(current, "status_code", None), int) and any(
            cls.__name__ == "SandboxApiError" and cls.__module__.startswith("vercel.") for cls in type(current).__mro__
        ):
            return current
        current = current.__cause__
    return None


def program_refused(error: BaseException) -> bool:
    """Tell whether the provider refused a command because the image lacks its program.

    Vercel answers with a 400 ``executable_not_found`` error when the image has
    no sudo (checked on a real box), and so also when it has no setpriv, the
    first program of every box-user command. Other providers start commands with no such
    program, and the bridge turns their refusals into ``ServiceError``, so they
    have no image refusal to match.

    Args:
        error: The error that the command raised.

    Returns:
        ``True`` for Vercel's ``executable_not_found`` answer.
    """
    api = sandbox_api_error(error)
    return getattr(api, "status_code", None) == 400 and getattr(api, "code", None) == "executable_not_found"


def is_temporary_provider_error(error: BaseException) -> bool:
    """Say whether the sandbox provider failed for a reason a retry can pass.

    Args:
        error: The error to check.

    Returns:
        True for a ``SandboxTransientError``, and for a sandbox API answer of
        429 or 5xx anywhere in the cause chain.
    """
    if isinstance(error, SandboxTransientError):
        return True
    api = sandbox_api_error(error)
    return api is not None and (api.status_code == 429 or api.status_code >= 500)  # type: ignore[attr-defined]


def is_snapshot_unusable(error: BaseException) -> bool:
    """Say whether the sandbox provider refused a start because of what the box starts from.

    Args:
        error: The error of the start.

    Returns:
        True only for an answer of the provider that says that the snapshot is
        gone or cannot be used. A timeout, a lost connection, a rate limit, a
        refused token and an outage say nothing about the snapshot.
    """
    api = sandbox_api_error(error)
    return api is not None and getattr(api, "status_code", None) in {400, 404, 410, 422}
