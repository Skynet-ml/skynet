"""Shared utilities for Skynet load-test scenarios.

Submodules:
    auth: Mint signed bearer tokens accepted by ``get_authenticated_user``.
    metrics: Latency histograms, throughput counters, percentile helpers.
    payloads: Canonical run request builder pointed at the mock LM.
    runner: Async request driver returning a ``ScenarioResult``.
    db: Direct Postgres inspector for invariants the API does not expose.
    local_database: Guard that refuses a throwaway database on a server that is not local.
    reporter: Console + JSON renderers for ``ScenarioResult`` bundles.
"""
