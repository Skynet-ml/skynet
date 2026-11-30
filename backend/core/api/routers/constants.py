"""Status and type filters shared by the optimization router files.

These derive from the Pydantic :class:`~core.models.OptimizationStatus`
enum and the wire-level ``OPTIMIZATION_TYPE_*`` strings in
:mod:`core.constants`. Grouping them here keeps every router file in this
subpackage aligned on a single source of truth without forcing each one
to import :mod:`_helpers` for unrelated symbols.
"""

from __future__ import annotations

from ...constants import OPTIMIZATION_TYPE_BLACKBOX
from ...models import OptimizationStatus

TERMINAL_STATUSES = {
    OptimizationStatus.success,
    OptimizationStatus.failed,
    OptimizationStatus.cancelled,
    OptimizationStatus.stopped,
    # Paused is "terminal" in the lifecycle sense — no worker holds it and it has a
    # completed_at — but it is resumable (see ``is_resumable``). Grouping it here
    # keeps est-remaining and frontend active/terminal logic correct. The cancel
    # routes still accept a paused run (SKY-800).
    OptimizationStatus.paused,
}

# The statuses after which a run never runs again. A paused run resumes, so
# code that acts once at a run's end (the plan-share end log, the MCP
# ``terminal`` flag that ends a client's polling) leaves paused out.
FINAL_STATUSES = frozenset(status.value for status in TERMINAL_STATUSES - {OptimizationStatus.paused})

VALID_STATUSES = {s.value for s in OptimizationStatus}

VALID_OPTIMIZATION_TYPES = {OPTIMIZATION_TYPE_BLACKBOX}
