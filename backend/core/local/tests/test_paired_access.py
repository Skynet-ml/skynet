"""What a browser with a pairing link may reach: the gateway's secret, the routes and T3's scopes."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from ...api.auth import get_authenticated_user
from ...api.routers import local_engine
from ...config import settings
from .. import paired_access
from ..paired_access import (
    PAIRED_HEADER,
    PROVIDERS,
    READ,
    REFUSED,
    SCOPES_HEADER,
    TERMINAL,
    PairedAccessMiddleware,
    gate,
    may_call,
    may_request,
)

_ALL = " ".join(sorted({scope for needed in paired_access._SCOPES.values() for scope in needed}))

# What one scope alone opens, written out a second time. A change of the table must also change this list, so that
# somebody asks: can the person now store a command, a program, its arguments or its environment?
_ALONE: dict[str, tuple[str, ...]] = {
    "access:read": (
        "computerLinks.chats computerLinks.list computerLinks.loads computerLinks.looks computerLinks.ports",
        "computerLinks.startOptions handoff.options phoneAccess.watch",
    ),
    "access:write": (
        "computerLinks.closePort computerLinks.connect computerLinks.disconnect computerLinks.openPort",
        "guestLinks.close movedChat.closePort movedChat.openPort phoneAccess.cancelLink phoneAccess.createLink",
        "phoneAccess.revokeAllDevices phoneAccess.revokeDevice requests.declineLink",
    ),
    "diagnostics:read": (
        "diagnostics.history diagnostics.read usage.prices",
        r"GET /local/cli-usage(/tokens(/progress)?)?",
    ),
    "environment:maintain": ("diagnostics.stopProcess storage.shrinkDatabase",),
    "filesystem:read": (
        "changes.commits changes.fileContents changes.preview changes.repositories files.browse files.find files.list",
        "files.listIgnored files.locate files.read files.searchText projects.addableToWorktree projects.cloneFolder",
        "projects.repositories projects.suggestedRepositories workflows.files worktrees.layoutCommands",
        "worktrees.newChatMode",
        r"GET /connectors/local/(tree|file|search|raw)",
    ),
    "filesystem:write": ("files.save",),
    "orchestration:operate": (
        "deviceHosts.retry deviceTools.setFold devices.refresh",
        "homeWidgets.refresh homeWidgets.track providers.modelServers",
        "approvals.answerApproval approvals.answerQuestion approvals.dismissQuestion checkpoints.rewind",
        "deviceHosts.stopAll deviceHosts.updateTool deviceTools.act devices.openScreen devices.start devices.stop",
        "diagnostics.openLogs editors.open guestLinks.dismiss guestLinks.send handoff.adopt handoff.cancel",
        "homeWidgets.ask homeWidgets.dismiss homeWidgets.edit homeWidgets.remove import.import issues.link",
        "issues.unlink mcpScope.setChat movedChat.addFile movedChat.answerApproval movedChat.answerQuestion",
        "movedChat.dismissQuestion movedChat.forceStop movedChat.send movedChat.setInteractionMode movedChat.setModel",
        "movedChat.setPermissionMode movedChat.stop organise.adoptOrder organise.setAutoDone organise.setDone",
        "organise.setOrder organise.setTag organise.snooze projects.addRepository projects.removeClone",
        "projects.removeRepository pullRequests.link pullRequests.setWatching pullRequests.unlink readAloud.audio",
        "readAloud.math readAloud.prepare readAloud.start readAloud.stop readAloud.timings requests.closeReport",
        "requests.declineHandoff requests.declineSecret requests.saveSecret requests.sendToMaker requests.storeSecret",
        "reviewGuides.write schedules.deliveries schedules.delivery schedules.remove schedules.rotateWebhook",
        "schedules.runNow schedules.setEnabled speech.cleanUp speech.finishLive speech.prepare speech.sendLive",
        "speech.startLive speech.stopLive speech.transcribe speech.unload threads.delete threads.dropUnused",
        "threads.leaveProject threads.markRead threads.markUnread threads.mergeBack threads.moveToFolder",
        "threads.moveToProject threads.regenerateTitle threads.rename threads.setArchived threads.setPinned",
        "triage.prepare turns.cancelQueued turns.disconnect turns.editQueued turns.forceStop turns.promoteQueued",
        "turns.recovery turns.reorderQueued turns.restartSession turns.resume turns.resumeQueue turns.retrySetup",
        "turns.setInteractionMode turns.setModel turns.setPermissionMode turns.stop turns.stopSubagent",
        "visuals.callTool visuals.updateModelContext workflows.answer workflows.cancel workflows.resume",
        "workflows.start worktrees.cancelSetup worktrees.move",
        r"POST /local/engine/(turns|fork)",
        r"POST /local/engine/chats/[^/]+/tool-gate",
        r"PATCH|DELETE /agent/conversations/[^/]+",
        r"PUT|DELETE /agent/conversations/[^/]+/archive",
        r"POST|DELETE /agent/conversations/[^/]+/seen",
        r"POST /agent/conversations/[^/]+/fork",
        r"POST /agent/conversations/[^/]+/rewind",
        r"POST /agent/conversations/bulk-delete",
        r"POST /agent/media",
        r"DELETE /agent/media/[^/]+",
        r"POST /local/cli-sessions/(import|delete)",
    ),
    "orchestration:read": (
        "agentTheme.background agentTheme.watch browser.agentAccess browser.watchPages browser.watchServers",
        "changes.turns chatSettings.get checkpoints.diff checkpoints.list checkpoints.rewindOptions",
        "computerLinks.here deviceHosts.inspectTools deviceHosts.list deviceTools.detail",
        "deviceTools.elements deviceTools.fold deviceTools.openEvents devices.agentAccess",
        "devices.picture devices.watch editors.link editors.list git.refreshBranch git.watchBranch",
        "git.watchRepositories git.watchStatus guestLinks.overview guestLinks.watch handoff.limit handoff.linked",
        "handoff.watch homeWidgets.watch issueTrackers.list issues.choices",
        "issues.get issues.list issues.olderComments issues.states issues.templates issues.watchLinks",
        "keepAwake.activity keepAwake.lastFreeze keepAwake.load keepAwake.seen keybindings.list keybindings.watch",
        "managedPolicy.get mcp.agentServersOff mcp.approvals mcp.failures mcp.serverIcons mcp.serverSetup mcp.servers",
        "mcp.signInChoice media.attachments media.readAttachment models.forNewChat models.list models.listClis",
        "models.preferences movedChat.choices movedChat.loadEarlier movedChat.servers movedChat.watch",
        "organise.settings projectRules.get projects.cloneSettings projects.defaultModel projects.lookupRepository",
        "projects.settleActions projects.setupActions projects.watchClones providers.canRemoveInstall providers.list",
        "providers.modeLimits providers.refresh providers.searchRegistry providers.watch",
        "providers.watchInstall pullRequests.resolve pullRequests.watchLinks pullReviews.artifacts",
        "pullReviews.breakdown pullReviews.chats pullReviews.checks pullReviews.commitPatch pullReviews.fileContents",
        "pullReviews.filterOptions pullReviews.get pullReviews.glance pullReviews.labels pullReviews.list",
        "pullReviews.locate pullReviews.omittedPatch pullReviews.reviewers pullReviews.stack pullReviews.summary",
        "pullReviews.watch requests.read reviewGuides.get reviewGuides.settings schedules.watch",
        "secretSources.list skills.disabled skills.ofFolder sourceControl.appAccess sourceControl.discover",
        "sourceControl.mergeMethod sourceControl.publishHost sourceControl.starred storage.cleanup",
        "storage.database storage.lastCleanup stream.loadEarlier stream.open suggestions.watch textGeneration.get",
        "textGeneration.rules threads.family threads.find threads.get threads.linkTitles threads.list",
        "threads.loadEarlier threads.nativeWork threads.search threads.watch traceServer.read turns.stopState",
        "usage.accounts usage.context usage.limits usageSources.list usageSources.refresh visuals.open",
        "visuals.readResource visuals.toolInfo visuals.watchTheme voiceWords.list workflows.about",
        "workflows.chatScript workflows.ofChat workflows.run workflows.runOfChat workflows.watch workflows.watchCount",
        "worktrees.info worktrees.listRefs worktrees.settings worktrees.watchSetup",
        r"GET /local/engine/(status|licences)",
        r"POST /local/engine/watches(/[^/]+/(open|close))?",
        r"POST /local/engine/sessions/[^/]+/(reply|cancel|write|resize|clear|close)",
        r"POST /local/engine/mcp-servers",
        r"GET /local/engine/chats/[^/]+/tool-events",
        r"GET /agent/conversations",
        r"GET /agent/conversations/[^/]+",
        r"GET /agent/conversations/[^/]+/(rewind|branches|changes|pull-requests)",
        r"GET /agent/media/[^/]+",
        r"GET /optimizations/generalist-agent/(cli-schedules|turns/[^/]+/events)",
        r"POST /local/cli-sessions/links",
        r"GET /local/host-cli/accounts",
        r"GET /local/host-cli/(models|commands|providers)",
        r"GET /local/host-cli/providers/[^/]+/settings",
        r"GET /local/(skills|status|host-warnings|agent-activity|project-actions)",
        r"GET /local/worktrees/(options|settings|project|conversations/[^/]+)",
        r"GET /models(/for-agent|/fast-mode)?",
    ),
    "preview:operate": (
        "browser.adjustPage browser.clearProfile browser.closePage browser.openPage browser.openView",
        "browser.readDownload browser.report browser.resizePage",
    ),
    "providers:manage": (
        "mcp.finishServerSignIn mcp.foundServers mcp.setServer mcp.signIn mcp.signInFinished",
        "mcp.signOutServer mcp.startServerSignIn providers.acceptSignInAddress",
        "providers.cancelInstall providers.removeSignIn providers.setColor providers.setUsageAccess",
        "providers.unfinishedSignIns usage.redeemReset usageSources.redeemReset usageSources.remove usageSources.save",
        "usageSources.setEnabled",
    ),
    "settings:write": (
        "deviceHosts.finishSetUp deviceHosts.remove deviceHosts.turnOff",
        "devices.setAgentsAllowed devices.setUp guestLinks.setEnabled issueTrackers.bind issueTrackers.connect",
        "issueTrackers.disconnect keybindings.remove keybindings.set mcp.dismissSignIn mcp.revokeApprovals",
        "mcp.setAgentServer models.setDefault models.setFallback models.setFavorite organise.changeSettings",
        "organise.setGroup projects.changeCloneSettings projects.setDefaultModel readAloud.cancelDownload",
        "readAloud.downloadModel readAloud.removeModel reviewGuides.changeSettings skills.setEnabled",
        "sourceControl.appSignInState sourceControl.appSignOut sourceControl.cancelAppSignIn",
        "sourceControl.setAccount sourceControl.setHostOn sourceControl.setMergeMethod sourceControl.setOffered",
        "sourceControl.startAppSignIn speech.cancelDownload speech.cleanUpModel speech.downloadModel",
        "speech.finishSignIn speech.keys speech.openRouterModels speech.removeKey speech.removeModel speech.saveKey",
        "speech.setAcceleration speech.setCleanUpModel speech.setKeepLoaded speech.signInStatus speech.startSignIn",
        "speech.useModel storage.changeCleanup storage.runCleanup suggestions.enabled textGeneration.changeRules",
        "textGeneration.generators textGeneration.set textGeneration.testGenerator traceServer.check traceServer.save",
        "usage.setName usage.setPrice workflows.enabled workflows.skippedKept",
        "worktrees.changeSettings worktrees.fastCheckout",
        r"PUT /local/worktrees/settings",
    ),
    "source-control:write": (
        "git.createBranch git.init git.pull git.switchBranch issues.comment issues.create issues.edit issues.react",
        "issues.setAssignees issues.setLabels issues.setState projects.addToWorktree projects.cancelClone",
        "projects.clone projects.retryClone pullReviews.comment pullReviews.edit pullReviews.editComment",
        "pullReviews.merge pullReviews.react pullReviews.reply pullReviews.requestReviewer pullReviews.run",
        "pullReviews.runStack pullReviews.setLabel pullReviews.setResolved pullReviews.setViewed",
        "pullReviews.submitReview sourceControl.publish sourceControl.star worktrees.create worktrees.remove",
        r"POST /agent/conversations/[^/]+/branch",
        r"DELETE /local/worktrees/conversations/[^/]+",
    ),
    "terminal:operate": (
        "browser.stopServer terminal.open workflows.deleteFile workflows.saveFile worktrees.approveLayoutCommand",
        r"POST /local/project-actions/trust",
        r"POST|DELETE /local/terminal/[^/]+",
        r"POST /local/terminal/[^/]+/(input|run|resize|clear|adopt)",
    ),
    "terminal:read": (r"GET /local/terminal/[^/]+/(output|activity)",),
}
# What stores or changes a command, a program, its arguments or its environment, or lets a stored command run.
_STORES_A_COMMAND = frozenset(
    [
        "deviceHosts.save",
        "deviceHosts.testComputer",
        "linkedSchedules.save",
        "mcp.saveServer",
        "projects.setSettleAction",
        "projects.setSetupAction",
        "providers.disableModelServer",
        "providers.removeInstall",
        "providers.save",
        "providers.signIn",
        "providers.signOut",
        "providers.setApiKey",
        "providers.setModelServer",
        "providers.startInstall",
        "schedules.save",
        "secretSources.save",
        "terminal.open",
        "workflows.deleteFile",
        "workflows.saveFile",
        "worktrees.approveLayoutCommand",
    ]
)
_STORES_A_COMMAND_ROUTES = (
    ("POST", "/local/project-actions/save"),
    ("POST", "/local/project-actions/delete"),
    ("POST", "/local/project-actions/reset"),
    ("POST", "/local/project-actions/trust"),
    ("PUT", "/local/worktrees/project"),
    ("PUT", "/local/host-cli/providers/claude-code/settings"),
    ("POST", "/local/terminal/c1"),
    ("POST", "/local/terminal/c1/input"),
    ("POST", "/local/terminal/c1/run"),
)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Serve one app that answers every path with the person it sees.

    Args:
        monkeypatch: Pytest's patcher.

    Yields:
        A client of the app.
    """
    monkeypatch.setattr(settings, "local_user_email", "Me@Example.test")
    app = FastAPI()
    app.add_middleware(PairedAccessMiddleware)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def who(path: str, request: Request) -> dict[str, object]:
        """Name the person of the request.

        Args:
            path: The path.
            request: The request.

        Returns:
            The path and the person, or no person when the request came without the gateway's header.
        """
        if getattr(request.state, "paired_scopes", None) is None:
            return {"path": path, "user": None}
        user = get_authenticated_user(request, None)
        return {"path": path, "user": user.username, "role": user.role}

    yield TestClient(app)
    gate.close()


def _paired(secret: str, scopes: str = _ALL) -> dict[str, str]:
    """Build the headers of the gateway.

    Args:
        secret: The secret.
        scopes: The scopes of the session.

    Returns:
        The headers.
    """
    return {PAIRED_HEADER: secret, SCOPES_HEADER: scopes}


def test_every_method_of_the_engine_has_a_scope_or_a_refusal() -> None:
    """A new method must get a scope, or go on the list of the work that only the desktop app does."""
    methods = {(group, method) for group, names in local_engine._CALLS.items() for method in names}
    methods |= set(local_engine._STREAMS)
    scoped = set(paired_access._SCOPES)
    assert not scoped & REFUSED
    assert methods - scoped - REFUSED == set()
    assert (scoped | REFUSED) - methods == set()


def test_no_method_is_listed_twice() -> None:
    """A second scope for one method would silently replace the first."""
    listed = [
        (group, method)
        for group, by_scope in paired_access._METHODS.items()
        for names in by_scope.values()
        for method in names.split()
    ]
    assert len(listed) == len(set(listed))


def test_a_request_without_the_header_passes_unchanged(client: TestClient) -> None:
    """The desktop window signs in as before."""
    assert client.get("/settings/anything").json() == {"path": "settings/anything", "user": None}


def test_the_gateway_acts_as_the_person_of_the_app_without_admin_rights(client: TestClient) -> None:
    """The browser sees the local chats, as the one local account."""
    answer = client.get("/agent/conversations", headers=_paired(gate.open()))
    assert answer.json() == {"path": "agent/conversations", "user": "me@example.test", "role": "user"}


def test_a_wrong_secret_or_an_old_gateway_is_refused(client: TestClient) -> None:
    """Only the gateway that runs now gets in, and the answer is not a 401, which would sign the page out."""
    old = gate.open()
    new = gate.open()
    for secret in ("", "made-up", old):
        answer = client.get("/agent/conversations", headers=_paired(secret))
        assert answer.status_code == 403
        assert answer.json()["code"] == "local.not_available"
    assert client.get("/agent/conversations", headers=_paired(new)).status_code == 200
    gate.close()
    for secret in ("", new):
        assert client.get("/agent/conversations", headers=_paired(secret)).status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/auth/local/session"),
        ("GET", "/local/hosted/account"),
        ("GET", "/local/chat-secrets"),
        ("GET", "/local/pasted-secrets"),
        ("POST", "/local/host-cli/accounts"),
        ("PUT", "/local/host-cli/accounts/claude-code/order"),
        ("POST", "/local/host-cli/accounts/claude-code/first/logout"),
        ("POST", "/local/host-cli/accounts/engine"),
        ("PUT", "/local/host-cli/providers/claude-code"),
        ("DELETE", "/local/host-cli/providers/claude-code"),
        ("POST", "/local/host-cli/providers/claude-code/login"),
        ("POST", "/local/host-cli/providers/claude-code/logout"),
        ("GET", "/settings/api-tokens"),
        ("GET", "/billing/wallet"),
        ("GET", "/models/byok"),
        ("GET", "/connectors"),
        ("GET", "/connectors/github/tree"),
        ("POST", "/connectors/local/file"),
        ("POST", "/optimizations/generalist-agent"),
        ("GET", "/openapi.json"),
        ("GET", "/agent/conversations/x/../../../settings"),
        ("GET", "/local/engine/v1/threads/list"),
        ("POST", "/local/engine/v1/threads/unknown"),
        ("POST", "/local/engine/v1/phoneAccess/setNetworkAccess"),
        ("POST", "/local/engine/v1/connect/signIn"),
        ("POST", "/local/engine/v1/connect/sendEmailCode"),
        ("POST", "/local/engine/v1/connect/confirmEmailCode"),
        ("POST", "/local/engine/v1/connect/connectComputer"),
        ("POST", "/local/engine/v1/sshComputers/add"),
        ("POST", "/local/engine/v1/threads/list/more"),
    ],
)
def test_what_t3_keeps_from_a_client_stays_closed_with_every_scope(client: TestClient, method: str, path: str) -> None:
    """The cloud account, saved secrets and the desktop's own work have no door here."""
    assert client.request(method, path, headers=_paired(gate.open())).status_code == 403


def test_each_action_needs_the_scope_of_t3(client: TestClient) -> None:
    """A session that may only read cannot send, stop or open a terminal."""
    read = _paired(gate.open(), READ)
    assert client.get("/agent/conversations", headers=read).status_code == 200
    assert client.post("/local/engine/v1/threads/list", headers=read).status_code == 200
    for method, path in (
        ("POST", "/local/engine/turns"),
        ("POST", "/local/engine/v1/turns/stop"),
        ("POST", "/local/engine/v1/approvals/answerApproval"),
        ("POST", "/local/engine/v1/terminal/open"),
        ("DELETE", "/agent/conversations/c1"),
        ("POST", "/local/terminal/c1/input"),
        # T3 asks for more than "read" when a list of devices starts or repairs a tool (``requiredScopeForDeviceList``).
        ("POST", "/local/engine/v1/deviceHosts/retry"),
        ("POST", "/local/engine/v1/devices/refresh"),
        ("POST", "/local/engine/v1/deviceTools/setFold"),
        ("POST", "/local/engine/v1/homeWidgets/track"),
        ("POST", "/local/engine/v1/homeWidgets/refresh"),
        ("POST", "/local/engine/v1/providers/modelServers"),
        ("POST", "/local/engine/v1/readAloud/voices"),
        ("POST", "/local/engine/v1/speech/engine"),
        ("GET", "/local/host-cli/hooks"),
        ("POST", "/local/engine/v1/files/browse"),
        ("POST", "/local/engine/folders"),
        ("GET", "/connectors/local/tree"),
        ("GET", "/connectors/local/raw"),
    ):
        assert client.request(method, path, headers=read).status_code == 403, path
    no_scope = _paired(read[PAIRED_HEADER], "")
    assert client.get("/agent/conversations", headers=no_scope).status_code == 403
    assert client.get("/models/logos/a.svg", headers=no_scope).status_code == 200


def test_joined_scopes_are_all_necessary() -> None:
    """One of two scopes is not enough."""
    assert not may_call({"orchestration:read"}, "media", "readFile")
    assert may_call({"orchestration:read", "filesystem:read"}, "media", "readFile")
    both = {"orchestration:operate", "filesystem:read"}
    assert may_request(both, "POST", "/local/engine/folders")
    for scope in both:
        assert not may_request({scope}, "POST", "/local/engine/folders")


@pytest.mark.parametrize("scope", sorted(_ALL.split()))
def test_one_scope_alone_opens_only_this_list(scope: str) -> None:
    """The list of each scope is complete, and only the terminal scope, which is a shell, reaches a command.

    Args:
        scope: The only scope of the session.
    """
    methods = {name for line in _ALONE[scope] if "/" not in line for name in line.split()}
    routes = {line for line in _ALONE[scope] if "/" in line}
    opened = {f"{group}.{method}" for group, method in paired_access._SCOPES if may_call({scope}, group, method)}
    assert opened == methods
    assert {f"{verbs} {path}" for verbs, path, needed in paired_access._ROUTES if needed == scope} == routes
    if scope != TERMINAL:
        assert not opened & _STORES_A_COMMAND
        assert not [route for route in _STORES_A_COMMAND_ROUTES if may_request({scope}, *route)]


def test_a_file_save_needs_exactly_the_scope_of_t3() -> None:
    """T3 writes a project file with `filesystem:write` only (`auth/RpcAuthorization.ts`), and so does Skynet."""
    assert paired_access._SCOPES["files", "save"] == {"filesystem:write"}
    assert not may_call(set(_ALL.split()) - {"filesystem:write"}, "files", "save")


def test_a_stored_command_always_needs_the_terminal_scope() -> None:
    """Every other scope together does not store a command, and a program of a provider also needs its own scope."""
    every = set(_ALL.split())
    for name in _STORES_A_COMMAND:
        group, method = name.split(".")
        assert may_call(every, group, method), name
        assert not may_call(every - {TERMINAL}, group, method), name
        if group in {"providers", "mcp", "deviceHosts", "secretSources"}:
            assert not may_call(every - {PROVIDERS}, group, method), name
    for verb, path in _STORES_A_COMMAND_ROUTES:
        assert may_request(every, verb, path), path
        assert not may_request(every - {TERMINAL}, verb, path), path


def test_a_refusal_says_whether_another_link_could_make_the_call(client: TestClient) -> None:
    """A link that only reads names the link; a call for the owner only names the desktop app."""
    secret = gate.open()
    codes = [
        client.post(path, headers=_paired(secret, "orchestration:read")).json()["code"]
        for path in ("/local/engine/turns", "/local/engine/v1/sshComputers/add")
    ]
    assert codes == ["local.link_scope", "local.not_available"]
