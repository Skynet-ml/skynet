"""Add the models that a CLI's own list leaves out: the ids the user typed, and Claude's 1M context.

Ported in part from T3 Code (MIT, T3 Tools Inc.): its custom models, and the ``contextWindow``
option of its Claude catalog, which adds ``[1m]`` to the model id.
"""

from __future__ import annotations

from typing import Any

from . import cli_settings

LONG_CONTEXT_SUFFIX = "[1m]"
# The Claude models that run with 200K or 1M. Newer models always have 1M, and older ones 200K.
LONG_CONTEXT_MODELS = frozenset({"claude-opus-4-6", "claude-sonnet-4-6"})


def with_added_models(provider_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add the 1M rows and the user's typed models to one CLI's menu rows.

    Args:
        provider_id: The provider.
        rows: The rows of the CLI's own list; the first one is its default and stays first.

    Returns:
        The rows with the added ones. A CLI that listed nothing gets none, because it cannot run now.
    """
    if not rows:
        return rows
    added: list[dict[str, Any]] = []
    for row in rows:
        added.append(row)
        if provider_id == "claude-code" and row["value"].partition("/")[2] in LONG_CONTEXT_MODELS:
            added.append({**row, "value": row["value"] + LONG_CONTEXT_SUFFIX, "label": f"{row['label']} 1M"})
    known = {row["value"] for row in added}
    for model in cli_settings.value_for(provider_id, cli_settings.CUSTOM_MODELS["key"]) or []:
        value = f"{provider_id}/{model}"
        if value not in known:
            # Nothing tells what the model takes, so it offers no effort levels, no fast mode and no options.
            capabilities = [name for name in rows[0]["capabilities"] if name != "fast_mode"]
            bare = {"reasoning_efforts": [], "capabilities": capabilities, "options": []}
            added.append({**rows[0], **bare, "value": value, "label": model})
    return added
