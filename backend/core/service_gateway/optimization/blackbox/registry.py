"""Publish pinned engine contracts and managed execution availability.

Every production proposer runs inside Vercel.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ....exceptions import ServiceError
from ....models.blackbox import (
    BLACKBOX_ENGINE_AUTORESEARCH,
    BLACKBOX_ENGINE_BEST_OF_N,
    BLACKBOX_ENGINE_GEPA,
    BLACKBOX_ENGINE_SHINKA_EVOLVE,
)
from . import loop_tools
from .autoresearch import AutoResearchEngine
from .programs import best_of_n, gepa
from .protocol import Engine, EngineContext, Task
from .sdk_runner import ProgramEngine
from .shinka_evolve import ShinkaEvolveEngine

_NO_SANDBOX_REASON = "Agent sandboxes are not configured on this deployment."


@dataclass(frozen=True)
class EngineCapabilities:
    """What the deployment and the job offer the engines.

    ``sandbox`` says whether agent sandboxes can be created here (with
    ``sandbox_reason`` explaining why not).
    """

    sandbox: bool = False
    sandbox_reason: str | None = None
    proposer_available: bool = False
    proposer_reason: str | None = None


NO_CAPABILITIES = EngineCapabilities()


@dataclass(frozen=True)
class EngineSpec:
    """Catalog entry for one engine."""

    id: str
    label: str
    description: str
    factory: Callable[[], Engine] | None = None
    unavailable_reason: str | None = None
    requires_sandbox: bool = False
    requires_proposer: bool = False
    checkpoint_recovery_supported: bool = False

    def unavailable_reason_for(self, caps: EngineCapabilities) -> str | None:
        """Explain why the engine cannot run for ``caps``, or return ``None`` when it can.

        Args:
            caps: What the deployment and the job offer.

        Returns:
            A user-facing reason, or ``None`` when the engine is runnable.
        """
        if self.factory is None:
            return self.unavailable_reason
        if self.requires_proposer and not caps.proposer_available:
            return caps.proposer_reason or "The upstream proposer runtime is not configured on this deployment."
        if self.requires_sandbox and not caps.sandbox:
            return caps.sandbox_reason or _NO_SANDBOX_REASON
        return None

    def available_for(self, caps: EngineCapabilities) -> bool:
        """Return True when the engine can run for ``caps``.

        Args:
            caps: What the deployment and the job offer.

        Returns:
            Whether :meth:`unavailable_reason_for` is ``None``.
        """
        return self.unavailable_reason_for(caps) is None


def _gepa_settings(task: Task, ctx: EngineContext) -> dict[str, Any]:
    """Give the GEPA program its state folder, seed and Proposer cost limit.

    Args:
        task: The run's task.
        ctx: The run's engine context.

    Returns:
        The program's extra input keys.

    Raises:
        ServiceError: When a repository run names a proposer setting that the Proposer step does not run.
    """
    options = ctx.native_options
    if options is not None and options.repo is not None:
        # A setting that the run would drop fails the run before GEPA pays to score the seed.
        loop_tools.refuse_unsupported_proposer(options, "GEPA", file_proposer=True)
    return {"run_dir": ctx.run_dir, "seed": ctx.seed, "proposer_budget_usd": ctx.proposer_token_budget_usd}


def _best_of_n_settings(task: Task, ctx: EngineContext) -> dict[str, Any]:
    """Refuse a Best-of-N run with named parts.

    Args:
        task: The run's task.
        ctx: The run's engine context.

    Returns:
        No extra input keys.

    Raises:
        ServiceError: When the task's starting point has named parts.
    """
    if not task.str_mode:
        raise ServiceError("Best-of-N supports text starting points only.")
    return {}


def _gepa() -> Engine:
    """Build the GEPA engine: the GEPA program on the optimizer SDK.

    Returns:
        The engine.
    """
    return ProgramEngine(BLACKBOX_ENGINE_GEPA, gepa.optimize, settings=_gepa_settings)


def _best_of_n() -> Engine:
    """Build the Best-of-N engine: the Best-of-N program on the optimizer SDK.

    Returns:
        The engine.
    """
    return ProgramEngine(BLACKBOX_ENGINE_BEST_OF_N, best_of_n.optimize, settings=_best_of_n_settings)


ENGINES: dict[str, EngineSpec] = {
    BLACKBOX_ENGINE_GEPA: EngineSpec(
        id=BLACKBOX_ENGINE_GEPA,
        label="GEPA",
        description="Reflective evolution with a Pareto front of versions.",
        factory=_gepa,
        checkpoint_recovery_supported=True,
    ),
    BLACKBOX_ENGINE_BEST_OF_N: EngineSpec(
        id=BLACKBOX_ENGINE_BEST_OF_N,
        label="Best-of-N",
        description="Independent proposals from the reflection model; keep the best.",
        factory=_best_of_n,
    ),
    BLACKBOX_ENGINE_AUTORESEARCH: EngineSpec(
        id=BLACKBOX_ENGINE_AUTORESEARCH,
        label="AutoResearch",
        description="A coding agent runs research rounds over a Pareto frontier of versions.",
        factory=AutoResearchEngine,
        requires_proposer=True,
    ),
    BLACKBOX_ENGINE_SHINKA_EVOLVE: EngineSpec(
        id=BLACKBOX_ENGINE_SHINKA_EVOLVE,
        label="ShinkaEvolve",
        description="Evolves many versions in parallel islands and learns which models improve them most.",
        factory=ShinkaEvolveEngine,
        requires_proposer=True,
    ),
}


def available_engine_ids(caps: EngineCapabilities = NO_CAPABILITIES) -> list[str]:
    """Return the ids of engines that can run for ``caps``, in catalog order.

    Args:
        caps: What the deployment and the job offer.

    Returns:
        Runnable engine ids.
    """
    return [spec.id for spec in ENGINES.values() if spec.available_for(caps)]


def get_engine(engine_id: str, caps: EngineCapabilities = NO_CAPABILITIES) -> Engine:
    """Instantiate the engine registered under ``engine_id``.

    Args:
        engine_id: Catalog id such as ``"gepa"``.
        caps: What the deployment and the job offer.

    Returns:
        A fresh engine instance.

    Raises:
        ServiceError: When the id is unknown or the engine cannot run for ``caps``.
    """
    spec = ENGINES.get(engine_id)
    if spec is None:
        raise ServiceError(f"Unknown engine '{engine_id}'. Available engines: {', '.join(available_engine_ids(caps))}.")
    reason = spec.unavailable_reason_for(caps)
    if reason is not None or spec.factory is None:
        raise ServiceError(f"Engine '{engine_id}' is not available: {reason}")
    return spec.factory()
