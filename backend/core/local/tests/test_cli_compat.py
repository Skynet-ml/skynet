"""Tests for the known version ranges of the host CLIs."""

from __future__ import annotations

import pytest

from .. import cli_compat


@pytest.mark.parametrize(
    ("provider_id", "version", "status"),
    [
        ("codex-cli", "0.148.9", "broken"),
        ("codex-cli", "0.149.0", "unsupported"),
        ("codex-cli", "0.156.0", None),
        ("codex-cli", "0.148.0-alpha.1", None),
        ("claude-code", "2.1.110", "unsupported"),
        ("claude-code", "2.1.111", "limited"),
        ("claude-code", "2.1.280", None),
        ("opencode", "1.14.18-beta", "broken"),
        ("opencode", "1.99.0", "limited"),
        ("opencode", "2.0.17", "unsupported"),
        ("antigravity", "1.5.0", "broken"),
        ("antigravity", "2.0.0", None),
        ("pi", "0.84.2", "broken"),
        ("fx", "0.0.12", "unsupported"),
        ("muse", "1.0.0", None),
        ("copilot", "0.0.1", None),
        ("codex-cli", None, None),
    ],
)
def test_ranges(provider_id: str, version: str | None, status: str | None) -> None:
    """Each range has its status, and an unknown version has none."""
    found = cli_compat.problem(provider_id, version)
    assert (found and found["status"]) == status
    assert cli_compat.blocks_update(provider_id, version) == (status in ("broken", "unsupported"))
