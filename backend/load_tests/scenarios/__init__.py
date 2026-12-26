"""Self-contained scenarios that run the current run path in process.

Each module exposes a ``run(config)`` function and an ``async def main()``
coroutine, each returning a :class:`load_tests.lib.metrics.ScenarioResult`. The
orchestrator invokes ``main`` of each module in series so each scenario sees a clean baseline.
"""
