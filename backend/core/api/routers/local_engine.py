"""The local chat engine for the desktop app's own pages.

* ``GET  /local/engine/status`` — whether the engine runs.
* ``POST /local/engine/v1/{group}/{method}`` — one method of the engine; a streamed method answers with lines of JSON.
* ``POST /local/engine/sessions/{id}/{action}`` — an action on an open sign-in, terminal, device screen or browser page.
* ``POST /local/engine/watches`` — one answer with the lines of many streamed methods.
* ``POST /local/engine/watches/{id}/{action}`` — add a streamed method to that answer, or take it away.
* ``POST /local/engine/turns`` — send a message; the chat is created when it does not exist.
* ``POST /local/engine/fork`` — copy a chat.
* ``POST /local/engine/mcp-servers`` — the user's MCP servers that a chat can turn on or off.
* ``POST /local/engine/folders`` — open a folder for chats, from a browser that used a pairing link.

Only the desktop app has these routes, and only for its one user: the engine works with the CLIs and accounts of that
person. The browser never gets the engine's address or token, and none of its headers go to the engine. The pass-through
does not take the methods that carry Skynet's tool server, because its token stays in the backend.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, NonNegativeInt, PositiveInt, StringConstraints
from pydantic.alias_generators import to_camel

from ...config import settings
from ...local import worktrees, wsl_engine
from ...local.paired_access import may_call
from ...local.picked_folders import engine_path, is_picked_for_wsl, record_chosen, record_wsl_folder
from ...local.t3 import accounts, own_modes
from ...local.t3.arguments import check_arguments
from ...local.t3.client import T3Client, T3DisconnectedError, T3EngineError
from ...local.t3.devices import check_device, check_device_host
from ...local.t3.engine import get_engine
from ...local.t3.issues import check_issue
from ...local.t3.licences import read_licences
from ...local.t3.mcp_scope import chat_mcp_servers
from ...local.t3.phone_access import check_phone_access
from ...local.t3.projects import check_project
from ...local.t3.pull_reviews import check_pull_review, is_open_path
from ...local.t3.schedules import check_schedule, scheduled_worktree
from ...local.t3.secret_sources import check_secret_source
from ...local.t3.sharing import check_guest_message, check_sharing
from ...local.t3.source_control import check_source_control
from ...local.t3.speech import check_speech
from ...local.t3.text_rules import check_text_rules
from ...local.t3.tools import get_chat_tools, tool_server_for
from ...local.t3.turn_context import as_user, keep_notices, own_text, plain_text
from ...local.t3.turns import EngineTurn, start_turn
from ...local.t3.upkeep import check_upkeep
from ...local.t3.usage_data import get_usage_data
from ...local.t3.visuals import check_visual
from ...local.t3.workflows import check_workflow
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .agent_history import ConversationWorkspace
from .local_runtime import require_local_mode

# They send a message, or start one that waits. The number is the place of the chat in the arguments.
_STARTS_MESSAGE = {
    ("turns", "resumeQueue"): 0,
    ("turns", "promoteQueued"): 0,
    ("turns", "resume"): 0,
    ("turns", "retrySetup"): 0,
    ("guestLinks", "send"): 0,
    ("homeWidgets", "ask"): 0,
    ("homeWidgets", "refresh"): 1,
}
# They move a chat to another computer, which takes the mode that the chat has now.
_MOVES_CHAT = {("handoff", "start"), ("handoff", "retry")}
# In the texts of every other method, Skynet's tags become plain text, because the text can reach an agent and must
# not look like Skynet's own notes. These texts go to a file, a search, the code host, a device, a web page or the own
# tool of an app that a chat shows, so they stay exact.
_EXACT_TEXT = {
    ("browser", "openPage"),
    ("browser", "sendFiles"),
    ("editors", "open"),
    ("editors", "link"),
    ("deviceTools", "act"),
    ("files", "find"),
    ("files", "listIgnored"),
    ("files", "save"),
    ("files", "searchText"),
    ("issues", "comment"),
    ("issues", "create"),
    ("issues", "edit"),
    ("issues", "list"),
    ("providers", "searchRegistry"),
    ("pullReviews", "comment"),
    ("pullReviews", "edit"),
    ("pullReviews", "editComment"),
    ("pullReviews", "filterOptions"),
    ("pullReviews", "reply"),
    ("pullReviews", "reviewers"),
    ("pullReviews", "submitReview"),
    ("threads", "search"),
    ("visuals", "callTool"),
    ("workflows", "saveFile"),
}
# Not here, on purpose: threads.create, threads.fork, turns.send, mcp.register, mcp.unregister and mcp.serverName.
# They carry a tool server, or need one.
# Also not here, because the backend calls them itself: keepAwake.set, slashCommands.list, providers.startUpdate,
# providers.updateState, providers.setOrder, mcpScope.get, import.used, skills.list, models.lists, models.setLists
# and models.copyLists.
_CALLS = {
    "threads": {
        "list",
        "get",
        "loadEarlier",
        "find",
        "rename",
        "regenerateTitle",
        "setArchived",
        "setPinned",
        "markRead",
        "markUnread",
        "delete",
        "search",
        "mergeBack",
        "dropUnused",
        "family",
        "linkTitles",
        "nativeWork",
        "moveToProject",
        "moveToFolder",
        "leaveProject",
    },
    "stream": {"loadEarlier"},
    "turns": {
        "stop",
        "stopState",
        "forceStop",
        "stopSubagent",
        "recovery",
        "resume",
        "retrySetup",
        "disconnect",
        "restartSession",
        "resumeQueue",
        "cancelQueued",
        "editQueued",
        "promoteQueued",
        "reorderQueued",
        "setModel",
        "setPermissionMode",
        "setInteractionMode",
    },
    "approvals": {"answerApproval", "answerQuestion", "dismissQuestion"},
    "checkpoints": {"list", "diff", "rewindOptions", "rewind"},
    "worktrees": {
        "listRefs",
        "create",
        "remove",
        "info",
        "move",
        "fastCheckout",
        "settings",
        "changeSettings",
        "newChatMode",
        "layoutCommands",
        "approveLayoutCommand",
        "cancelSetup",
    },
    "chatSettings": {"get", "change"},
    "textGeneration": {
        "get",
        "set",
        "rules",
        "changeRules",
        "generators",
        "saveGenerator",
        "setGeneratorEnabled",
        "removeGenerator",
        "testGenerator",
    },
    "projectRules": {"get", "change"},
    "keybindings": {"list", "set", "remove"},
    "editors": {"list", "open", "link"},
    "triage": {"prepare"},
    "voiceWords": {"list", "save"},
    "speech": {
        "engine",
        "downloadModel",
        "cancelDownload",
        "removeModel",
        "useModel",
        "linkModels",
        "setAcceleration",
        "setKeepLoaded",
        "prepare",
        "unload",
        "keys",
        "saveKey",
        "removeKey",
        "startSignIn",
        "signInStatus",
        "finishSignIn",
        "openRouterModels",
        "transcribe",
        "startLive",
        "sendLive",
        "finishLive",
        "stopLive",
        "cleanUpModel",
        "setCleanUpModel",
        "cleanUp",
    },
    "readAloud": {
        "voices",
        "downloadModel",
        "cancelDownload",
        "removeModel",
        "linkModels",
        "prepare",
        "start",
        "audio",
        "timings",
        "stop",
        "math",
    },
    "managedPolicy": {"get"},
    "organise": {
        "setOrder",
        "adoptOrder",
        "setDone",
        "setAutoDone",
        "snooze",
        "setGroup",
        "setTag",
        "settings",
        "changeSettings",
    },
    "skills": {"disabled", "setEnabled", "ofFolder", "setOfFolder"},
    "models": {"list", "listClis", "preferences", "setFavorite", "setDefault", "setFallback", "forNewChat"},
    "providers": {
        "list",
        "refresh",
        "save",
        "remove",
        "setColor",
        "modeLimits",
        "modelServers",
        "setModelServer",
        "disableModelServer",
        "acceptSignInAddress",
        "canRemoveInstall",
        "removeInstall",
        "startInstall",
        "cancelInstall",
        "unfinishedSignIns",
        "removeSignIn",
        "searchRegistry",
        "signOut",
        "setApiKey",
        "setUsageAccess",
    },
    "usage": {"limits", "accounts", "context", "redeemReset", "prices", "setPrice", "setName"},
    "usageSources": {"list", "refresh", "save", "setEnabled", "remove", "redeemReset"},
    "keepAwake": {"activity", "setActivity", "seen", "lastFreeze", "load"},
    "storage": {"cleanup", "changeCleanup", "runCleanup", "lastCleanup", "database", "shrinkDatabase"},
    "suggestions": {"enabled"},
    "handoff": {"linked", "options", "start", "retry", "cancel", "limit", "adopt"},
    "movedChat": {
        "loadEarlier",
        "send",
        "addFile",
        "stop",
        "forceStop",
        "choices",
        "setModel",
        "setPermissionMode",
        "setInteractionMode",
        "servers",
        "openPort",
        "closePort",
        "answerApproval",
        "answerQuestion",
        "dismissQuestion",
    },
    "projectCopies": {"browse", "prepare", "files", "start", "cancel", "retry", "dismiss"},
    "computerLinks": {
        "list",
        "here",
        "changeHere",
        "looks",
        "loads",
        "invite",
        "inviteTo",
        "connect",
        "disconnect",
        "chats",
        "ports",
        "openPort",
        "closePort",
        "startOptions",
        "start",
    },
    "projects": {
        "lookupRepository",
        "cloneSettings",
        "changeCloneSettings",
        "cloneFolder",
        "clone",
        "cancelClone",
        "retryClone",
        "removeClone",
        "repositories",
        "suggestedRepositories",
        "addRepository",
        "removeRepository",
        "addableToWorktree",
        "addToWorktree",
        "settleActions",
        "setSettleAction",
        "setupActions",
        "setSetupAction",
        "defaultModel",
        "setDefaultModel",
    },
    "outsideApps": {"setEnabled", "allow", "deny"},
    "connect": {
        "signIn",
        "cancelSignIn",
        "signOut",
        "setAccess",
        "setLiveActivities",
        "check",
        "setDeviceApproval",
        "approveDevice",
        "revokeDevice",
        "allowJoin",
        "rejectJoin",
        "sendEmailCode",
        "confirmEmailCode",
        "connectComputer",
    },
    "guestLinks": {"overview", "setEnabled", "create", "close", "send", "dismiss"},
    "sshComputers": {
        "hosts",
        "add",
        "distros",
        "addWsl",
        "wslHome",
        "openWslFolder",
        "cancelAdd",
        "answer",
        "dismissPrompt",
        "reconnect",
        "remove",
    },
    "requests": {
        "read",
        "saveSecret",
        "saveReference",
        "declineSecret",
        "storeSecret",
        "storeReference",
        "useLinked",
        "declineLink",
        "declineHandoff",
        "closeReport",
        "sendToMaker",
    },
    "browser": {
        "stopServer",
        "agentAccess",
        "setAgentAccess",
        "report",
        "clearProfile",
        "openPage",
        "closePage",
        "resizePage",
        "adjustPage",
        "readDownload",
        "sendFiles",
    },
    "homeWidgets": {"track", "refresh", "ask", "edit", "dismiss", "remove"},
    "import": {"scan", "import"},
    "changes": {"turns", "repositories", "preview", "commits", "fileContents"},
    "git": {"createBranch", "switchBranch", "pull", "init", "refreshBranch"},
    "pullRequests": {"link", "unlink", "setWatching", "resolve", "prepare"},
    "pullReviews": {
        "list",
        "locate",
        "glance",
        "summary",
        "checks",
        "get",
        "merge",
        "run",
        "comment",
        "reply",
        "setResolved",
        "setViewed",
        "submitReview",
        "react",
        "edit",
        "editComment",
        "labels",
        "setLabel",
        "reviewers",
        "requestReviewer",
        "stack",
        "runStack",
        "artifacts",
        "filterOptions",
        "breakdown",
        "chats",
        "omittedPatch",
        "commitPatch",
        "fileContents",
    },
    "sourceControl": {
        "discover",
        "publishHost",
        "publish",
        "mergeMethod",
        "setMergeMethod",
        "setOffered",
        "setAccount",
        "setHostOn",
        "saveLogin",
        "startAppSignIn",
        "appSignInState",
        "cancelAppSignIn",
        "appSignOut",
        "appAccess",
        "starred",
        "star",
    },
    "secretSources": {"list", "save", "remove", "check"},
    "reviewGuides": {"get", "write", "settings", "changeSettings"},
    "issues": {
        "list",
        "get",
        "olderComments",
        "choices",
        "create",
        "edit",
        "comment",
        "setState",
        "setLabels",
        "setAssignees",
        "states",
        "link",
        "unlink",
        "templates",
        "react",
    },
    "issueTrackers": {"list", "connect", "disconnect", "bind"},
    "files": {"browse", "list", "find", "locate", "listIgnored", "searchText", "read", "save"},
    "agentTheme": {"background"},
    "media": {"readFile", "attachments", "readAttachment"},
    "visuals": {"open", "toolInfo", "callTool", "readResource", "updateModelContext"},
    "devices": {
        "setUp",
        "refresh",
        "setAgentsAllowed",
        "agentAccess",
        "setAgentAccess",
        "start",
        "stop",
        "picture",
    },
    "deviceTools": {"detail", "act", "elements", "fold", "setFold"},
    "deviceHosts": {
        "list",
        "save",
        "remove",
        "check",
        "testComputer",
        "retry",
        "inspectTools",
        "updateTool",
        "finishSetUp",
        "turnOff",
        "stopAll",
    },
    "phoneAccess": {
        "setNetworkAccess",
        "setTailscale",
        "createLink",
        "cancelLink",
        "revokeDevice",
        "revokeAllDevices",
    },
    "diagnostics": {"read", "history", "retryMonitor", "stopProcess", "openLogs"},
    "traceServer": {"read", "save", "check"},
    "wrapped": {"read"},
    "mcp": {
        "failures",
        "signIn",
        "signInFinished",
        "approvals",
        "revokeApprovals",
        "servers",
        "serverIcons",
        "setServer",
        "setServerInFolder",
        "startServerSignIn",
        "finishServerSignIn",
        "signOutServer",
        "removeServer",
        "serverSetup",
        "saveServer",
        "foundServers",
        "agentServersOff",
        "setAgentServer",
        "signInChoice",
        "dismissSignIn",
    },
    "mcpScope": {"setChat", "setFolder"},
    "workflows": {
        "enabled",
        "run",
        "runOfChat",
        "about",
        "answer",
        "resume",
        "cancel",
        "start",
        "skippedKept",
        "ofChat",
        "chatScript",
        "files",
        "saveFile",
        "deleteFile",
    },
    "schedules": {"save", "setEnabled", "runNow", "remove", "rotateWebhook", "deliveries", "delivery"},
    "linkedSchedules": {
        "save",
        "setEnabled",
        "runNow",
        "remove",
        "rotateWebhook",
        "deliveries",
        "delivery",
        "choices",
        "branches",
    },
    "linkedImport": {"scan", "import"},
}
_Opened = AbstractAsyncContextManager[AsyncIterator[dict[str, Any]]]
_STREAMS: dict[tuple[str, str], Callable[..., _Opened]] = {
    ("stream", "open"): lambda client, chat_id: get_usage_data().watched(client.stream(chat_id)),
    ("threads", "watch"): lambda client: client.watch("threads"),
    ("providers", "watch"): lambda client: client.watch("providers"),
    ("providers", "watchInstall"): lambda client, account: client.watch("install", account),
    ("keybindings", "watch"): lambda client: client.watch("keybindings"),
    ("worktrees", "watchSetup"): lambda client, chat_id: client.watch("worktrees", chat_id),
    ("suggestions", "watch"): lambda client, chat_id: client.watch("suggestions", chat_id),
    ("handoff", "watch"): lambda client, chat_id: client.watch("handoff", chat_id),
    ("browser", "watchServers"): lambda client: client.watch("browserServers"),
    ("browser", "watchPages"): lambda client, chat_id: client.watch("browserPages", chat_id),
    ("browser", "openView"): lambda client, *args: client.open_session("browser", "openView", *args),
    ("homeWidgets", "watch"): lambda client: client.watch("homeWidgets"),
    ("agentTheme", "watch"): lambda client: client.watch("agentTheme"),
    ("visuals", "watchTheme"): lambda client, *args: client.open_session("visuals", "watchTheme", *args),
    ("git", "watchStatus"): lambda client, chat_id, *repository: client.watch("git", chat_id, *repository),
    ("git", "watchRepositories"): lambda client, chat_id: client.watch("repositories", chat_id),
    ("git", "watchBranch"): lambda client, folder: client.watch("branch", folder),
    ("pullRequests", "watchLinks"): lambda client, chat_id: client.watch("pullRequests", chat_id),
    ("pullReviews", "watch"): lambda client: client.watch("pullReviews"),
    ("issues", "watchLinks"): lambda client, chat_id: client.watch("issues", chat_id),
    ("git", "run"): lambda client, *args: client.open_session("git", "run", *args),
    ("providers", "signIn"): lambda client, *args: client.open_session("providers", "signIn", *args),
    ("terminal", "open"): lambda client, *args: client.open_session("terminal", "open", *args),
    ("devices", "watch"): lambda client: client.watch("devices"),
    ("phoneAccess", "watch"): lambda client: client.watch("phoneAccess"),
    ("projects", "watchClones"): lambda client: client.watch("clones"),
    ("outsideApps", "watch"): lambda client: client.watch("outsideApps"),
    ("connect", "watch"): lambda client: client.watch("connect"),
    ("guestLinks", "watch"): lambda client, chat_id: client.watch("guestLinks", chat_id),
    ("sshComputers", "watch"): lambda client: client.watch("sshComputers"),
    ("projectCopies", "watch"): lambda client: client.watch("projectCopies"),
    ("movedChat", "watch"): lambda client, chat_id: client.watch("movedChat", chat_id),
    ("schedules", "watch"): lambda client: client.watch("schedules"),
    ("linkedSchedules", "watch"): lambda client, environment_id: client.watch("linkedSchedules", environment_id),
    ("workflows", "watch"): lambda client: client.watch("workflows"),
    ("workflows", "watchCount"): lambda client: client.watch("workflowCount"),
    ("devices", "openScreen"): lambda client, *args: client.open_session("devices", "openScreen", *args),
    ("deviceTools", "openEvents"): lambda client, *args: client.open_session("deviceTools", "openEvents", *args),
}
# These take a folder, or an object with one, in the place of a chat.
_FOLDER_METHODS = {
    ("git", "watchBranch"),
    ("git", "refreshBranch"),
    ("editors", "open"),
    ("editors", "link"),
    ("worktrees", "listRefs"),
    ("worktrees", "create"),
    ("worktrees", "remove"),
    ("worktrees", "newChatMode"),
    ("worktrees", "layoutCommands"),
    ("worktrees", "approveLayoutCommand"),
    ("pullRequests", "resolve"),
    ("pullRequests", "prepare"),
    ("mcpScope", "setFolder"),
    ("projectRules", "get"),
    ("projectRules", "change"),
    ("schedules", "save"),
    ("skills", "ofFolder"),
    ("skills", "setOfFolder"),
    ("mcp", "setServerInFolder"),
    ("projects", "cloneFolder"),
    ("projects", "clone"),
    ("projects", "repositories"),
    ("projects", "suggestedRepositories"),
    ("projects", "addRepository"),
    ("projects", "removeRepository"),
    ("projects", "settleActions"),
    ("projects", "setupActions"),
    ("projects", "defaultModel"),
    ("projects", "setDefaultModel"),
    ("projectCopies", "prepare"),
    ("projectCopies", "files"),
    ("projectCopies", "start"),
    # The engine also takes one file, which passes when the user picked the folder that holds it.
    ("speech", "linkModels"),
    ("readAloud", "linkModels"),
}
# These work for all folders when they get no folder, or null.
_OPTIONAL_FOLDER_METHODS = {
    ("browser", "agentAccess"),
    ("browser", "setAgentAccess"),
    ("devices", "agentAccess"),
    ("devices", "setAgentAccess"),
    ("mcp", "setServer"),
    ("mcp", "startServerSignIn"),
    ("mcp", "finishServerSignIn"),
    ("mcp", "signOutServer"),
    ("mcp", "removeServer"),
    ("mcp", "serverSetup"),
    ("mcp", "saveServer"),
    ("models", "forNewChat"),
    ("projects", "changeCloneSettings"),
    ("projects", "setSettleAction"),
    ("projects", "setSetupAction"),
    ("voiceWords", "list"),
}
# These take a folder in the second place.
_SECOND_FOLDER_METHODS = {
    ("providers", "modeLimits"),
    ("threads", "moveToProject"),
    ("threads", "moveToFolder"),
    ("voiceWords", "save"),
}
_STATUS = {
    "invalid": 400,
    "unauthorized": 502,
    "forbidden": 502,
    "not_found": 404,
    "refused": 409,
    "too_large": 413,
    "unsupported": 422,
    "not_implemented": 501,
    "disconnected": 503,
}
# A line on a quiet stream shows a closed page, so its sign-in or terminal ends too.
_HEARTBEAT_SECONDS = 15.0

_ChatId = Annotated[str, StringConstraints(min_length=1, max_length=200)]


# The arguments of one method, in the order of the engine's own API.
class EngineCall(BaseModel):
    args: list[Any] = []


# The page makes the id. ``close`` needs only the id.
class EngineWatch(EngineCall):
    id: _ChatId
    group: str = ""
    method: str = ""


# The text that a captured window had on screen.
class EngineWindowText(BaseModel):
    text: Annotated[str, StringConstraints(max_length=32_000)]
    truncated: bool


# Where an element is, in pixels of the picture.
class EngineElementBounds(BaseModel):
    x: NonNegativeInt
    y: NonNegativeInt
    width: PositiveInt
    height: PositiveInt


# One element of a captured window, with the limits of T3.
class EngineWindowElement(BaseModel):
    role: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    name: Annotated[str, StringConstraints(min_length=1, max_length=1_000)] | None = None
    value: Annotated[str, StringConstraints(min_length=1, max_length=8_000)] | None = None
    description: Annotated[str, StringConstraints(min_length=1, max_length=2_000)] | None = None
    bounds: EngineElementBounds | None = None
    children: list[EngineWindowElement]


class EngineImageSize(BaseModel):
    width: PositiveInt
    height: PositiveInt


# The elements that a captured window had on screen.
class EngineWindowTree(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    image_size: EngineImageSize
    truncated: bool
    root: EngineWindowElement


# The window that a screenshot shows.
class EngineSnapShotSource(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    app: Annotated[str, StringConstraints(max_length=1_000)]
    title: Annotated[str, StringConstraints(max_length=4_000)]
    captured_at: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")]
    text: EngineWindowText | None = None
    tree: EngineWindowTree | None = None


# ``data`` is base64.
class EngineAttachment(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    name: str
    mime_type: str
    data: str
    source: EngineSnapShotSource | None = None


class EngineTurnRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    chat_id: _ChatId
    message_id: _ChatId
    text: str
    model: dict[str, Any]
    permission_mode: str
    interaction_mode: str | None = None
    folder: Annotated[str, StringConstraints(max_length=4096)]
    workspace: dict[str, Any] | None = None
    title: str
    attachments: list[EngineAttachment] = []
    delivery: Literal["queue", "steer", "restart"] | None = None
    mcp_servers: dict[str, bool] | None = None
    wizard_state: dict[str, Any] = {}
    locale: Annotated[str, StringConstraints(max_length=35)] | None = None
    timezone: Annotated[str, StringConstraints(max_length=64)] | None = None
    repository: ConversationWorkspace | None = None


class EngineForkRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    chat_id: _ChatId
    new_chat_id: _ChatId
    after_turn_id: str | None = None
    title: str | None = None
    workspace: dict[str, Any] | None = None
    side_chat: bool | None = None


# What the composer shows now. A new chat has no id in the engine yet, and its folder can be empty.
class EngineMcpServersRequest(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)

    chat_id: _ChatId | None = None
    account: Annotated[str, StringConstraints(max_length=200)]
    permission_mode: Annotated[str, StringConstraints(max_length=100)]
    folder: Annotated[str, StringConstraints(max_length=4096)] = ""


# The folder that the person chose in the folder list of a paired browser.
class EngineFolderRequest(BaseModel):
    path: Annotated[str, StringConstraints(min_length=1, max_length=4096)]


def _check_gives_own_scopes(request: Request, scopes: list[str]) -> None:
    """Refuse a pairing link that gives more than the paired browser has. The desktop app may give all.

    The engine makes the link with its own session, which has every scope, so T3's check (``auth/http.ts:564``) does not
    see the browser.

    Args:
        request: The request.
        scopes: The scopes of the new link.

    Raises:
        DomainError: 403 ``local.link_scope``.
    """
    own = getattr(request.state, "paired_scopes", None)
    if own is not None and not own.issuperset(scopes):
        raise DomainError("local.link_scope", status=403)


def _check_paired(request: Request) -> None:
    """Let only a browser that used a pairing link in. The desktop app has its own folder dialog.

    Args:
        request: The request.

    Raises:
        DomainError: 403 ``local.not_available``.
    """
    if getattr(request.state, "paired_scopes", None) is None:
        raise DomainError("local.not_available", status=403)


def _local_user(user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)]) -> AuthenticatedUser:
    """Let only the person of this desktop app in.

    Args:
        user: The signed-in caller.

    Returns:
        The caller.

    Raises:
        DomainError: 403 ``local.not_available`` for another account.
    """
    if user.username != settings.local_user_email.strip().lower():
        raise DomainError("local.not_available", status=403)
    return user


LocalUserDep = Annotated[AuthenticatedUser, Depends(_local_user)]


def _error_body(error: T3EngineError) -> dict[str, str | None]:
    """Describe an engine error for the page.

    Args:
        error: The error.

    Returns:
        ``{"code", "message", "reason"}``.
    """
    return {"code": error.code, "message": error.message, "reason": error.reason}


def _refusal(error: T3EngineError) -> JSONResponse:
    """Answer a request with an engine error.

    Args:
        error: The error.

    Returns:
        The answer with the engine's own status.
    """
    return JSONResponse(_error_body(error), status_code=_STATUS.get(error.code, 500))


def _not_a_method() -> T3EngineError:
    """Build the error for a method that the page may not call.

    Returns:
        The error.
    """
    return T3EngineError("not_found", "The chat engine does not have this method.")


def _check_folder(folder: Any) -> None:
    """Refuse a folder that the user did not pick in the app.

    Args:
        folder: The folder from the request.

    Raises:
        DomainError: 403 ``local.folder_not_picked``.
    """
    if not isinstance(folder, str) or engine_path(folder, settings.local_state_dir) is None:
        raise DomainError("local.folder_not_picked", status=403)


def _picked_path(path: str) -> str:
    """Resolve a path in a picked folder, so that the engine opens the path that the check approved.

    Args:
        path: The path from the request, after :func:`_check_folder`.

    Returns:
        The path with no links in it.

    Raises:
        DomainError: 403 ``local.folder_not_picked`` when a link changed and now points outside.
        T3EngineError: Nothing is at the path.
    """
    if wsl_engine.is_on():
        # The Linux system follows the links and checks the result in one step.
        resolved = engine_path(path, settings.local_state_dir)
        if resolved is None:
            raise DomainError("local.folder_not_picked", status=403)
        return resolved
    try:
        resolved = str(Path(path).resolve(strict=True))
    except (OSError, RuntimeError) as error:
        raise T3EngineError("not_found", "This file or folder is not there.") from error
    _check_folder(resolved)
    return resolved


def _checked_place(place: dict[str, Any]) -> Any:
    """Resolve the folder and the file to open, so that the editor gets the paths that the check approved.

    Args:
        place: The checked argument of ``editors.open`` or ``editors.link``.

    Returns:
        The argument with a folder and a file that have no links in them.

    Raises:
        DomainError: 403 ``local.folder_not_picked`` when the folder is not picked or the file is not in it.
        T3EngineError: Nothing is at the path.
    """
    # On Windows, a ``Path`` would turn a Linux path around.
    kind = PurePosixPath if wsl_engine.is_on() else Path
    folder = kind(_picked_path(place["folder"]))
    if "file" not in place:
        return {**place, "folder": str(folder)}
    file = kind(_picked_path(str(folder / place["file"])))
    if not file.is_relative_to(folder):
        raise DomainError("local.folder_not_picked", status=403)
    return {**place, "folder": str(folder), "file": str(file.relative_to(folder))}


async def _check_new_repository(folder: str, path: str) -> None:
    """Refuse a repository that the user did not pick, and that the project's own workspace file does not name.

    Args:
        folder: The project's folder.
        path: The repository's folder.

    Raises:
        DomainError: 403 ``local.folder_not_picked``.
    """
    if await asyncio.to_thread(engine_path, path, settings.local_state_dir):
        return
    suggested = await get_engine().client().call("projects", "suggestedRepositories", folder)
    if path not in [entry["path"] for entry in suggested]:
        raise DomainError("local.folder_not_picked", status=403)


def _check_repository(repository: Any) -> None:
    """Refuse a repository that is not a path inside the chat's folder. The engine then compares it with its own list.

    Args:
        repository: The repository from the request. ``None`` or an empty text is the chat's folder.

    Raises:
        T3EngineError: ``invalid`` for another value.
    """
    if repository is None or repository == "":
        return
    if (
        not isinstance(repository, str)
        or len(repository) > 4096
        or "\0" in repository
        or {"", ".", ".."}.intersection(repository.split("/"))
    ):
        raise T3EngineError("invalid", "The repository is not a path inside the folder.")


def _check_worktree(folder: str, workspace: dict[str, Any] | None) -> None:
    """Refuse an existing worktree that does not belong to the project.

    Args:
        folder: The project folder of the chat.
        workspace: The place where the chat works, if the page chose one.

    Raises:
        DomainError: 403 ``local.folder_not_picked``.
    """
    if workspace is None or workspace.get("type") != "existing-worktree":
        return
    path = str(workspace.get("path"))
    if wsl_engine.is_on():
        real = wsl_engine.real_path(path)
        # The list of the worktree itself: an agent can add any folder to the list of its project.
        trees = [] if real is None else wsl_engine.worktrees(real)
        known = real in trees[1:] and trees == wsl_engine.worktrees(folder)
    else:
        known = worktrees.find_reusable(folder, path) is not None
    if not known:
        raise DomainError("local.folder_not_picked", status=403)


async def _lines(opened: _Opened) -> AsyncGenerator[bytes, None]:
    """Give a stream of the engine as lines of JSON. The first item is empty: it only shows that the stream is open.

    Args:
        opened: The stream, not yet open.

    Yields:
        The lines. An engine error after the start is the last line.

    Raises:
        T3EngineError: The stream did not open.
    """
    async with opened as updates:
        yield b""
        pending: asyncio.Future[dict[str, Any] | None] | None = None
        try:
            while True:
                pending = pending or asyncio.ensure_future(anext(updates, None))
                # Not ``wait_for``: its cancel would lose a line.
                done, _ = await asyncio.wait({pending}, timeout=_HEARTBEAT_SECONDS)
                if not done:
                    yield b'{"type":"heartbeat"}\n'
                    continue
                line = pending.result()
                pending = None
                if line is None:
                    return
                yield json.dumps(line, ensure_ascii=False).encode() + b"\n"
        except T3EngineError as error:
            yield json.dumps({"type": "error", "error": _error_body(error)}, ensure_ascii=False).encode() + b"\n"
        finally:
            if pending is not None:
                pending.cancel()
                with contextlib.suppress(asyncio.CancelledError, T3EngineError):
                    await pending


def _open_stream(client: T3Client, group: str, method: str, args: list[Any]) -> _Opened:
    """Prepare a streamed method.

    Args:
        client: The engine's client.
        group: The method's group.
        method: The method.
        args: The arguments.

    Returns:
        The stream, not yet open.

    Raises:
        T3EngineError: The arguments do not fit.
    """
    try:
        return _STREAMS[group, method](client, *args)
    except TypeError:
        raise T3EngineError("invalid", "The arguments do not fit this method.") from None


def _check_target(group: str, method: str, args: list[Any]) -> None:
    """Refuse a call that names a repository, a device or a browser page in a wrong way.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments.

    Raises:
        T3EngineError: The arguments are wrong.
    """
    if (group, method) in {("git", "watchStatus"), ("git", "pull")} and len(args) > 1:
        _check_repository(args[1])
    if (group, method) == ("visuals", "watchTheme"):
        check_visual(group, method, args)
    check_device(group, method, args)
    check_device_host(group, method, args)
    if (group, method) == ("browser", "openView"):
        check_arguments(group, method, args)


class _Watches:
    """The streamed methods of one page on one answer. A browser opens only six connections to this server."""

    def __init__(self) -> None:
        """Start with no watch."""
        self.id = str(uuid.uuid4())
        # A slow page must slow the engine down, as it does with one answer for each watch.
        self._waiting: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(100)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # The watches whose folder is still in its check. A close takes them out.
        self.checking: set[str] = set()

    def open(self, watch_id: str, opened: _Opened) -> None:
        """Follow a stream.

        Args:
            watch_id: The page's id of the watch.
            opened: The stream, not yet open.
        """
        self.close(watch_id)
        self._tasks[watch_id] = asyncio.create_task(self._follow(watch_id, opened))

    def close(self, watch_id: str) -> None:
        """Stop following a stream.

        Args:
            watch_id: The page's id of the watch.
        """
        self.checking.discard(watch_id)
        task = self._tasks.pop(watch_id, None)
        if task is not None:
            task.cancel()

    async def _follow(self, watch_id: str, opened: _Opened) -> None:
        """Pass the lines of a stream on. Its last line is always an error, because a watch has no end of its own.

        Args:
            watch_id: The page's id of the watch.
            opened: The stream, not yet open.
        """
        error = T3EngineError("disconnected", "The stream ended.")
        try:
            async with opened as updates:
                async for line in updates:
                    await self._waiting.put({"type": "watch", "id": watch_id, "line": line})
        except T3EngineError as failure:
            error = failure
        await self._waiting.put(
            {"type": "watch", "id": watch_id, "line": {"type": "error", "error": _error_body(error)}}
        )
        # The engine is gone. An answer that stays open would hold up the stop of the app.
        if error.code == "disconnected" and len(self._tasks) == 1:
            await self._waiting.put(None)
        # Last, so that the end of the page can still stop a wait above.
        self._tasks.pop(watch_id, None)

    async def lines(self) -> AsyncGenerator[bytes, None]:
        """Give the lines of all watches.

        Yields:
            The id of this answer, and then the lines.
        """
        try:
            yield json.dumps({"type": "session", "id": self.id}).encode() + b"\n"
            while True:
                try:
                    async with asyncio.timeout(_HEARTBEAT_SECONDS):
                        line = await self._waiting.get()
                except TimeoutError:
                    yield b'{"type":"heartbeat"}\n'
                    continue
                if line is None:
                    return
                yield json.dumps(line, ensure_ascii=False).encode() + b"\n"
        finally:
            for watch_id in list(self._tasks):
                self.close(watch_id)


async def _streamed(client: T3Client, group: str, method: str, args: list[Any]) -> Response:
    """Open a streamed method. An error before the first line keeps its own status.

    Args:
        client: The engine's client.
        group: The method's group.
        method: The method.
        args: The arguments.

    Returns:
        The streamed answer.

    Raises:
        T3EngineError: The arguments do not fit, or the engine refused.
    """
    lines = _lines(_open_stream(client, group, method, args))
    await anext(lines)
    return StreamingResponse(lines, media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


def _plain(value: Any) -> Any:
    """Make Skynet's tags in the texts of an argument plain text.

    Args:
        value: The argument.

    Returns:
        The same argument with safe texts.
    """
    if isinstance(value, str):
        return plain_text(value)
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {_plain(key): _plain(item) for key, item in value.items()}
    return value


async def _queued_text(client: T3Client, chat_id: str, turn_id: str) -> str:
    """Read a waiting message.

    Args:
        client: The engine's client.
        chat_id: The chat.
        turn_id: The turn of the message.

    Returns:
        The message as the engine has it, or an empty text when it does not wait.
    """
    chat = await client.call("threads", "get", chat_id)
    return next((row["text"] for row in chat.get("queued") or [] if row["turnId"] == turn_id), "")


async def _notes_of_queued(client: T3Client, args: list[Any]) -> str:
    """Read the notes that Skynet put behind a waiting message, because the page sends them back with its edit.

    Args:
        client: The engine's client.
        args: The chat, the turn and the new text.

    Returns:
        The notes, or an empty text when the new text does not end with them.
    """
    if len(args) != 3 or not isinstance(args[2], str):
        return ""
    text = await _queued_text(client, args[0], args[1])
    notes = text[len(own_text(text)) :]
    return notes if args[2].endswith(notes) else ""


def create_local_engine_router() -> APIRouter:
    """Build the routes of the local chat engine.

    Returns:
        The router.
    """
    router = APIRouter(
        prefix="/local/engine",
        # Before the sign-in, so the routes do not exist outside the desktop app.
        dependencies=[Depends(require_local_mode)],
        include_in_schema=False,
    )
    pages: dict[str, _Watches] = {}

    @router.get("/status")
    async def status(user: LocalUserDep) -> dict[str, str | None]:
        """Tell whether the engine runs.

        Args:
            user: The person of this app.

        Returns:
            ``{"state", "message"}``.
        """
        return get_engine().status()

    @router.get("/licences")
    async def licences(user: LocalUserDep) -> dict[str, list[dict[str, str]] | None]:
        """Give the third-party licences of the engine bundle. The engine does not have to run.

        Args:
            user: The person of this app.

        Returns:
            ``{"packages"}``, with ``None`` when this build has no licence files.
        """
        return {"packages": await asyncio.to_thread(read_licences, settings.engine_entry)}

    @router.post("/v1/{group}/{method}")
    async def call(group: str, method: str, body: EngineCall, user: LocalUserDep, request: Request) -> Response:
        """Call one method of the engine.

        Args:
            group: The method's group.
            method: The method.
            body: The arguments.
            user: The person of this app.
            request: The request. It tells whether a paired browser sent it.

        Returns:
            ``{"result"}``, the lines of a streamed method, or the engine's error.
        """
        if (group, method) == ("files", "browse"):
            _check_paired(request)
        if (group, method) in _FOLDER_METHODS:
            first = body.args[0] if body.args else None
            await asyncio.to_thread(_check_folder, first.get("folder") if isinstance(first, dict) else first)
        if (group, method) in _OPTIONAL_FOLDER_METHODS and body.args:
            first = body.args[0]
            if not isinstance(first, dict):
                await asyncio.to_thread(_check_folder, first)
            elif first.get("folder") is not None:
                await asyncio.to_thread(_check_folder, first["folder"])
        if (group, method) in _SECOND_FOLDER_METHODS and len(body.args) > 1:
            await asyncio.to_thread(_check_folder, body.args[1])
        try:
            if (group, method) == ("changes", "fileContents"):
                file = body.args[1] if len(body.args) == 2 and isinstance(body.args[1], dict) else {}
                _check_repository(file.get("repository"))
                if not is_open_path(file.get("oldPath")) or not is_open_path(file.get("path")):
                    raise T3EngineError("invalid", "The app does not show this file.")
            if method == "linkModels" and body.args and isinstance(body.args[0], str):
                body.args[0] = await asyncio.to_thread(_picked_path, body.args[0])
            _check_target(group, method, body.args)
            if (group, method) == ("sourceControl", "publishHost") and len(body.args) > 2:
                _check_repository(body.args[2])
            if (group, method) == ("sourceControl", "publish") and body.args and isinstance(body.args[-1], dict):
                _check_repository(body.args[-1].get("repository"))
            if (group, method) == ("git", "run") and body.args and isinstance(body.args[0], dict):
                _check_repository(body.args[0].get("repository"))
            if (group, method) in _STREAMS:
                return await _streamed(get_engine().client(), group, method, body.args)
            if method not in _CALLS.get(group, ()):
                raise _not_a_method()
            check_arguments(group, method, body.args)
            if group == "editors" and method in {"open", "link"}:
                body.args[0] = await asyncio.to_thread(_checked_place, body.args[0])
            check_pull_review(group, method, body.args)
            check_source_control(group, method, body.args)
            check_secret_source(group, method, body.args)
            check_workflow(group, method, body.args)
            check_visual(group, method, body.args)
            check_schedule(group, method, body.args)
            if (group, method) == ("schedules", "save"):
                task = body.args[0]
                await asyncio.to_thread(_check_worktree, task["folder"], scheduled_worktree(task))
            check_project(group, method, body.args)
            if (group, method) == ("projects", "addRepository"):
                await _check_new_repository(*body.args)
            check_issue(group, method, body.args)
            check_phone_access(group, method, body.args)
            if (group, method) == ("phoneAccess", "createLink"):
                _check_gives_own_scopes(request, body.args[0]["scopes"])
            check_sharing(group, method, body.args)
            check_speech(group, method, body.args)
            check_text_rules(group, method, body.args)
            check_upkeep(group, method, body.args)
            client = get_engine().client()
            if (group, method) not in _EXACT_TEXT:
                notes = await _notes_of_queued(client, body.args) if method == "editQueued" else ""
                if notes:
                    body.args[2] = body.args[2].removesuffix(notes)
                body.args = _plain(body.args)
                if notes:
                    body.args[2] = as_user(body.args[2]) + notes
            opens_wsl = (group, method) == ("sshComputers", "openWslFolder")
            if opens_wsl:
                folder = body.args[0]["folder"]
                if not await asyncio.to_thread(is_picked_for_wsl, folder, settings.local_state_dir):
                    raise DomainError("local.folder_not_picked", status=403)
            if (group, method) == ("guestLinks", "send"):
                await check_guest_message(client, *body.args)
            cancels = (group, method) == ("turns", "cancelQueued") and len(body.args) == 2
            cancelled = await _queued_text(client, *body.args) if cancels else ""
            chat_at = _STARTS_MESSAGE.get((group, method))
            result: Any = None
            if chat_at is not None and len(body.args) > chat_at:
                joins = method == "promoteQueued"
                async with own_modes.for_user(client, str(body.args[chat_at]), joins=joins):
                    result = await client.call(group, method, *body.args)
            elif (group, method) == ("turns", "setPermissionMode") and len(body.args) > 1:
                if len(body.args) > 3:
                    raise T3EngineError("invalid", "The arguments do not fit this method.")
                await own_modes.pick(client, str(body.args[0]), *body.args[1:])
            elif (group, method) in _MOVES_CHAT:
                result = await own_modes.move(client, method, *body.args)
            else:
                result = await client.call(group, method, *body.args)
            if opens_wsl:
                await asyncio.to_thread(record_wsl_folder, result["folder"], folder, settings.local_state_dir)
            if cancels:
                keep_notices(body.args[0], cancelled)
            if (group, method) == ("usage", "redeemReset") and result["outcome"] == "reset":
                await asyncio.to_thread(accounts.limits_reset, body.args[0])
            if (group, method) == ("threads", "delete") and settings.local_state_dir:
                await own_modes.deleted(body.args[0])
                await get_chat_tools().forget(body.args[0])
            return JSONResponse({"result": result})
        except T3EngineError as error:
            return _refusal(error)

    @router.post("/watches")
    async def open_watches(user: LocalUserDep) -> Response:
        """Open one answer for all watches of a page. It starts with none.

        Args:
            user: The person of this app.

        Returns:
            The lines. The first one has the id for ``change_watches``.
        """
        page = _Watches()

        async def lines() -> AsyncGenerator[bytes, None]:
            """Give the lines, and forget the page when it goes.

            Yields:
                The lines.
            """
            pages[page.id] = page
            try:
                async with contextlib.aclosing(page.lines()) as given:
                    async for line in given:
                        yield line
            finally:
                del pages[page.id]

        return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    @router.post("/watches/{page_id}/{action}")
    async def change_watches(
        page_id: str, action: Literal["open", "close"], body: EngineWatch, request: Request, user: LocalUserDep
    ) -> Response:
        """Add a watch to a page's answer, or take it away.

        Args:
            page_id: The id from the first line of the answer.
            action: The action.
            body: The watch.
            request: The request, which carries the scopes of a browser with a pairing link.
            user: The person of this app.

        Returns:
            ``{"result": null}`` or the engine's error. A later error is a line of the watch.
        """
        try:
            page = pages.get(page_id)
            if page is None:
                raise T3EngineError("disconnected", "The page's connection is closed.")
            if action == "close":
                page.close(body.id)
            else:
                method = (body.group, body.method)
                scopes = getattr(request.state, "paired_scopes", None)
                if scopes is not None and not may_call(scopes, *method):
                    raise DomainError("local.not_available", status=403)
                # A sign-in, a terminal, a device screen and a browser page need their own answer: its end stops them.
                if method not in _STREAMS or not (body.method.startswith("watch") or method == ("stream", "open")):
                    raise _not_a_method()
                if method in _FOLDER_METHODS:
                    page.checking.add(body.id)
                    await asyncio.to_thread(_check_folder, body.args[0] if body.args else None)
                    # The page can close the watch, or go, during the check.
                    if pages.get(page_id) is not page or body.id not in page.checking:
                        raise T3EngineError("disconnected", "The page's connection is closed.")
                _check_target(*method, body.args)
                page.open(body.id, _open_stream(get_engine().client(), *method, body.args))
        except T3EngineError as error:
            return _refusal(error)
        return JSONResponse({"result": None})

    @router.post("/sessions/{session_id}/{action}")
    async def session_action(
        # The id becomes a part of the engine's path.
        session_id: Annotated[str, PathParam(pattern=r"^[A-Za-z0-9-]{1,100}$")],
        action: Literal["reply", "cancel", "write", "resize", "clear", "close"],
        body: EngineCall,
        user: LocalUserDep,
    ) -> Response:
        """Act on an open sign-in, terminal, device screen or browser page.

        Args:
            session_id: The id from the first line of the session's stream.
            action: The action.
            body: The arguments.
            user: The person of this app.

        Returns:
            ``{"result": null}`` or the engine's error.
        """
        try:
            await get_engine().client().call_session(session_id, action, *body.args)
        except T3EngineError as error:
            return _refusal(error)
        return JSONResponse({"result": None})

    @router.post("/turns")
    async def send_turn(body: EngineTurnRequest, user: LocalUserDep, request: Request) -> Response:
        """Send one message of the user.

        Args:
            body: The message and the chat's choices.
            user: The person of this app.
            request: The HTTP request, which tells whether a pairing link signed the browser in.

        Returns:
            ``{"chatId"}`` or the engine's error.

        Raises:
            DomainError: 403 when a paired browser names a repository of the owner's cloud account.
        """
        if body.repository is not None and getattr(request.state, "paired_scopes", None) is not None:
            raise DomainError("local.not_available", status=403)
        # An empty folder is a chat without a project.
        if body.folder:
            await asyncio.to_thread(_check_folder, body.folder)
        await asyncio.to_thread(_check_worktree, body.folder, body.workspace)
        turn = EngineTurn(
            chat_id=body.chat_id,
            message_id=body.message_id,
            text=body.text,
            model=body.model,
            permission_mode=body.permission_mode,
            interaction_mode=body.interaction_mode,
            folder=body.folder,
            workspace=body.workspace,
            title=body.title,
            attachments=[item.model_dump(by_alias=True, exclude_none=True) for item in body.attachments],
            delivery=body.delivery,
            unattended=False,
            mcp_servers=body.mcp_servers,
            wizard_state=body.wizard_state,
            locale=body.locale,
            timezone=body.timezone,
            repository=body.repository.model_dump(include={"repo_provider", "repository", "repo_branch"})
            if body.repository is not None
            else None,
        )
        try:
            return JSONResponse({"chatId": await start_turn(user.username, turn)})
        except T3EngineError as error:
            return _refusal(error)

    @router.post("/fork")
    async def fork(body: EngineForkRequest, user: LocalUserDep) -> Response:
        """Copy a chat and give the copy its own tool server.

        Args:
            body: The chat, the new id and the turn where the copy ends.
            user: The person of this app.

        Returns:
            ``{"result"}`` with the new chat, or the engine's error.
        """
        try:
            client = get_engine().client()
            if body.workspace is not None:
                chats = await client.call("threads", "list")
                folder = next((chat["folder"] for chat in chats if chat["id"] == body.chat_id), "")
                await asyncio.to_thread(_check_worktree, folder, body.workspace)
            request = body.model_dump(by_alias=True, exclude_none=True)
            known = bool(settings.local_state_dir) and get_chat_tools().knows(body.new_chat_id)
            tool_server = await tool_server_for(body.new_chat_id, user.username)
            if tool_server is not None:
                request["toolServer"] = tool_server
            try:
                async with own_modes.copying(client, body.chat_id, body.new_chat_id):
                    result = await client.call("threads", "fork", request)
                await own_modes.give_back(client, body.new_chat_id, "")
                return JSONResponse({"result": result})
            except T3EngineError as error:
                # After a lost answer the copy can exist, and then it needs its token.
                if tool_server is not None and not known and not isinstance(error, T3DisconnectedError):
                    await get_chat_tools().forget(body.new_chat_id)
                raise
        except T3EngineError as error:
            return _refusal(error)

    @router.post("/mcp-servers")
    async def mcp_servers(body: EngineMcpServersRequest, user: LocalUserDep) -> Response:
        """List the user's MCP servers that a chat can turn on or off, with the switches of the chat and its folder.

        Args:
            body: The chat, its folder, and the account and permission mode of the composer.
            user: The person of this app.

        Returns:
            ``{"result": {"servers", "chat", "folder"}}`` or the engine's error.
        """
        if body.folder:
            await asyncio.to_thread(_check_folder, body.folder)
        try:
            return JSONResponse(
                {
                    "result": await chat_mcp_servers(
                        user.username,
                        chat_id=body.chat_id,
                        engine_id=body.account,
                        permission_mode=body.permission_mode,
                        folder=body.folder,
                    )
                }
            )
        except T3EngineError as error:
            return _refusal(error)

    @router.post("/folders")
    async def open_folder(body: EngineFolderRequest, user: LocalUserDep, request: Request) -> Response:
        """Open a folder for chats, as the folder dialog of the desktop app does.

        Args:
            body: The absolute path of the folder.
            user: The person of this app.
            request: The request of a paired browser.

        Returns:
            ``{"result"}`` with the folder's path, its links followed.

        Raises:
            DomainError: 403 when no paired browser asks, or when Skynet opens no such folder.
        """
        _check_paired(request)
        if wsl_engine.is_on():
            raise DomainError("local.not_available", status=403)
        try:
            folder = await asyncio.to_thread(record_chosen, body.path, settings.local_state_dir)
        except (OSError, RuntimeError, ValueError) as error:
            raise DomainError("local.folder_not_allowed", status=403) from error
        return JSONResponse({"result": str(folder)})

    return router
