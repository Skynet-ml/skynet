"""Tests for the upkeep calls of the chat engine: clean-up, worktree settings, background activity and own prices."""

from __future__ import annotations

from typing import Any

import pytest

from ...local.t3.client import T3EngineError
from ...local.t3.upkeep import check_upkeep
from ..routers import local_engine

_PRICE = {"input": 1, "output": 2.5, "cacheRead": None, "cacheWrite": 0}
_CUSTOM = {
    "level": "custom",
    "policy": "balanced",
    "gitFetchSeconds": 0,
    "accountCheckSeconds": 300,
    "powerCheckSeconds": 30,
    "idlePowerCheckSeconds": 120,
    "pauseWhenLocked": True,
    "pauseOnLowPower": True,
    "pauseOnClientLowPower": True,
    "pauseOnBattery": False,
}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("worktrees/settings", []),
        ("worktrees/changeSettings", [{"directory": "", "startFromRemote": True, "submodules": None}]),
        ("worktrees/changeSettings", [{"directory": "~/trees"}]),
        ("worktrees/layoutCommands", ["/p"]),
        ("worktrees/approveLayoutCommand", [{"folder": "/p", "kind": "create", "command": "make tree"}]),
        ("worktrees/approveLayoutCommand", [{"folder": "/p", "kind": "remove", "command": None}]),
        ("keepAwake/activity", []),
        ("keepAwake/setActivity", [{"level": "performance"}]),
        ("keepAwake/setActivity", [_CUSTOM]),
        ("keepAwake/seen", [{"window": "w1", "visible": True, "focused": False, "active": True}]),
        (
            "keepAwake/seen",
            [{"window": "w1", "visible": True, "focused": False, "active": True, "lowPower": False}],
        ),
        ("keepAwake/lastFreeze", []),
        ("keepAwake/load", []),
        ("usage/prices", []),
        ("usage/setPrice", [{"model": "m", "price": _PRICE}]),
        ("usage/setPrice", [{"model": "m", "price": None}]),
        ("usage/setName", [{"model": "m", "countAs": "n"}]),
        ("usageSources/list", []),
        ("usageSources/refresh", []),
        ("usageSources/save", [{"kind": "http", "url": "http://127.0.0.1:9/quota?a=1"}]),
        ("usageSources/save", [{"id": "s", "name": "", "kind": "cliproxy", "url": "http://127.0.0.1:9", "key": "k"}]),
        ("usageSources/setEnabled", ["s", False]),
        ("usageSources/remove", ["s"]),
        ("usageSources/redeemReset", ["s", "a", "c"]),
        ("storage/cleanup", []),
        ("storage/changeCleanup", [{"worktreeSettledAfterDays": 0, "logsAfterDays": None, "worktreeOnMerge": True}]),
        ("storage/changeCleanup", [{"oldToolCalls": True}]),
        ("storage/runCleanup", []),
        ("storage/lastCleanup", []),
    ],
)
def test_a_right_call_passes(method: str, args: list[Any]) -> None:
    """The route lets each upkeep call of the settings page through."""
    group, name = method.split("/")
    assert name in local_engine._CALLS[group]
    check_upkeep(group, name, args)


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("worktrees/changeSettings", [{"directory": "trees"}]),
        ("worktrees/changeSettings", [{"directory": "/a\n/b"}]),
        ("worktrees/changeSettings", [{"submodules": "all"}]),
        ("worktrees/changeSettings", [{"submodules": []}]),
        ("worktrees/changeSettings", [{"defaultThreadEnvMode": "local"}]),
        ("worktrees/approveLayoutCommand", [{"folder": "/p", "kind": "run", "command": "x"}]),
        ("worktrees/approveLayoutCommand", [{"folder": "/p", "kind": "create"}]),
        ("keepAwake/setActivity", [{"level": "custom"}]),
        ("keepAwake/setActivity", [{"level": "fast"}]),
        ("keepAwake/setActivity", [{**_CUSTOM, "pauseOnBattery": 1}]),
        ("keepAwake/seen", [{"window": "", "visible": True, "focused": False, "active": True}]),
        ("keepAwake/seen", [{"window": "w1", "visible": "yes", "focused": False, "active": True}]),
        ("keepAwake/seen", [{"window": "w1"}]),
        (
            "keepAwake/seen",
            [{"window": "w1", "visible": True, "focused": False, "active": True, "lowPower": "true"}],
        ),
        ("keepAwake/setActivity", [{**_CUSTOM, "powerCheckSeconds": 0}]),
        ("usage/setPrice", [{"model": " ", "price": _PRICE}]),
        ("usage/setPrice", [{"model": "m", "price": {**_PRICE, "input": -1}}]),
        ("usage/setPrice", [{"model": "m", "price": {**_PRICE, "input": None}}]),
        ("usage/setPrice", [{"model": "m", "price": {**_PRICE, "output": True}}]),
        ("usage/setName", [{"model": "m"}]),
        ("usageSources/save", [{"kind": "file", "url": "http://127.0.0.1:9"}]),
        ("usageSources/save", [{"kind": [], "url": "http://127.0.0.1:9"}]),
        ("usageSources/save", [{"kind": "http", "url": ""}]),
        ("usageSources/save", [{"kind": "http", "url": "http://127.0.0.1:9", "key": None}]),
        ("usageSources/save", [{"kind": "http", "url": "http://127.0.0.1:9", "enabled": True}]),
        ("usageSources/setEnabled", ["s", 1]),
        ("usageSources/redeemReset", ["s", "a"]),
        ("storage/changeCleanup", [{"worktreeAfterDays": 0}]),
        ("storage/changeCleanup", [{"logsAfterDays": True}]),
        ("storage/changeCleanup", [{"oldToolCalls": 1}]),
        ("storage/changeCleanup", [{"keepWhen": "nothing"}]),
        ("storage/changeCleanup", [{"folder": "/"}]),
        ("storage/runCleanup", ["/"]),
    ],
)
def test_a_wrong_call_stops_in_the_backend(method: str, args: list[Any]) -> None:
    """A value that the settings page cannot send does not reach the engine, above all not a clean-up of a folder."""
    with pytest.raises(T3EngineError) as refused:
        check_upkeep(*method.split("/"), args)
    assert refused.value.code == "invalid"


def test_other_calls_pass() -> None:
    """The check does not touch the calls that it does not know."""
    check_upkeep("worktrees", "info", ["c1"])
    check_upkeep("usage", "limits", ["a"])


def test_the_layout_commands_need_a_picked_folder() -> None:
    """The commands of a project are only for a folder that the user picked in the app."""
    assert {("worktrees", "layoutCommands"), ("worktrees", "approveLayoutCommand")} <= local_engine._FOLDER_METHODS
