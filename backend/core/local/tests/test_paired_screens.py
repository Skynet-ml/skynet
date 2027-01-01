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
_CHATS = "PATCH /agent/conversations/{id}"
# The gate of each writing route that is not a method of the engine. The key is the pattern of ``paired_access``.
_GATE_OF_ROUTE = {
    r"/local/engine/(turns|fork)": "POST /local/engine/turns",
    r"/local/engine/folders": "POST /local/engine/folders",
    r"/local/engine/chats/[^/]+/tool-gate": "POST /local/engine/turns",
    paired_access._CHAT: _CHATS,
    f"{paired_access._CHAT}/archive": _CHATS,
    f"{paired_access._CHAT}/seen": _CHATS,
    f"{paired_access._CHAT}/fork": "POST /local/engine/turns",
    f"{paired_access._CHAT}/rewind": "POST /local/engine/turns",
    f"{paired_access._CHAT}/branch": "POST /local/engine/v1/git/switchBranch",
    r"/agent/conversations/bulk-delete": _CHATS,
    r"/agent/media": "POST /local/engine/turns",
    r"/agent/media/[^/]+": "POST /local/engine/turns",
    r"/local/cli-sessions": "GET /local/cli-sessions",
    r"/local/cli-sessions/(import|delete)": "GET /local/cli-sessions",
    r"/local/host-cli/providers/[^/]+/settings": "PUT /local/host-cli/providers/claude-code/settings",
    r"/local/project-actions/(save|delete|reset)": "POST /local/project-actions/save",
    r"/local/project-actions/trust": "POST /local/project-actions/trust",
    r"/local/worktrees/settings": "PUT /local/worktrees/settings",
    r"/local/worktrees/project": "PUT /local/worktrees/project",
    r"/local/worktrees/conversations/[^/]+": "POST /local/engine/v1/worktrees/remove",
    paired_access._TERMINAL: "POST /local/engine/v1/terminal/open",
    f"{paired_access._TERMINAL}/(input|run|resize|clear|adopt)": "POST /local/engine/v1/terminal/open",
}

# These writing calls have no gate of their own name. The key is the gate that the person passes first.
_GATE_OF_OTHERS = {
    f"POST {_COMPOSER}": (
        "approvals.answerApproval approvals.answerQuestion approvals.dismissQuestion checkpoints.rewind "
        "mcpScope.setChat requests.storeSecret speech.cleanUp speech.finishLive speech.prepare speech.sendLive "
        "speech.startLive speech.stopLive speech.transcribe threads.dropUnused turns.stop"
    ),
    "PATCH /agent/conversations/{id}": (
        "threads.delete threads.markUnread threads.regenerateTitle threads.rename threads.setArchived threads.setPinned"
    ),
    **{
        f"POST /local/engine/v1/{gate}": calls
        for gate, calls in {
            "browser/openPage": (
                "browser.adjustPage browser.closePage browser.openView browser.readDownload browser.report "
                "browser.resizePage"
            ),
            "deviceHosts/save": "deviceHosts.check deviceHosts.testComputer",
            "devices/openScreen": "deviceTools.act deviceTools.setFold",
            "devices/setUp": "deviceHosts.turnOff",
            "devices/start": "devices.stop",
            "git/run": "git.init git.pull sourceControl.publish",
            "git/switchBranch": "git.createBranch",
            "guestLinks/send": "guestLinks.dismiss",
            "homeWidgets/ask": "homeWidgets.refresh homeWidgets.remove homeWidgets.track",
            "issueTrackers/connect": "issueTrackers.bind issueTrackers.disconnect",
            "issues/edit": "issues.comment issues.react issues.setAssignees issues.setLabels issues.setState",
            "issues/link": "issues.unlink",
            "keybindings/set": "keybindings.remove",
            "linkedImport/scan": "linkedImport.import",
            "mcp/saveServer": "mcp.foundServers",
            "mcp/startServerSignIn": "mcp.finishServerSignIn mcp.signInFinished",
            "movedChat/openPort": "movedChat.closePort",
            "movedChat/send": (
                "movedChat.addFile movedChat.answerApproval movedChat.answerQuestion movedChat.dismissQuestion "
                "movedChat.setInteractionMode movedChat.setModel movedChat.setPermissionMode movedChat.stop"
            ),
            "organise/setDone": "organise.setAutoDone organise.setTag organise.snooze",
            "organise/setOrder": "organise.adoptOrder",
            "projects/addRepository": "projects.removeRepository",
            "providers/setApiKey": "providers.signIn providers.signOut",
            "providers/setModelServer": "providers.disableModelServer",
            "providers/unfinishedSignIns": "providers.removeSignIn",
            "pullRequests/link": "pullRequests.setWatching pullRequests.unlink",
            "pullReviews/comment": (
                "pullReviews.edit pullReviews.editComment pullReviews.react pullReviews.reply "
                "pullReviews.requestReviewer pullReviews.run pullReviews.runStack pullReviews.setLabel "
                "pullReviews.setResolved pullReviews.setViewed pullReviews.submitReview"
            ),
            "readAloud/downloadModel": "readAloud.cancelDownload readAloud.removeModel",
            "readAloud/start": "readAloud.audio readAloud.math readAloud.stop readAloud.timings",
            "linkedSchedules/deliveries": "linkedSchedules.delivery",
            "schedules/deliveries": "schedules.delivery",
            "sourceControl/setOffered": "sourceControl.setHostOn",
            "sourceControl/startAppSignIn": (
                "sourceControl.appSignInState sourceControl.appSignOut sourceControl.cancelAppSignIn"
            ),
            "speech/cleanUpModel": "speech.setCleanUpModel",
            "speech/downloadModel": "speech.cancelDownload speech.removeModel speech.useModel",
            "speech/keys": (
                "speech.finishSignIn speech.removeKey speech.saveKey speech.signInStatus speech.startSignIn"
            ),
            "speech/setKeepLoaded": "speech.setAcceleration",
            "storage/changeCleanup": "storage.runCleanup",
            "textGeneration/saveGenerator": "textGeneration.removeGenerator textGeneration.setGeneratorEnabled",
            "threads/moveToProject": "threads.leaveProject threads.moveToFolder",
            "turns/editQueued": ("turns.cancelQueued turns.promoteQueued turns.reorderQueued turns.resumeQueue"),
            "turns/forceStop": "movedChat.forceStop",
            "turns/resume": "turns.recovery turns.retrySetup",
            "usage/setPrice": "usage.setName",
            "usageSources/save": "usageSources.redeemReset usageSources.remove usageSources.setEnabled",
            "visuals/callTool": "visuals.updateModelContext",
            "workflows/saveFile": "workflows.deleteFile",
        }.items()
    },
}
_BEHIND_ANOTHER_GATE = {call: gate for gate, calls in _GATE_OF_OTHERS.items() for call in calls.split()}

# The gate of these asks for more than the call, because the control is of no use without the other permission.
_NEEDS_MORE_THAN_THE_CALL = {
    "deviceHosts.check": "It checks the computer in a form that only deviceHosts.save can keep.",
    "git.init": "The step comes from git.watchRepositories, which needs orchestration:read.",
    "git.pull": "The step comes from git.watchRepositories, which needs orchestration:read.",
    "linkedImport.import": "It imports what linkedImport.scan found.",
    "mcp.foundServers": "A found server only fills the form that mcp.saveServer saves.",
    "sourceControl.publish": "The step comes from git.watchRepositories, which needs orchestration:read.",
    r"/local/cli-sessions/(import|delete)": "The sessions come from the list, which needs orchestration:read.",
}

# A call whose method is a variable. Its group is the literal, or the one that this list names for the file.
_OPEN_CALL = re.compile(
    r'\b(?:engineCall|engineWatch\w*|openEngineSession)(?:<(?:[^()]|\(\))*?>)?\(\s*(?!\s*"\w+",\s*"\w+")(?:"(\w+)"|\S)'
)
# ``schedule-computer.ts`` builds the gate from the computer of the tasks: ``may("save")`` is the gate of both groups.
_SCHEDULE_GATE = re.compile(r'\bmay\("(\w+)"\)')
_SCHEDULES = ("schedules", "linkedSchedules")
_GROUPS_OF_OPEN_CALLS = {
    "features/local-engine/lib/client.ts": (),  # The functions themselves.
    "features/custom-frontends/relay.ts": (),  # The app of the user names the call, and the backend decides.
    "features/settings/hooks/use-engine-setting.ts": (),  # Its callers name both words.
    "features/thread-details/lib/use-watch.ts": (),  # Its callers name both words.
    "features/t3-connect/hooks/use-connect.ts": ("connect",),
    "features/voice-input/components/SpeechModelList.tsx": ("speech", "readAloud"),
}

# A paired browser does not show the setup of the owner, the request for help, the install of a CLI and the section of
# T3 Connect, which make these calls.
_NOT_REACHED = {
    "guestLinks.setEnabled",
    "import.import",
    "import.scan",
    "providers.cancelInstall",
    "providers.startInstall",
    "requests.sendToMaker",
    "triage.prepare",
}


def _screen_sources() -> dict[str, str]:
    """Read the code of the screens.

    Returns:
        The text of each file that is not a test, by its path in ``frontend/src``.
    """
    return {
        file.relative_to(_SCREENS).as_posix(): file.read_text(encoding="utf-8")
        for file in _SCREENS.rglob("*.ts*")
        if ".test." not in file.name and "__fixtures__" not in file.parts
    }


def _calls_with_a_variable(sources: dict[str, str]) -> set[tuple[str, str]]:
    """Find the calls whose method is a variable: each method of the group that the file, or a user of it, names.

    Args:
        sources: The text of each file, by its path.

    Returns:
        The group and the method of each call.
    """
    found = set()
    for path, text in sources.items():
        groups = set(_OPEN_CALL.findall(text))
        if "" in groups:
            assert path in _GROUPS_OF_OPEN_CALLS, f"name the groups that {path} calls"
            groups = (groups - {""}) | set(_GROUPS_OF_OPEN_CALLS[path])
        if path == "features/local-engine/lib/client.ts" or not groups:
            continue
        module = re.compile(rf'from "[^"]*/{re.escape(Path(path).stem)}"')
        words = {
            word
            for each, other in sources.items()
            if each == path or module.search(other)
            for word in re.findall(r'"(\w+)"', other)
        }
        found |= {(group, word) for group in groups for word in words if (group, word) in paired_access._SCOPES}
    return found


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
    gated = [text for text in sources.values() if "airedMay" in text or "PairedFields" in text]
    gates = {pair for text in gated for pair in _GATE.findall(text)}
    gates |= {
        (group, method)
        for path, text in sources.items()
        if "/engine-schedules/" in path
        for method in _SCHEDULE_GATE.findall(text)
        for group in _SCHEDULES
    }
    called = {pair for text in sources.values() for pair in _ANY_CALL.findall(text)} | _calls_with_a_variable(sources)
    ungated = {
        f"{group}.{method}"
        for group, method in called - gates
        if (needed := table.get((group, method))) and needed - _READS
    }
    assert ungated == set(_BEHIND_ANOTHER_GATE) | _NOT_REACHED

    listed = {f"{method} {path}": set(scopes.split()) for method, path, scopes in _paired_calls()}
    missing = {
        f"{group}.{method}" for group, method in gates if f"POST /local/engine/v1/{group}/{method}" not in listed
    }
    assert not missing, "the screens refuse a call that paired-calls.json does not name"
    stricter = set()
    looser = set()
    for call, gate in _BEHIND_ANOTHER_GATE.items():
        group, method = call.split(".")
        first, last = gate.split("/")[-2:]
        pair = (first, last)
        assert pair in gates or any(f'"{gate}"' in text for text in gated), gate
        asked = table[pair] if pair in gates else listed[gate]
        needed = table[(group, method)]
        if needed - asked:
            looser.add(call)
        if asked - needed:
            stricter.add(call)
    assert not looser, "the gate shows a control that the backend refuses"
    assert stricter == {call for call in _NEEDS_MORE_THAN_THE_CALL if not call.startswith("/")}


def test_each_writing_route_has_a_gate() -> None:
    """The terminal, the chats and the settings of a CLI write through a route and not through a method."""
    gated = [text for text in _screen_sources().values() if "airedMay" in text or "PairedFields" in text]
    listed = {f"{method} {path}": set(scopes.split()) for method, path, scopes in _paired_calls()}
    writing = {
        path: needed
        for _methods, path, scopes in paired_access._ROUTES
        if (needed := set(scopes.split("+")) - {""}) - _READS
    }
    stricter = set()
    assert set(writing) == set(_GATE_OF_ROUTE)
    for path, gate in _GATE_OF_ROUTE.items():
        assert any(f'"{gate}"' in text for text in gated), gate
        assert writing[path] <= listed[gate], path
        if listed[gate] - writing[path]:
            stricter.add(path)
    assert stricter == {path for path in _NEEDS_MORE_THAN_THE_CALL if path.startswith("/")}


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
