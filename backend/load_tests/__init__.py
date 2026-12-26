"""Skynet load tests of the current run path, in process (SKY-727).

Layout:
  - ``lib/``      Reusable helpers: metrics, reporter, local_database.
  - ``scenarios/`` One module per scenario (reference shapes, chaos gate,
    10,000-agent swarm).
  - ``run_all.py`` Orchestrator: run scenarios, emit reports.

Drive everything with ``python -m load_tests.run_all`` from ``backend/``.
"""
