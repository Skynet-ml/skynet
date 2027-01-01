"""Tests that a value of a wrong type is refused, and does not stop the check itself."""

from __future__ import annotations

from typing import Any

import pytest

from core.api.routers.local_engine import _CALLS

from ..client import T3EngineError
from ..secret_sources import check_secret_source
from ..sharing import _CHECKED, check_sharing
from ..source_control import check_source_control
from ..text_rules import check_text_rules


@pytest.mark.parametrize("value", [[], {}, 3])
def test_a_value_that_cannot_be_in_a_set_is_refused(value: Any) -> None:
    """A list has no hash, so a set test without a type test would fail with another error."""
    generator = {"name": "Mine", "kind": value, "url": "https://api.example.com/v1"}
    with pytest.raises(T3EngineError):
        check_text_rules("textGeneration", "saveGenerator", [generator])
    with pytest.raises(T3EngineError):
        check_source_control("sourceControl", "setMergeMethod", [{"method": value}])
    check_text_rules("textGeneration", "saveGenerator", [{**generator, "kind": "anthropic"}])
    check_source_control("sourceControl", "setMergeMethod", [{"method": "squash"}])


_CHAT = ["c1"]
_PORT = ["c1", 3000]
# One valid call of every method whose arguments are checked as a whole group.
_VALID: dict[str, dict[str, list[Any]]] = {
    "computerLinks": {
        "list": [],
        "here": [],
        "changeHere": [{"name": "Desk"}],
        "looks": [],
        "loads": [],
        "invite": [{"address": "https://desk.example.test", "access": "auto"}],
        "inviteTo": ["desk", "auto"],
        "connect": ["made-up-code"],
        "disconnect": ["desk"],
        "chats": ["desk"],
        "ports": [],
        "openPort": ["desk", 3000],
        "closePort": ["desk", 3000],
        "startOptions": [],
        "start": [{"chatId": "c1", "project": "p1", "model": "m1", "text": "Hello", "permissionMode": "auto"}],
    },
    "connect": {
        "signIn": [],
        "cancelSignIn": [],
        "signOut": [],
        "setAccess": [{"tunnel": False, "publish": True}],
        "setLiveActivities": [True],
        "check": [],
        "setDeviceApproval": [True],
        "approveDevice": ["d1"],
        "revokeDevice": ["d1"],
        "allowJoin": ["hr_1", "ABCD-EFGH"],
        "rejectJoin": ["hr_1"],
        "sendEmailCode": ["person@example.invalid"],
        "confirmEmailCode": ["424242"],
        "connectComputer": ["e1", "full-access"],
    },
    "guestLinks": {
        "overview": [],
        "setEnabled": [True],
        "create": _CHAT,
        "close": ["c1", "g1"],
        "send": ["c1", "r1"],
        "dismiss": ["c1", "r1"],
    },
    "movedChat": {
        "loadEarlier": _CHAT,
        "send": ["c1", {"messageId": "m1", "text": "Hello"}],
        "addFile": [
            "c1",
            {"uploadId": "u1", "name": "a.txt", "mimeType": "text/plain", "sizeBytes": 1, "offset": 0, "data": "YQ=="},
        ],
        "stop": _CHAT,
        "forceStop": _CHAT,
        "choices": _CHAT,
        "setModel": ["c1", {"account": "a1", "model": "m1"}],
        "setPermissionMode": ["c1", "auto"],
        "setInteractionMode": ["c1", "plan"],
        "servers": _CHAT,
        "openPort": _PORT,
        "closePort": _PORT,
        "answerApproval": ["c1", {"requestId": "r1", "decision": "accept"}],
        "answerQuestion": ["c1", {"requestId": "r1", "answers": {"q1": "Yes"}}],
        "dismissQuestion": ["c1", "r1"],
    },
    "outsideApps": {"setEnabled": [True], "allow": ["r1", "auto"], "deny": ["r1"]},
    "projectCopies": {
        "browse": [{"environmentId": "desk", "path": "~/work"}],
        "prepare": [{"folder": "/work/app"}],
        "files": [{"folder": "/work/app", "query": "env"}],
        "start": [
            {
                "folder": "/work/app",
                "environmentId": "desk",
                "protocol": "https",
                "destination": "~/work/app",
                "files": [".env"],
            }
        ],
        "cancel": ["desk", "c1"],
        "retry": ["desk", "c1"],
        "dismiss": ["desk", "c1"],
    },
    "sshComputers": {
        "hosts": [],
        "add": [{"host": "desk", "agreed": True}],
        "distros": [],
        "addWsl": [{"distro": "Ubuntu", "agreed": True}],
        "wslHome": ["desk"],
        "openWslFolder": [{"folder": "C:\\code\\app", "environmentId": "desk"}],
        "cancelAdd": [],
        "answer": ["p1", "made-up"],
        "dismissPrompt": ["p1"],
        "reconnect": ["desk"],
        "remove": ["desk"],
    },
}


def test_each_method_of_a_checked_group_takes_valid_arguments() -> None:
    """A method that the route knows and the check forgot would refuse every call."""
    assert {group: set(calls) for group, calls in _VALID.items()} == {group: _CALLS[group] for group in _CHECKED}
    refused = []
    for group, calls in _VALID.items():
        for method, args in calls.items():
            try:
                check_sharing(group, method, args)
            except T3EngineError:
                refused.append(f"{group}.{method}")
    assert refused == []


@pytest.mark.parametrize("source", ["1password", "a" * 64])
def test_a_source_has_an_id_that_the_engine_makes(source: str) -> None:
    """The id comes from the name that the user gives, so it can start with a digit."""
    check_secret_source("secretSources", "remove", [source])
    check_secret_source("secretSources", "check", [{"provider": source, "reference": "op://a/b/c"}])
    check_secret_source("secretSources", "save", [{"id": source, "name": "1Password", "account": "my"}])


@pytest.mark.parametrize("source", ["", "-a", "_a", "a" * 65, "../a"])
def test_a_source_with_another_id_is_refused(source: str) -> None:
    """These ids do not fit T3's rule."""
    with pytest.raises(T3EngineError):
        check_secret_source("secretSources", "remove", [source])
