"""The sandbox protocol moves whenever the request shape the image validates moves."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel

from core.models.blackbox import BlackboxRunRequest
from core.worker.sandbox_protocol import SANDBOX_PROTOCOL

# The image validates the request with its own copy of these models and
# silently drops a field it does not know: an image built before
# ``workspace.files`` existed ran every sample without the helper files and
# failed with ``ModuleNotFoundError``. Changing the shape therefore needs a
# protocol bump (so stale images are refused) and a new entry here. The image no
# longer parses the retired unified DSPy request (SKY-656), so only the
# black-box shape is pinned.
REQUEST_SHAPES: dict[int, dict[str, str]] = {
    4: {"blackbox": "0ad0fe1fd5d08de1"},
    5: {"blackbox": "bf4f97fca0d2c4be"},
    6: {"blackbox": "818f7a80756c22a5"},
    7: {"blackbox": "1f83ea232646c16c"},
    8: {"blackbox": "a14c37c4d43ab71b"},
    9: {"blackbox": "bdadc8fef05b52a2"},
    10: {"blackbox": "bd713b1948891fa7"},
    11: {"blackbox": "033ae0d643c915f4"},
    12: {"blackbox": "a896ba28b7bdbc7a"},
    13: {"blackbox": "b5878009b64947bc"},
    # target.repo.draft_files and draft_base: the setup draft's repository files and their base commit.
    14: {"blackbox": "6e0761a3f301b387"},
    # budget.stop_at_score left the request; the stop score is the snapshot's outcome target (SKY-691).
    15: {"blackbox": "05f352755db27ac1"},
    # The same request; the image writes the run end verdict of the outcome (SKY-692).
    16: {"blackbox": "05f352755db27ac1"},
    # target.repo.contract_source: where the run's ascent.toml comes from (SKY-693).
    17: {"blackbox": "f9cc6701c073a012"},
    # A proposer flag for a CLI that local mode filled in (SKY-753).
    18: {"blackbox": "21df1d4329719130"},
    # scorer.command_metric: a command [metric] entry needs no metric_code (SKY-738).
    19: {"blackbox": "3e02206ab3dc54ab"},
    # The same request; the image obeys the snapshot outcome's direction (SKY-750).
    20: {"blackbox": "3e02206ab3dc54ab"},
    # The same request; the image obeys the snapshot outcome's named-score directions (SKY-775).
    21: {"blackbox": "3e02206ab3dc54ab"},
    # The same request; every box gets the ASCENT_MODEL* and ASCENT_TASK names (SKY-776).
    22: {"blackbox": "3e02206ab3dc54ab"},
    # target.repo.provider "local" and target.repo.path: a folder on this computer (SKY-990).
    23: {"blackbox": "e87133d61d8c74a2"},
    # target.repo.draft_deleted: the folder files the setup shell deleted (SKY-997).
    24: {"blackbox": "d70b43449d3621dd"},
    # budget.max_scorer_runs and proposer.max_tool_calls became optional: a run may cap only dollars (SKY-1032).
    25: {"blackbox": "5bd66677ba7da53f"},
    # proposer.max_tool_calls, proposer.max_no_eval_seconds and deadline_seconds are gone (SKY-1034).
    26: {"blackbox": "96c0d042e2dc71a7"},
    # plan_shares: a This Mac run's shares of the CLI plans' weekly limits (SKY-1035).
    27: {"blackbox": "bc38818aef30a20c"},
    # source_dataset_id: a library dataset a repository run takes by reference (SKY-1060).
    28: {"blackbox": "39b885afaf30ff37"},
    # model provider_routing: OpenRouter provider routing for one model (SKY-961).
    29: {"blackbox": "332c968854a47b14"},
    # proposer harness default: Pi runs each candidate write as one harness step (SKY-1090).
    30: {"blackbox": "683fad59a4162a83"},
    # The ShinkaEvolve patch mix and patch attempt count left the settings (SKY-1113).
    31: {"blackbox": "8a1aac30d87b949c"},
    # The ShinkaEvolve editor setting left the settings (SKY-1121).
    32: {"blackbox": "9dcbc207e40156b3"},
    # plan_shares left the request: local runs cap at API list price instead (SKY-1144).
    33: {"blackbox": "3891d5ff08b013de"},
    # model cli_provider and the proposer CLI "antigravity": the Antigravity CLI runs a
    # This Mac model and the proposer on the Mac (SKY-1145).
    34: {"blackbox": "696c3e16d9723a70"},
    # is_private defaults to True. The re: entries in allowed_hosts (SKY-1174) change
    # only a validator, so they do not move this hash.
    35: {"blackbox": "cfb27310f8d5e580"},
    # split: the run's train, validation and test fractions (SKY-1196).
    36: {"blackbox": "98b09f9449b5c250"},
    # The subscription token source and model cli_provider left the request (SKY-1208).
    37: {"blackbox": "d1f6d3ca2ccb3a44"},
    # subscription_cli on model configs and the proposer, and task_subscription_cli on the request:
    # a Mac app run's CLI login (SKY-1217).
    38: {"blackbox": "6645724ed92669f3"},
    # The claude_code harness and the claude and codex subscription_cli values (SKY-1218).
    39: {"blackbox": "877317cf5b627e89"},
    # The proposer's host CLI fields left the request, and the proposer refuses unknown fields (SKY-1219).
    40: {"blackbox": "3a2e2815580d5d16"},
    # subscription_cli left the model configs and task_subscription_cli left the request (SKY-1247).
    41: {"blackbox": "6e060370fd3a0e10"},
    # The same request; the proposer's MCP route lists the account connectors (SKY-1236).
    42: {"blackbox": "6e060370fd3a0e10"},
    # The proposer's subscription_model, the CLI's own --model (SKY-1190).
    43: {"blackbox": "83dbcf0a7c9956dd"},
    # bitbucket left target.repo.provider (SKY-1322).
    44: {"blackbox": "ed0710230d6244f1"},
    # The proposer's CLI runs on the Mac: local_cli, subscription_effort, cli_setup and metric_model.
    45: {"blackbox": "038966ef6babcb3a"},
}


def _shape(node: Any) -> Any:
    """Drop the schema's prose so only fields, types and constraints remain.

    Args:
        node: A JSON-schema node.

    Returns:
        The node without descriptions, titles or examples.
    """
    if isinstance(node, dict):
        return {key: _shape(value) for key, value in node.items() if key not in ("description", "title", "examples")}
    if isinstance(node, list):
        return [_shape(value) for value in node]
    return node


def _digest(model: type[BaseModel]) -> str:
    """Return a short digest of a request model's validation shape.

    Args:
        model: The request model the image validates.

    Returns:
        The first 16 hex characters of the shape's SHA-256.
    """
    text = json.dumps(_shape(model.model_json_schema()), sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def test_request_shape_changes_bump_the_sandbox_protocol() -> None:
    """The current request shapes are the ones recorded for the current protocol."""
    current = {"blackbox": _digest(BlackboxRunRequest)}

    assert REQUEST_SHAPES.get(SANDBOX_PROTOCOL) == current, (
        "The sandbox request shape changed: bump SANDBOX_PROTOCOL and record "
        f"{current} for it, so images built before the change are refused instead of dropping fields."
    )
