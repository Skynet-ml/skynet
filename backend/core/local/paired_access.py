"""What a browser that signed in with a pairing link may do in this API.

The chat engine's web gateway (``local-engine/src/web-access.ts``) is the only caller. It signs the browser in with T3's
own pairing session and sends each request on with two headers: a secret that only this process and the gateway know, and
the scopes that T3 gives the session. Every route and every engine method names the scopes that T3 asks for the same
action (``apps/server/src/auth/RpcAuthorization.ts`` and ``packages/contracts/src/clientRpcPermissions.ts`` in T3).
What is not listed here is refused, so a new route or method stays closed until somebody gives it a scope.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Collection
from contextvars import ContextVar

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ..i18n_en import t_en

PAIRED_HEADER = "x-skynet-paired"
SCOPES_HEADER = "x-skynet-paired-scopes"

# ``False`` while a request of a browser without ``providers:manage`` runs. The engine's client sends it on, and the
# engine then refuses ``/logout`` as a message (``local-engine/src/sign-out-gate.ts``), on whatever way it comes.
may_sign_out: ContextVar[bool] = ContextVar("may_sign_out", default=True)

READ = "orchestration:read"
OPERATE = "orchestration:operate"
SETTINGS = "settings:write"
PROVIDERS = "providers:manage"
MAINTAIN = "environment:maintain"
PREVIEW = "preview:operate"
DIAGNOSTICS = "diagnostics:read"
TERMINAL = "terminal:operate"
TERMINAL_READ = "terminal:read"
SOURCE = "source-control:write"
FILES_READ = "filesystem:read"
FILES_WRITE = "filesystem:write"
ACCESS_READ = "access:read"
ACCESS_WRITE = "access:write"

# The scopes that a person can give a link (``packages/shared/src/authScopeOptions.ts`` in T3).
LINK_SCOPES = frozenset(
    (
        *(READ, OPERATE, SETTINGS, PROVIDERS, MAINTAIN, PREVIEW, DIAGNOSTICS, TERMINAL, TERMINAL_READ, SOURCE),
        *(FILES_READ, FILES_WRITE, ACCESS_READ, ACCESS_WRITE, "relay:read", "relay:write", "relay:configure"),
    )
)

# The code for another computer gives all of these, so only a session that has them all may make one.
_EVERY = "+".join(
    (
        *(READ, OPERATE, SETTINGS, PROVIDERS, MAINTAIN, PREVIEW, DIAGNOSTICS, TERMINAL, TERMINAL_READ, SOURCE),
        *(FILES_READ, FILES_WRITE, ACCESS_READ, ACCESS_WRITE),
    )
)

# The methods of each group by scope. A "+" joins scopes that are all necessary.
# What stores or changes a command, a program, its arguments or its environment also needs TERMINAL, as a terminal
# gives the same power. T3 asks for less in some of these places.
_METHODS: dict[str, dict[str, str]] = {
    "agentTheme": {READ: "background watch"},
    "approvals": {OPERATE: "answerApproval answerQuestion dismissQuestion"},
    "browser": {
        READ: "agentAccess watchServers watchPages",
        f"{SETTINGS}+{OPERATE}": "setAgentAccess",
        PREVIEW: "report clearProfile openPage closePage resizePage adjustPage openView readDownload",
        f"{PREVIEW}+{FILES_READ}": "sendFiles",
        TERMINAL: "stopServer",
    },
    "changes": {READ: "turns", FILES_READ: "repositories preview commits fileContents"},
    "chatSettings": {READ: "get", f"{SETTINGS}+{OPERATE}": "change"},
    "checkpoints": {READ: "list diff rewindOptions", OPERATE: "rewind"},
    "computerLinks": {
        READ: "here",
        f"{SETTINGS}+{ACCESS_WRITE}": "changeHere",
        ACCESS_READ: "list looks loads chats ports startOptions",
        _EVERY: "invite inviteTo",
        ACCESS_WRITE: "connect disconnect openPort closePort",
        f"{ACCESS_READ}+{OPERATE}": "start",
    },
    "deviceHosts": {
        READ: "list inspectTools",
        SETTINGS: "remove finishSetUp turnOff",
        f"{SETTINGS}+{PROVIDERS}": "check",
        f"{SETTINGS}+{PROVIDERS}+{TERMINAL}": "save testComputer",
        OPERATE: "retry updateTool stopAll",
    },
    "deviceTools": {READ: "detail elements fold openEvents", OPERATE: "act setFold"},
    "devices": {
        READ: "agentAccess picture watch",
        SETTINGS: "setUp setAgentsAllowed",
        f"{SETTINGS}+{OPERATE}": "setAgentAccess",
        OPERATE: "refresh start stop openScreen",
    },
    "diagnostics": {
        DIAGNOSTICS: "read history",
        f"{MAINTAIN}+{DIAGNOSTICS}": "retryMonitor",
        MAINTAIN: "stopProcess",
        OPERATE: "openLogs",
    },
    "editors": {READ: "list link", OPERATE: "open"},
    "files": {FILES_READ: "browse list find locate listIgnored searchText read", f"{FILES_WRITE}+{TERMINAL}": "save"},
    "git": {
        READ: "refreshBranch watchStatus watchRepositories watchBranch",
        SOURCE: "createBranch switchBranch pull init",
        f"{SOURCE}+{READ}": "run",
    },
    "guestLinks": {
        READ: "overview watch",
        SETTINGS: "setEnabled",
        f"{ACCESS_WRITE}+{READ}": "create",
        ACCESS_WRITE: "close",
        OPERATE: "send dismiss",
    },
    "handoff": {
        ACCESS_READ: "options",
        READ: "linked watch limit",
        f"{OPERATE}+{ACCESS_READ}": "start retry",
        OPERATE: "cancel adopt",
    },
    "homeWidgets": {READ: "watch", OPERATE: "track refresh ask edit dismiss remove"},
    "import": {f"{READ}+{OPERATE}": "scan", OPERATE: "import"},
    "issueTrackers": {READ: "list", SETTINGS: "connect disconnect bind"},
    "issues": {
        READ: "list get olderComments choices states templates watchLinks",
        SOURCE: "create edit comment setState setLabels setAssignees react",
        OPERATE: "link unlink",
    },
    "keepAwake": {READ: "activity seen lastFreeze load"},
    "keybindings": {READ: "list watch", SETTINGS: "set remove"},
    # The same work as `schedules` and `import`, on a computer that is linked to this one.
    "linkedImport": {f"{ACCESS_READ}+{READ}+{OPERATE}": "scan", f"{ACCESS_READ}+{OPERATE}": "import"},
    "linkedSchedules": {
        f"{ACCESS_READ}+{READ}": "watch choices branches",
        f"{ACCESS_READ}+{OPERATE}": "setEnabled runNow remove rotateWebhook deliveries delivery",
        f"{ACCESS_READ}+{OPERATE}+{TERMINAL}": "save",
    },
    "managedPolicy": {READ: "get"},
    "mcp": {
        READ: "failures approvals servers serverIcons serverSetup agentServersOff signInChoice",
        SETTINGS: "revokeApprovals setAgentServer dismissSignIn",
        PROVIDERS: "setServer signIn signInFinished startServerSignIn finishServerSignIn signOutServer foundServers",
        f"{PROVIDERS}+{OPERATE}": "setServerInFolder",
        f"{SETTINGS}+{PROVIDERS}": "removeServer",
        f"{SETTINGS}+{PROVIDERS}+{TERMINAL}": "saveServer",
    },
    "mcpScope": {f"{PROVIDERS}+{OPERATE}": "setFolder", OPERATE: "setChat"},
    "media": {READ: "attachments readAttachment", f"{READ}+{FILES_READ}": "readFile"},
    "models": {READ: "list listClis preferences forNewChat", SETTINGS: "setFavorite setDefault setFallback"},
    "movedChat": {
        READ: "loadEarlier choices servers watch",
        OPERATE: "send addFile stop forceStop setModel setPermissionMode setInteractionMode answerApproval"
        " answerQuestion dismissQuestion",
        ACCESS_WRITE: "openPort closePort",
    },
    "organise": {
        READ: "settings",
        OPERATE: "setOrder adoptOrder setDone setAutoDone snooze setTag",
        SETTINGS: "setGroup changeSettings",
    },
    "phoneAccess": {
        ACCESS_READ: "watch",
        ACCESS_WRITE: "createLink cancelLink revokeDevice revokeAllDevices",
    },
    "projectCopies": {
        f"{ACCESS_READ}+{FILES_READ}": "browse files watch",
        f"{ACCESS_READ}+{FILES_READ}+{FILES_WRITE}+{SOURCE}": "cancel retry",
        f"{ACCESS_READ}+{FILES_READ}+{OPERATE}": "prepare",
        f"{ACCESS_READ}+{FILES_READ}+{FILES_WRITE}+{SOURCE}+{OPERATE}": "start",
        f"{ACCESS_READ}+{OPERATE}": "dismiss",
    },
    "projectRules": {READ: "get", f"{SETTINGS}+{OPERATE}": "change"},
    "projects": {
        READ: "lookupRepository cloneSettings settleActions setupActions defaultModel watchClones",
        SETTINGS: "changeCloneSettings setDefaultModel",
        f"{SETTINGS}+{OPERATE}+{TERMINAL}": "setSettleAction setSetupAction",
        SOURCE: "clone cancelClone retryClone addToWorktree",
        FILES_READ: "cloneFolder repositories suggestedRepositories addableToWorktree",
        OPERATE: "removeClone addRepository removeRepository",
    },
    "providers": {
        READ: "list refresh modeLimits canRemoveInstall searchRegistry watch watchInstall",
        f"{SETTINGS}+{PROVIDERS}+{TERMINAL}": "save setApiKey signOut signIn",
        f"{SETTINGS}+{PROVIDERS}": "remove",
        OPERATE: "modelServers",
        f"{PROVIDERS}+{TERMINAL}": "setModelServer disableModelServer startInstall removeInstall",
        PROVIDERS: "setColor setUsageAccess acceptSignInAddress cancelInstall unfinishedSignIns removeSignIn",
    },
    "pullRequests": {
        READ: "resolve watchLinks",
        OPERATE: "link unlink setWatching",
        f"{SOURCE}+{OPERATE}": "prepare",
    },
    "pullReviews": {
        READ: "list locate glance summary checks get labels reviewers stack artifacts filterOptions breakdown chats"
        " omittedPatch commitPatch fileContents watch",
        SOURCE: "merge run comment reply setResolved setViewed submitReview react edit editComment setLabel"
        " requestReviewer runStack",
    },
    "readAloud": {
        # It names the folder of a linked model, which T3 shows only with the files scope.
        f"{OPERATE}+{FILES_READ}": "voices",
        SETTINGS: "downloadModel cancelDownload removeModel",
        f"{SETTINGS}+{FILES_READ}": "linkModels",
        OPERATE: "prepare start audio timings stop math",
    },
    "requests": {
        READ: "read",
        OPERATE: "saveSecret declineSecret storeSecret declineHandoff closeReport sendToMaker",
        f"{OPERATE}+{PROVIDERS}": "saveReference storeReference",
        f"{ACCESS_READ}+{ACCESS_WRITE}": "useLinked",
        ACCESS_WRITE: "declineLink",
    },
    "reviewGuides": {READ: "get settings", OPERATE: "write", SETTINGS: "changeSettings"},
    "schedules": {
        READ: "watch",
        OPERATE: "setEnabled runNow remove rotateWebhook deliveries delivery",
        f"{OPERATE}+{TERMINAL}": "save",
    },
    "secretSources": {
        READ: "list",
        f"{SETTINGS}+{PROVIDERS}": "remove check",
        f"{SETTINGS}+{PROVIDERS}+{TERMINAL}": "save",
    },
    "skills": {READ: "disabled ofFolder", SETTINGS: "setEnabled", f"{SETTINGS}+{OPERATE}": "setOfFolder"},
    "sourceControl": {
        READ: "discover publishHost mergeMethod appAccess starred",
        SETTINGS: "setMergeMethod setOffered setAccount setHostOn startAppSignIn appSignInState"
        " cancelAppSignIn appSignOut",
        f"{SETTINGS}+{PROVIDERS}": "saveLogin",
        SOURCE: "publish star",
    },
    "speech": {
        f"{OPERATE}+{FILES_READ}": "engine",
        OPERATE: "prepare unload transcribe startLive sendLive finishLive stopLive cleanUp",
        SETTINGS: "downloadModel cancelDownload removeModel useModel setAcceleration setKeepLoaded keys saveKey"
        " removeKey startSignIn signInStatus finishSignIn openRouterModels setCleanUpModel cleanUpModel",
        f"{SETTINGS}+{FILES_READ}": "linkModels",
    },
    "storage": {
        READ: "cleanup lastCleanup database",
        SETTINGS: "changeCleanup runCleanup",
        MAINTAIN: "shrinkDatabase",
    },
    "stream": {READ: "open loadEarlier"},
    "suggestions": {SETTINGS: "enabled", READ: "watch"},
    "terminal": {TERMINAL: "open"},
    "textGeneration": {
        READ: "get rules",
        SETTINGS: "set changeRules generators testGenerator",
        f"{SETTINGS}+{PROVIDERS}": "saveGenerator setGeneratorEnabled removeGenerator",
    },
    "threads": {
        READ: "list get loadEarlier find search family linkTitles nativeWork watch",
        OPERATE: "rename regenerateTitle setArchived setPinned markRead markUnread delete mergeBack dropUnused"
        " moveToProject moveToFolder leaveProject",
    },
    "traceServer": {READ: "read", SETTINGS: "save check"},
    "triage": {OPERATE: "prepare"},
    "turns": {
        READ: "stopState",
        OPERATE: "stop forceStop stopSubagent recovery resume retrySetup disconnect restartSession resumeQueue"
        " cancelQueued editQueued promoteQueued reorderQueued setModel setPermissionMode setInteractionMode",
    },
    "usage": {
        READ: "limits accounts context",
        DIAGNOSTICS: "prices",
        SETTINGS: "setPrice setName",
        PROVIDERS: "redeemReset",
    },
    "usageSources": {READ: "list refresh", PROVIDERS: "save setEnabled remove redeemReset"},
    "visuals": {READ: "open toolInfo readResource watchTheme", OPERATE: "callTool updateModelContext"},
    "voiceWords": {READ: "list", f"{SETTINGS}+{OPERATE}": "save"},
    "workflows": {
        READ: "run runOfChat about ofChat chatScript watch watchCount",
        SETTINGS: "enabled skippedKept",
        OPERATE: "answer resume cancel start",
        FILES_READ: "files",
        TERMINAL: "saveFile deleteFile",
    },
    "worktrees": {
        READ: "listRefs info settings watchSetup",
        SOURCE: "create remove",
        OPERATE: "move cancelSetup",
        SETTINGS: "fastCheckout changeSettings",
        FILES_READ: "newChatMode layoutCommands",
        TERMINAL: "approveLayoutCommand",
    },
    "wrapped": {f"{DIAGNOSTICS}+{ACCESS_READ}+{READ}": "read"},
}

# The work of the desktop app on its own computer. T3 does it in its desktop process, or keeps it from a paired client.
REFUSED: frozenset[tuple[str, str]] = frozenset(
    (group, method)
    for group, methods in {
        "connect": "signIn cancelSignIn signOut setAccess setLiveActivities check setDeviceApproval approveDevice"
        " revokeDevice allowJoin rejectJoin watch sendEmailCode confirmEmailCode connectComputer",
        "keepAwake": "setActivity",
        "outsideApps": "setEnabled allow deny watch",
        "phoneAccess": "setNetworkAccess setTailscale",
        "sshComputers": "hosts add distros addWsl wslHome openWslFolder cancelAdd answer dismissPrompt reconnect remove"
        " watch",
    }.items()
    for method in methods.split()
)

_SCOPES = {
    (group, method): frozenset(scopes.split("+"))
    for group, by_scope in _METHODS.items()
    for scopes, methods in by_scope.items()
    for method in methods.split()
}

_ENGINE_CALL = re.compile(r"/local/engine/v1/([A-Za-z]+)/([A-Za-z]+)")
_CHAT = r"/agent/conversations/[^/]+"
_TERMINAL = r"/local/terminal/[^/]+"
# The other routes that the chat screens use. ``""`` is a route with public data only.
_ROUTES: tuple[tuple[str, str, str], ...] = (
    ("GET", r"/local/engine/(status|licences)", READ),
    # Each watch gets its own check when the page opens it, and a session id goes only to the page that opened it.
    ("POST", r"/local/engine/watches(/[^/]+/(open|close))?", READ),
    ("POST", r"/local/engine/sessions/[^/]+/(reply|cancel|write|resize|clear|close)", READ),
    ("POST", r"/local/engine/(turns|fork)", OPERATE),
    ("POST", r"/local/engine/mcp-servers", READ),
    # A new folder for chats. T3 asks these two scopes: one to look at the folders, one to add the project.
    ("POST", r"/local/engine/folders", f"{OPERATE}+{FILES_READ}"),
    # Each of them reads only inside a folder that the person opened, and no secret or ignored file.
    ("GET", r"/connectors/local/(tree|file|search|raw)", FILES_READ),
    ("GET", r"/local/engine/chats/[^/]+/tool-events", READ),
    ("POST", r"/local/engine/chats/[^/]+/tool-gate", OPERATE),
    ("GET", r"/agent/conversations", READ),
    ("GET", _CHAT, READ),
    ("PATCH|DELETE", _CHAT, OPERATE),
    ("PUT|DELETE", f"{_CHAT}/archive", OPERATE),
    ("POST|DELETE", f"{_CHAT}/seen", OPERATE),
    ("POST", f"{_CHAT}/fork", OPERATE),
    ("GET", f"{_CHAT}/(rewind|branches|changes|pull-requests)", READ),
    ("POST", f"{_CHAT}/rewind", OPERATE),
    ("POST", f"{_CHAT}/branch", SOURCE),
    ("POST", r"/agent/conversations/bulk-delete", OPERATE),
    ("POST", r"/agent/media", OPERATE),
    ("GET", r"/agent/media/[^/]+", READ),
    ("DELETE", r"/agent/media/[^/]+", OPERATE),
    ("GET", r"/optimizations/generalist-agent/(cli-schedules|turns/[^/]+/events)", READ),
    ("POST", r"/local/cli-sessions/links", READ),
    # As `import.scan`: the list can start a CLI, so it also needs the scope to operate.
    ("GET", r"/local/cli-sessions", f"{READ}+{OPERATE}"),
    ("POST", r"/local/cli-sessions/(import|delete)", OPERATE),
    # The screen picks the account of a turn from this list. T3 shows a reader the same names.
    ("GET", r"/local/host-cli/accounts", READ),
    ("GET", r"/local/host-cli/(models|commands|providers)", READ),
    # As `providers.save`: a program, a flag or a variable can start a program. The route keeps back each value of a
    # variable. The sign-in, the install and the removal of a CLI stay with the owner's window.
    ("GET", r"/local/host-cli/providers/[^/]+/settings", READ),
    ("PUT", r"/local/host-cli/providers/[^/]+/settings", f"{SETTINGS}+{PROVIDERS}+{TERMINAL}"),
    # The commands come from files of the computer and can hold a password. T3 has no list of them.
    ("GET", r"/local/host-cli/hooks", f"{READ}+{FILES_READ}"),
    ("GET", r"/local/(skills|status|host-warnings|agent-activity|project-actions)", READ),
    ("POST", r"/local/project-actions/(save|delete|reset)", f"{SETTINGS}+{OPERATE}+{TERMINAL}"),
    ("POST", r"/local/project-actions/trust", TERMINAL),
    ("GET", r"/local/worktrees/(options|settings|project|conversations/[^/]+)", READ),
    ("PUT", r"/local/worktrees/settings", SETTINGS),
    # It holds the command that runs in each new worktree.
    ("PUT", r"/local/worktrees/project", f"{SETTINGS}+{OPERATE}+{TERMINAL}"),
    ("DELETE", r"/local/worktrees/conversations/[^/]+", SOURCE),
    ("GET", f"{_TERMINAL}/(output|activity)", TERMINAL_READ),
    ("POST|DELETE", _TERMINAL, TERMINAL),
    ("POST", f"{_TERMINAL}/(input|run|resize|clear|adopt)", TERMINAL),
    ("GET", r"/local/cli-usage(/tokens(/progress)?)?", DIAGNOSTICS),
    ("GET", r"/models(/for-agent|/fast-mode)?", READ),
    ("GET", r"/models/logos/[^/]+", ""),
)
_COMPILED = tuple(
    (frozenset(methods.split("|")), re.compile(path), frozenset(scope.split("+") if scope else []))
    for methods, path, scope in _ROUTES
)


class _Gate:
    """The secret of the gateway that runs now."""

    def __init__(self) -> None:
        """Start with no gateway."""
        self._secret: str | None = None

    def open(self) -> str:
        """Make the secret of a new gateway. The one of an earlier gateway ends.

        Returns:
            The secret.
        """
        self._secret = secrets.token_urlsafe(32)
        return self._secret

    def close(self) -> None:
        """Forget the secret, so that no paired request gets in."""
        self._secret = None

    def knows(self, value: str) -> bool:
        """Tell whether a request comes from the gateway.

        Args:
            value: The secret from the request.

        Returns:
            ``True`` for the secret of the gateway that runs now.
        """
        return self._secret is not None and secrets.compare_digest(value.encode(), self._secret.encode())


gate = _Gate()


def may_call(granted: Collection[str], group: str, method: str) -> bool:
    """Tell whether a paired browser may use one method of the engine.

    Args:
        granted: The scopes of the browser's session.
        group: The method's group.
        method: The method.

    Returns:
        ``True`` when the session has every scope that the method needs.
    """
    needed = _SCOPES.get((group, method))
    return needed is not None and needed <= set(granted)


def may_request(granted: Collection[str], method: str, path: str) -> bool:
    """Tell whether a paired browser may use one route.

    Args:
        granted: The scopes of the browser's session.
        method: The HTTP method.
        path: The decoded path.

    Returns:
        ``True`` when the route is open to paired browsers and the session has its scopes.
    """
    called = _ENGINE_CALL.fullmatch(path)
    if called is not None:
        return method == "POST" and may_call(granted, called[1], called[2])
    return any(
        method in methods and pattern.fullmatch(path) is not None and needed <= set(granted)
        for methods, pattern, needed in _COMPILED
    )


class PairedAccessMiddleware:
    """Refuse what a paired browser may not do, before the request reaches a route."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the app.

        Args:
            app: The next ASGI app.
        """
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check a request that carries the gateway's header. Others pass unchanged.

        Args:
            scope: The ASGI scope.
            receive: The ASGI receive function.
            send: The ASGI send function.
        """
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        secret = headers.get(PAIRED_HEADER)
        if secret is None:
            await self._app(scope, receive, send)
            return
        granted = frozenset(headers.get(SCOPES_HEADER, "").split())
        if scope["type"] != "http" or not gate.knows(secret):
            await _refuse(scope, receive, send)
            return
        if not may_request(granted, scope["method"], scope["path"]):
            # Another link could do it, so the person must not read that only the desktop app can.
            other = may_request(_EVERY.split("+"), scope["method"], scope["path"])
            await _refuse(scope, receive, send, "local.link_scope" if other else "local.not_available")
            return
        scope.setdefault("state", {})["paired_scopes"] = granted
        token = may_sign_out.set(PROVIDERS in granted)
        try:
            await self._app(scope, receive, send)
        finally:
            may_sign_out.reset(token)


async def _refuse(scope: Scope, receive: Receive, send: Send, code: str = "local.not_available") -> None:
    """Answer 403. Not 401: the page signs out after a 401.

    Args:
        scope: The ASGI scope.
        receive: The ASGI receive function.
        send: The ASGI send function.
        code: The reason, as an i18n key.
    """
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    answer = JSONResponse({"error": code, "code": code, "detail": t_en(code), "params": {}}, status_code=403)
    await answer(scope, receive, send)
