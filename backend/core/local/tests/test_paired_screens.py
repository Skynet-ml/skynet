"""The calls of the screens in a browser with a pairing link, each against the table of what such a browser may reach."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from .. import paired_access
from ..paired_access import may_call, may_request

_SCREENS = Path(__file__).resolve().parents[4] / "frontend" / "src"
_EVERY = {scope for needed in paired_access._SCOPES.values() for scope in needed}
_ENGINE_CALL = re.compile(
    r'\b(?:engineCall|call|engineWatch\w*|watchEngine|useEngine\w*)(?:<[^()]*>)?\(\s*"(\w+)",\s*"(\w+)"'
)

# The screens make these only for the owner at the computer. A new call that the table refuses must be hidden in a
# paired browser (``usePairedBrowser``) before it joins this list.
_ONLY_THE_OWNER = {
    "connect.confirmEmailCode",
    "connect.connectComputer",
    "connect.sendEmailCode",
    "connect.watch",
    "keepAwake.setActivity",
    "outsideApps.setEnabled",
    "outsideApps.watch",
    *(
        f"sshComputers.{method}"
        for method in [
            "add",
            "addWsl",
            "answer",
            "cancelAdd",
            "dismissPrompt",
            "distros",
            "hosts",
            "openWslFolder",
            "reconnect",
            "remove",
            "watch",
            "wslHome",
        ]
    ),
}

# A gate of a screen: the first argument of ``pairedMay``, or the ``call`` of ``PairedMay`` and ``PairedFields``.
_GATE = re.compile(r'"POST /local/engine/v1/(\w+)/(\w+)"')
_ANY_CALL = re.compile(r'\b\w+(?:<[^()]*?>+)?\(\s*"(\w+)",\s*"(\w+)"')
_READS = {
    paired_access.READ,
    paired_access.FILES_READ,
    paired_access.DIAGNOSTICS,
    paired_access.TERMINAL_READ,
    paired_access.ACCESS_READ,
}
_COMPOSER = "/local/engine/turns"

# These writing calls have no gate of their own name. The value is the gate that the person passes first.
_BEHIND_ANOTHER_GATE = {
    **{f"approvals.{method}": _COMPOSER for method in ["answerApproval", "answerQuestion", "dismissQuestion"]},
    "checkpoints.rewind": _COMPOSER,
    "deviceHosts.check": "/local/engine/v1/deviceHosts/save",
    "deviceTools.act": "/local/engine/v1/devices/openScreen",
    "deviceTools.setFold": "/local/engine/v1/devices/openScreen",
    "linkedImport.import": "/local/engine/v1/linkedImport/scan",
    "mcpScope.setChat": _COMPOSER,
    "requests.declineLink": "/local/engine/v1/requests/useLinked",
    "schedules.runNow": "/local/engine/v1/homeWidgets/ask",
    **{
        f"speech.{method}": _COMPOSER
        for method in ["cleanUp", "finishLive", "prepare", "sendLive", "startLive", "stopLive", "transcribe"]
    },
}

# A paired browser does not show the setup of the owner and the request for help, which make these calls.
_NOT_REACHED = {"import.scan", "import.import", "triage.prepare"}


def _screen_sources() -> list[str]:
    """Read the code of the screens.

    Returns:
        The text of each file that is not a test.
    """
    return [
        file.read_text(encoding="utf-8")
        for file in _SCREENS.rglob("*.ts*")
        if ".test." not in file.name and "__fixtures__" not in file.parts
    ]


def _owner_routes() -> list[str]:
    """Read the routes that the screens answer themselves in a paired browser.

    Returns:
        The routes of ``owner-routes.ts``.
    """
    source = (_SCREENS / "shared/lib/owner-routes.ts").read_text(encoding="utf-8")
    return re.findall(r'^  "(/[^"]+)",$', source, re.MULTILINE)


def _paired_calls() -> list[tuple[str, str, str]]:
    """Read the calls that the tests of the screens allow in a paired browser.

    Returns:
        The method, the path and the scopes of each call.
    """
    return [tuple(call) for call in json.loads((_SCREENS / "shared/lib/paired-calls.json").read_text())]


def test_each_engine_call_of_the_screens_is_open_or_known_as_the_owners() -> None:
    """A screen that calls a refused method of the engine fails here, and not on a phone."""
    called = {
        pair
        for file in _SCREENS.rglob("*.ts*")
        if ".test." not in file.name
        for pair in _ENGINE_CALL.findall(file.read_text(encoding="utf-8"))
    }
    assert len(called) > 200, "the search no longer finds the calls"
    assert {f"{group}.{method}" for group, method in called if not may_call(_EVERY, group, method)} == _ONLY_THE_OWNER


def test_each_writing_call_of_the_screens_has_a_gate() -> None:
    """A link without the scope must not show the control, so a new writing call without a gate fails here."""
    table = paired_access._SCOPES
    sources = _screen_sources()
    gated = [text for text in sources if "airedMay" in text or "PairedFields" in text]
    gates = {pair for text in gated for pair in _GATE.findall(text)}
    rights = {(group, table.get((group, method))) for group, method in gates}
    ungated = {
        f"{group}.{method}"
        for text in sources
        for group, method in _ANY_CALL.findall(text)
        if (needed := table.get((group, method))) and needed - _READS and (group, needed) not in rights
    }
    assert ungated == set(_BEHIND_ANOTHER_GATE) | _NOT_REACHED

    listed = {path: set(scopes.split()) for method, path, scopes in _paired_calls() if method == "POST"}
    missing = {f"{group}.{method}" for group, method in gates if f"/local/engine/v1/{group}/{method}" not in listed}
    assert not missing, "the screens refuse a call that paired-calls.json does not name"
    for call, gate in _BEHIND_ANOTHER_GATE.items():
        group, method = call.split(".")
        assert any(f'"POST {gate}"' in text for text in gated), gate
        assert table[(group, method)] <= listed[gate], call


@pytest.mark.parametrize(("method", "path", "scopes"), _paired_calls())
def test_a_call_that_a_paired_screen_makes_is_open_with_exactly_its_scopes(method: str, path: str, scopes: str) -> None:
    """The screens show a control by these scopes, so they must be the ones of the table.

    Args:
        method: The HTTP method.
        path: The path.
        scopes: The scopes that the screens ask for, with spaces between them.
    """
    needed = set(scopes.split())
    assert may_request(needed, method, path)
    for scope in needed:
        assert not may_request(_EVERY - {scope}, method, path), scope


@pytest.mark.parametrize("route", _owner_routes())
def test_a_route_that_the_screens_keep_back_is_refused(route: str) -> None:
    """The screens must not hide a route that the table opens, and the backend refuses each one on its own.

    Args:
        route: The route of the owner.
    """
    paths = [f"{route}x"] if route.endswith("/") else [route, f"{route}/x"]
    for path in paths:
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            assert not may_request(_EVERY, method, path), f"{method} {path}"


def test_the_list_of_the_owners_routes_is_read() -> None:
    """An empty list would make the test above say nothing."""
    assert {"/secrets", "/wizard", "/notifications", "/billing"} <= set(_owner_routes())
