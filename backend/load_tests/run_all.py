"""Load-test orchestrator: run scenarios → emit reports.

Default flow:

    cd backend
    .venv/bin/python -m load_tests.run_all

The SKY-727 scenarios (reference_shapes, chaos_gate, swarm_10k) run in
process with a mock model and local or fake boxes, so they need no server
and spend no money. ``--scenarios=A,B`` runs a subset, in the listed
order. The swarm runs only when named: its rate gate needs about 10,000
agents, and its default 1,000 agents always fail it:

    .venv/bin/python -m load_tests.run_all --scenarios=chaos_gate,swarm_10k --swarm-agents=10000

The swarm gate passes only on a throwaway Postgres and a local S3 server
such as MinIO, the backend that its target names. Set them in the
environment, never with a flag, so a database password stays off the
command line: ``LOAD_TEST_SWARM_DB_URL`` (the database name starts with
``loadtest``), ``LOAD_TEST_SWARM_S3_BUCKET`` and
``LOAD_TEST_SWARM_S3_ENDPOINT``.

Reports land in ``load_tests/results/<timestamp>.{json,md}`` and the
console renders one block per scenario as it finishes so a long run does
not feel silent.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from .lib.metrics import ScenarioMetrics, ScenarioResult
from .lib.reporter import print_result, write_json_report, write_markdown_report
from .scenarios import chaos_gate, reference_shapes, swarm_10k

ScenarioFn = Callable[[], Awaitable[ScenarioResult]]

_SCENARIOS: dict[str, ScenarioFn] = {
    "reference_shapes": reference_shapes.main,
    "chaos_gate": chaos_gate.main,
    "swarm_10k": swarm_10k.main,
}

# The swarm runs only when named: below about 3,000 agents it cannot offer its target rate, so its default
# 1,000 agents would fail every default run.
_OPT_IN_SCENARIOS = frozenset({"swarm_10k"})
_DEFAULT_SCENARIOS = [name for name in _SCENARIOS if name not in _OPT_IN_SCENARIOS]

# Each flag sets the environment variable that its scenario reads, so the scenario also runs alone.
_SCENARIO_KNOBS = (
    (
        "--shape-rounds",
        "LOAD_TEST_SHAPE_ROUNDS",
        "model rounds of each shape run, for reference_shapes and for chaos_gate"
        " (default: 2 for reference_shapes, 4 for chaos_gate)",
    ),
    ("--box-image", "LOAD_TEST_BOX_IMAGE", "local Docker image id for the shape boxes (default: local subprocesses)"),
    ("--chaos-runs-per-shape", "LOAD_TEST_CHAOS_RUNS_PER_SHAPE", "chaos gate runs of each shape (default: 3)"),
    ("--chaos-seed", "LOAD_TEST_CHAOS_SEED", "chaos job random seed (default: 727)"),
    ("--swarm-agents", "LOAD_TEST_SWARM_AGENTS", "swarm agents (default: 1000; the capacity target is 10000)"),
    (
        "--swarm-steps-per-agent",
        "LOAD_TEST_SWARM_STEPS_PER_AGENT",
        f"swarm steps of each agent, at least {swarm_10k.MIN_STEPS_PER_AGENT} (default: 10)",
    ),
    (
        "--swarm-shards",
        "LOAD_TEST_SWARM_SHARDS",
        "step-log shards of the swarm's gated pass, one OS process each"
        f" (default: one for each {swarm_10k.AGENTS_PER_SHARD} agents, 2 to {swarm_10k.MAX_SHARDS})",
    ),
)


def _parse_args() -> argparse.Namespace:
    """Parse CLI flags for the orchestrator.

    Returns:
        The parsed :class:`argparse.Namespace` carrying every knob.
    """
    parser = argparse.ArgumentParser(
        description="Skynet load-test orchestrator",
        epilog=(
            "swarm_10k reads its throwaway Postgres URL only from LOAD_TEST_SWARM_DB_URL, so a password stays off"
            " the command line, and its local S3 bucket from LOAD_TEST_SWARM_S3_BUCKET and"
            " LOAD_TEST_SWARM_S3_ENDPOINT. Its gate passes only on that backend."
        ),
    )
    parser.add_argument(
        "--scenarios",
        default=",".join(_DEFAULT_SCENARIOS),
        help=(
            f"Comma-separated scenario list from: {', '.join(_SCENARIOS)}"
            f" (default: all but {', '.join(sorted(_OPT_IN_SCENARIOS))}, in this order)"
        ),
    )
    parser.add_argument(
        "--results-dir",
        default=os.environ.get("LOAD_TEST_RESULTS_DIR", str(Path(__file__).resolve().parent / "results")),
        help="Directory the orchestrator writes JSON + Markdown reports to",
    )
    for flag, env_name, text in _SCENARIO_KNOBS:
        parser.add_argument(flag, dest=env_name, metavar="VALUE", default=None, help=f"{text}; sets {env_name}")
    return parser.parse_args()


def _ensure_env(args: argparse.Namespace) -> None:
    """Set the environment variable of each knob flag that the command line gives.

    Args:
        args: Parsed orchestrator args.
    """
    for _, env_name, _ in _SCENARIO_KNOBS:
        value = getattr(args, env_name)
        if value is not None:
            os.environ[env_name] = value


async def _run_scenarios(names: list[str]) -> list[ScenarioResult]:
    """Run each scenario serially and print its result as it finishes.

    Args:
        names: Scenario names to run; :func:`_async_main` refuses a name that is not in :data:`_SCENARIOS` first.

    Returns:
        The collected :class:`ScenarioResult` objects in run order. A scenario that raises an ``Exception``, such as
        a ``ValueError`` for a bad knob value, gives a failed result with the error text.
    """
    results: list[ScenarioResult] = []
    for name in names:
        print(f"\n[loadtest] running scenario: {name}")
        try:
            result = await _SCENARIOS[name]()
        except Exception as exc:
            # Like a failed run row: one scenario's error fails only that scenario, so the report keeps the others.
            error = f"{type(exc).__name__}: {exc}"
            print(f"[loadtest] scenario {name} raised {error}", file=sys.stderr)
            result = ScenarioMetrics(name).finish()
            result.extras = {"error": error}
            result.slo_passed = False
            result.slo_violations = [f"scenario raised {error}"]
        results.append(result)
    return results


def _write_reports(results: list[ScenarioResult], results_dir: Path) -> tuple[Path, Path]:
    """Write the JSON + Markdown reports and return both paths.

    Args:
        results: Scenario results collected during this run.
        results_dir: Directory the reports are written to.

    Returns:
        ``(json_path, markdown_path)`` so the orchestrator can echo them.
    """
    timestamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    json_path = write_json_report(results, results_dir / f"{timestamp}.json")
    md_path = write_markdown_report(results, results_dir / f"{timestamp}.md")
    return json_path, md_path


async def _async_main() -> int:
    """Orchestrator entrypoint coroutine.

    Returns:
        Process exit code: ``0`` when every SLO gate passes, ``2`` for an unknown scenario name, otherwise ``1``.
    """
    args = _parse_args()
    _ensure_env(args)
    names = [name.strip() for name in args.scenarios.split(",") if name.strip()]
    # Refuse a typo before the first scenario, because a scenario can run for minutes.
    unknown = [name for name in names if name not in _SCENARIOS]
    if unknown:
        print(
            f"[loadtest] unknown scenario(s): {', '.join(unknown)}; choose from: {', '.join(_SCENARIOS)}",
            file=sys.stderr,
        )
        return 2
    results = await _run_scenarios(names)

    if not results:
        print("[loadtest] no scenarios ran; nothing to report")
        return 1

    for result in results:
        print_result(result)

    results_dir = Path(args.results_dir)
    json_path, md_path = _write_reports(results, results_dir)
    print(f"\n[loadtest] wrote {json_path}")
    print(f"[loadtest] wrote {md_path}")
    failed = [result for result in results if result.slo_passed is False]
    if failed:
        names = ", ".join(result.name for result in failed)
        print(f"[loadtest] RELEASE GATE FAILED: {names}")
        return 1
    return 0


def main() -> int:
    """Synchronous entrypoint used by ``python -m load_tests.run_all``.

    Returns:
        The orchestrator exit code.
    """
    try:
        return asyncio.run(_async_main())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
