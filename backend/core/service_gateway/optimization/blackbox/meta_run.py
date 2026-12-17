"""Run an optimizer program as the candidate of a meta-run, behind a flag that ships off (SKY-1295).

In a meta-run the candidate is an optimizer program, and its score is what the program reaches on the run's task.
Each program runs on its own lane of the run's eval server, with a hard budget of scorer calls. The lane refuses
the first call past that budget, so a program cannot spend more, whatever its code does.

The flag is :data:`META_RUN_ENABLED`. It is off, and no setting turns it on: a meta-run job is refused before any
work. Turning it on is a separate, reviewed change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ....exceptions import ServiceError
from .protocol import BudgetExhaustedError, EngineContext, EvalServer, Result, Task
from .sdk_runner import Program, StepRunner, WorkerSdk, program_result

META_RUN_ENABLED = False


class MetaRunDisabledError(ServiceError):
    """Report a meta-run job while the meta-run flag is off."""


@dataclass(frozen=True)
class MetaRunOutcome:
    """What one program reached inside its hard budget."""

    result: Result
    scorer_runs: int
    stopped_on_budget: bool


def run_program_candidate(
    program: Program, task: Task, server: EvalServer, ctx: EngineContext, *, hard_budget: int
) -> MetaRunOutcome:
    """Run one optimizer program on a lane with a hard scorer budget.

    Args:
        program: The candidate program's ``optimize(sdk)``.
        task: The run's task.
        server: The run's eval server; the lane counts against it too.
        ctx: The run's engine context.
        hard_budget: The most scorer calls the program may make.

    Returns:
        The program's best version, the scorer calls it made and whether the budget stopped it.

    Raises:
        MetaRunDisabledError: When :data:`META_RUN_ENABLED` is off.
        ValueError: When ``hard_budget`` is not above 0.
    """
    if not META_RUN_ENABLED:
        raise MetaRunDisabledError("Meta-runs are off on this deployment.")
    if hard_budget <= 0:
        raise ValueError("A meta-run program needs a hard budget above 0.")
    lane = server.lane(hard_budget)
    runner = StepRunner(task, lane, ctx)
    output: Any = None
    stopped = False
    try:
        output = program(WorkerSdk(runner))
    except BudgetExhaustedError:
        stopped = True
    return MetaRunOutcome(result=program_result(runner, output), scorer_runs=lane.used, stopped_on_budget=stopped)
