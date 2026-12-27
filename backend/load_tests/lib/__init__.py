"""Shared utilities for Skynet load-test scenarios.

Submodules:
    metrics: Latency histograms, throughput counters, percentile helpers.
    local_database: Guard that refuses a throwaway database on a server that is not local.
    reporter: Console + JSON renderers for ``ScenarioResult`` bundles.
"""
