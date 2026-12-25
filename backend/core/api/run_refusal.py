"""The refusal of a run before it starts, with each cause in words that are safe to show."""

from __future__ import annotations

from typing import Any

from ..billing.credential_safety import safe_failure_text
from ..i18n_en import t_en
from .errors import DomainError


def failure_reason(
    message: str | None, code: str | None = None, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Describe one cause of a refused run as a catalog entry that is safe to show.

    Args:
        message: The recorded English cause.
        code: The cause's own catalog key, if it has one.
        params: The parameters of ``code``.

    Returns:
        The ``key`` and ``params`` that a client words in its own locale. A
        cause without a key keeps its English text under a general key.
    """
    if code:
        safe = {
            name: safe_failure_text(value) if isinstance(value, str) else value
            for name, value in (params or {}).items()
        }
        return {"key": code, "params": safe}
    cause = safe_failure_text(message or "") or "The check gave no cause."
    return {"key": "workflow.validation_failed", "params": {"error": cause}}


def run_refused(failures: list[dict[str, Any]], *, status: int) -> DomainError:
    """Build the refusal of a run that names each cause (SKY-646, SKY-1442).

    Args:
        failures: The causes, from :func:`failure_reason`.
        status: HTTP status code to return.

    Returns:
        The error to raise. Its English ``detail`` names the causes too, for
        clients that do not read ``params``.
    """
    error = DomainError("submission.validation_failed", status=status, failures=failures)
    error.detail = " ".join(t_en(failure["key"], **failure["params"]) for failure in failures) or error.detail
    return error
