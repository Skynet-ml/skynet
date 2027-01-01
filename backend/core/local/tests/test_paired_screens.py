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
