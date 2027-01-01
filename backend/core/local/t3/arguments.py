"""Checks of the arguments that the page sends to the parts of the chat engine that act outside one chat."""

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .client import T3EngineError
from .secret_sources import is_secret_reference

_LONGEST_TEXT = 100
_LONGEST_ID = 200
_LONGEST_REQUEST = 20_000
# The engine builds the id of an agent's request from the ids of its chat and its call.
_LONGEST_REQUEST_ID = 1_000
_LONGEST_SECRET = 4_096
_LONGEST_ADDRESS = 2_048
_LONGEST_CALLBACK = 16_384
_LONGEST_PATH = 4_096
_MOST_SECRETS = 20
_MOST_APPROVALS = 1_000
_TRACE_SIGNALS = ("traces", "metrics", "logs")
# The lengths that T3 shows for the history of its processes. `True` equals 1, which is not one of them.
_HISTORY_MINUTES = frozenset({5, 15, 30, 60})
_CHECKED = frozenset(
    {
        "diagnostics",
        "wrapped",
        "handoff",
        "homeWidgets",
        "requests",
        "browser",
        "traceServer",
        "skills",
        "editors",
        "triage",
    }
)
_CHECKED_METHODS = frozenset(
    {
        ("threads", "family"),
        ("threads", "nativeWork"),
        ("threads", "moveToProject"),
        ("threads", "moveToFolder"),
        ("threads", "leaveProject"),
        ("turns", "stopState"),
        ("turns", "forceStop"),
        ("turns", "recovery"),
        ("turns", "resume"),
        ("turns", "retrySetup"),
        ("turns", "disconnect"),
        ("turns", "restartSession"),
        ("worktrees", "cancelSetup"),
        ("mcp", "revokeApprovals"),
        ("mcp", "servers"),
        ("mcp", "serverIcons"),
        ("mcp", "setServer"),
        ("mcp", "setServerInFolder"),
        ("mcp", "startServerSignIn"),
        ("mcp", "finishServerSignIn"),
        ("mcp", "signOutServer"),
        ("mcp", "removeServer"),
        ("mcp", "serverSetup"),
        ("mcp", "saveServer"),
        ("mcp", "foundServers"),
        ("mcp", "agentServersOff"),
        ("mcp", "setAgentServer"),
        ("mcp", "signInChoice"),
        ("mcp", "dismissSignIn"),
        ("devices", "agentAccess"),
        ("devices", "setAgentAccess"),
        ("providers", "setColor"),
        ("providers", "modeLimits"),
        ("providers", "modelServers"),
        ("providers", "setApiKey"),
        ("providers", "setModelServer"),
        ("providers", "disableModelServer"),
        ("providers", "acceptSignInAddress"),
        ("providers", "canRemoveInstall"),
        ("providers", "removeInstall"),
        ("providers", "startInstall"),
        ("providers", "cancelInstall"),
        ("providers", "unfinishedSignIns"),
        ("providers", "removeSignIn"),
    }
)
# The largest process id of Linux. macOS has a lower one.
_LARGEST_PID = 2**22
_LARGEST_PORT = 65_535
# JavaScript counts exactly up to here.
_LARGEST_COUNT = 2**53 - 1
# The engine's own limits for the profiles of the browser.
_MOST_PROFILES = 24
_LONGEST_PROFILE_NAME = 48
_LONGEST_SKILL_NAME = 200
# The same as the longest message of Skynet's own feedback form.
_LONGEST_REASON = 8_000
_MOST_SERVER_ROWS = 500
_PROFILE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# The engine's own limits for a page of its browser.
_LONGEST_PAGE_ID = 128
_SHORTEST_SIDE = 240
_LONGEST_SIDE = 3_840
_LARGEST_AREA = 3_840 * 2_160
_ZOOMS = frozenset({0.25, 0.33, 0.5, 0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3, 4, 5})
_COLOR_SCHEMES = ("system", "light", "dark")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _is_skill_name(value: Any) -> bool:
    """Tell whether a value is the name of a skill.

    Args:
        value: The value from the request.

    Returns:
        True for one line of text that is not empty.
    """
    return isinstance(value, str) and 0 < len(value.strip()) <= _LONGEST_SKILL_NAME and value.isprintable()


def _is_time(value: Any) -> bool:
    """Tell whether a value is a time with its zone.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for an ISO time.
    """
    if not isinstance(value, str) or len(value) > _LONGEST_TEXT:
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _is_time_zone(value: Any) -> bool:
    """Tell whether a value names a time zone.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a name like ``Europe/Paris``.
    """
    if not isinstance(value, str) or not value or len(value) > _LONGEST_TEXT:
        return False
    try:
        ZoneInfo(value)
    except (KeyError, ValueError, OSError):
        return False
    return True


def _are_texts(*values: Any) -> bool:
    """Tell whether every value is a text of a tool server's form.

    Args:
        *values: The values from the request. An empty text is allowed.

    Returns:
        ``True`` when the engine can read each of them. The engine itself checks what they say.
    """
    return all(isinstance(value, str) and len(value) <= _LONGEST_CALLBACK for value in values)


def _is_server_value(value: Any) -> bool:
    """Tell whether a value is a variable or a header of a tool server.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a name, a value and the secret mark, with the name of a saved secret when there is one.
    """
    match value:
        case {"name": name, "value": text, "secret": bool(), **rest} if rest.keys() <= {"savedAs"}:
            return _are_texts(name, text, *rest.values())
    return False


def _is_server_setup(value: Any) -> bool:
    """Tell whether a value is the form of a tool server.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for all fields of the form and no others.
    """
    match value:
        case {
            "kind": "command" | "address",
            "command": command,
            "args": list(args),
            "address": address,
            "values": list(values),
            "client": client,
            **rest,
        } if (
            rest.keys() <= {"startsWithChat"}
            and all(isinstance(start, bool) for start in rest.values())
            and max(len(args), len(values)) <= _MOST_SERVER_ROWS
            and _are_texts(command, address, *args)
            and all(map(_is_server_value, values))
        ):
            match client:
                case None:
                    return True
                case {
                    "id": name,
                    "secret": secret,
                    "secretSaved": bool(),
                    "issuer": issuer,
                    "tokenAddress": token_address,
                    **more,
                }:
                    return not more and _are_texts(name, secret, issuer, token_address)
    return False


def _are_ids(*values: Any) -> bool:
    """Tell whether each value can be an id of the engine.

    Args:
        *values: The values from the request.

    Returns:
        ``True`` when all are texts of a normal length.
    """
    return all(isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_ID for value in values)


def _is_tool_approval(value: Any) -> bool:
    """Tell whether a value names one tool that Codex may always use.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for exactly the project, the account, the engine's tool server and the tool.
    """
    return (
        isinstance(value, dict)
        and set(value) == {"project", "account", "server", "tool"}
        and value["server"] in ("t3-code", "t3-code-direct")
        and _are_ids(value["project"], value["account"], value["tool"])
    )


def _is_request(value: Any) -> bool:
    """Tell whether a value is a message for an agent.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a text that is not empty and not too long.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_REQUEST


def _is_widget_request(value: Any) -> bool:
    """Tell whether a value is the engine's ``HomeWidgetRequest``.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when a new widget has no id and each other request has one.
    """
    match value:
        case {"kind": "new", "chatId": chat_id, "request": request, **rest} if not rest:
            return _are_ids(chat_id) and _is_request(request)
        case {
            "kind": "changing" | "refreshing",
            "chatId": chat_id,
            "request": request,
            "widgetId": widget_id,
            **rest,
        } if not rest:
            return _are_ids(chat_id, widget_id) and _is_request(request)
    return False


def _is_widget_edit(value: Any) -> bool:
    """Tell whether a value is the engine's ``HomeWidgetEdit``.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for one checked item or one new count, with the text that it was made on.
    """
    match value:
        case {
            "type": "item",
            "element": int() as element,
            "item": int() as item,
            "text": str() as text,
            "done": bool(),
            **rest,
        } if not rest:
            return 0 <= element <= _LARGEST_COUNT and 0 <= item <= _LARGEST_COUNT and len(text) <= _LONGEST_ID
        case {"type": "counter", "element": int() as element, "label": str() as label, "value": int() as count, **rest} if (
            not rest
        ):
            return 0 <= element <= _LARGEST_COUNT and len(label) <= _LONGEST_ID and abs(count) <= _LARGEST_COUNT
    return False


def _is_profile_id(value: Any) -> bool:
    """Tell whether a value can be the id of a browser profile.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a short text that is safe in a file name.
    """
    return isinstance(value, str) and _PROFILE_ID.fullmatch(value) is not None


def _is_profile(value: Any) -> bool:
    """Tell whether a value is the engine's ``BrowserProfile``.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a profile with a short name.
    """
    match value:
        case {"id": profile_id, "name": str(name), "kind": "persistent" | "incognito", **rest} if not rest:
            return _is_profile_id(profile_id) and 0 < len(name.strip()) <= len(name) <= _LONGEST_PROFILE_NAME
    return False


def _is_browser_report(value: Any) -> bool:
    """Tell whether a value is the engine's ``BrowserReport``.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when each profile fits and the default one is among them.
    """
    match value:
        case {
            "profiles": list(profiles),
            "defaultProfileId": str(default_id),
            "recordingFrameRate": 30 | 60,
            "linkTarget": "system" | "app",
            **rest,
        } if not rest:
            return (
                len(profiles) <= _MOST_PROFILES
                and all(_is_profile(profile) for profile in profiles)
                and default_id in [profile["id"] for profile in profiles]
            )
    return False


def _is_page(chat_id: Any, page_id: Any) -> bool:
    """Tell whether two values name a page of the engine's own browser.

    Args:
        chat_id: The chat from the request.
        page_id: The page from the request.

    Returns:
        ``True`` for two ids.
    """
    return _are_ids(chat_id, page_id) and len(page_id) <= _LONGEST_PAGE_ID


def _is_page_size(value: Any) -> bool:
    """Tell whether a value is a size for a page. ``None`` lets the page follow its place on the screen.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for ``None`` and for a size that the engine takes.
    """
    match value:
        case None:
            return True
        case {"width": int(width), "height": int(height), **rest} if not rest:
            return (
                min(width, height) >= _SHORTEST_SIDE
                and max(width, height) <= _LONGEST_SIDE
                and width * height <= _LARGEST_AREA
            )
    return False


def _is_page_change(value: Any) -> bool:
    """Tell whether a value changes how a page looks, or loads it again.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for known changes only.
    """
    if not isinstance(value, dict) or not value:
        return False
    for name, change in value.items():
        # `True` equals the zoom 1.
        if name == "zoom":
            known = isinstance(change, int | float) and not isinstance(change, bool) and change in _ZOOMS
        elif name == "colorScheme":
            known = change in _COLOR_SCHEMES
        elif name == "clear":
            known = change in ("cookies", "cache")
        else:
            known = name == "hardReload" and change is True
        if not known:
            return False
    return True


def _is_new_page(value: Any) -> bool:
    """Tell whether a value asks for a new page.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a chat with an optional address, size, color scheme and zoom.
    """
    if not isinstance(value, dict) or not _are_ids(value.get("chatId")):
        return False
    look = {name: value[name] for name in ("colorScheme", "zoom") if name in value}
    return (
        value.keys() <= {"chatId", "url", "size", "colorScheme", "zoom"}
        and ("url" not in value or _is_address(value["url"]))
        and _is_page_size(value.get("size"))
        and (not look or _is_page_change(look))
    )


def _is_request_id(value: Any) -> bool:
    """Tell whether a value can be the id of what an agent asked for.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a text of a normal length.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_REQUEST_ID


def _is_secret(value: Any) -> bool:
    """Tell whether a value can be a secret that the user typed.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a text that is not empty and that the engine can keep.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_SECRET


def _are_secrets(values: Any) -> bool:
    """Tell whether a value has the user's secrets by the name of their field.

    Args:
        values: The value from the request. The name of a request's only field is empty.

    Returns:
        ``True`` for a few secrets, each with a name.
    """
    return (
        isinstance(values, dict)
        and 0 < len(values) <= _MOST_SECRETS
        and all(len(name) <= _LONGEST_ID and _is_secret(value) for name, value in values.items())
    )


def _is_address(value: Any) -> bool:
    """Tell whether a value is a web address that the user typed.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for an http or https address with a computer name.
    """
    if not isinstance(value, str) or len(value) > _LONGEST_ADDRESS or not value.isprintable() or " " in value:
        return False
    try:
        parts = urlsplit(value)
        # A wrong port raises only when it is read.
        return parts.scheme in {"http", "https"} and bool(parts.hostname) and parts.port != 0
    except ValueError:
        return False


def _is_trace_change(value: Any) -> bool:
    """Tell whether a value has new addresses for the user's own trace server.

    Args:
        value: The value from the request. An empty address switches its signal off.

    Returns:
        ``True`` for one or more known signals.
    """
    return (
        isinstance(value, dict)
        and bool(value)
        and all(signal in _TRACE_SIGNALS and (url == "" or _is_address(url)) for signal, url in value.items())
    )


def _is_place(value: dict[str, Any]) -> bool:
    """Tell whether the value names nothing, a file, or a line of a file in the folder.

    Args:
        value: The other fields of the request.

    Returns:
        ``True`` when it fits.
    """
    match value:
        case {"file": str(file), **rest} if (
            len(file) <= _LONGEST_PATH and "\0" not in file and not {"", ".", ".."}.intersection(file.split("/"))
        ):
            line = rest.pop("line", 1)
            return not rest and type(line) is int and line >= 1
        case _:
            return not value


def check_arguments(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the groups in ``_CHECKED``. Other methods pass.

    The error never repeats an argument, because one of them can be a secret.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    match group, method, args:
        case (
            ("threads", "family" | "nativeWork" | "leaveProject", [chat_id])
            | ("turns", "stopState" | "recovery" | "resume" | "disconnect" | "restartSession", [chat_id])
            | ("worktrees", "cancelSetup", [chat_id])
        ) if _are_ids(chat_id):
            return
        # The route checks the folder itself.
        case "threads", "moveToProject" | "moveToFolder", [chat_id, str()] if _are_ids(chat_id):
            return
        case "turns", "forceStop", [_] | [_, _] if _are_ids(*args):
            return
        case "turns", "retrySetup", [_, _] if _are_ids(*args):
            return
        case "diagnostics", "read", [] | [bool()]:
            return
        case "diagnostics", "openLogs" | "retryMonitor", []:
            return
        case "diagnostics", "history", [int(minutes)] if minutes in _HISTORY_MINUTES:
            return
        case "diagnostics", "stopProcess", [int(pid), started_at] if not isinstance(pid, bool):
            # 0 and negative ids mean a group of processes, and 1 is the system.
            if 1 < pid <= _LARGEST_PID and _is_time(started_at):
                return
        case "traceServer", "read", []:
            return
        case "traceServer", "save", [change] if _is_trace_change(change):
            return
        case "traceServer", "check", [signal, url] if signal in _TRACE_SIGNALS and _is_address(url):
            return
        case "skills", "disabled", []:
            return
        case "skills", "setEnabled", [name, bool()] if _is_skill_name(name):
            return
        # The route checks the folders itself.
        case "skills", "ofFolder", [str()]:
            return
        case "skills", "setOfFolder", [{"folder": str(), "name": name, "on": bool() | None, **rest}] if (
            not rest and _is_skill_name(name)
        ):
            return
        case "mcp", "setServerInFolder", [{"folder": str(), "name": name, "on": bool() | None, **rest}] if (
            not rest and _is_skill_name(name)
        ):
            return
        case "mcp", "servers" | "serverIcons" | "agentServersOff" | "foundServers", []:
            return
        case "mcp", "setAgentServer", [name, bool()] if _is_skill_name(name):
            return
        case "mcp", "signInChoice" | "dismissSignIn", [name] if _is_skill_name(name):
            return
        case "mcp", "setServer", [{"name": name, "folder": str() | None, "on": bool(), **rest}] if (
            not rest and _is_skill_name(name)
        ):
            return
        case (
            "mcp",
            "startServerSignIn" | "signOutServer" | "removeServer" | "serverSetup",
            [{"name": name, "folder": str() | None, **rest}],
        ) if not rest and _is_skill_name(name):
            return
        case (
            "mcp",
            "saveServer",
            [{"name": name, "folder": str() | None, "isNew": bool(), "setup": setup, **rest}],
        ) if (
            rest.keys() <= {"on"}
            and all(isinstance(on, bool) for on in rest.values())
            and _is_skill_name(name)
            and _is_server_setup(setup)
        ):
            return
        case (
            "mcp",
            "finishServerSignIn",
            [{"name": name, "folder": str() | None, "callbackUrl": str(url), **rest}],
        ) if not rest and _is_skill_name(name) and 0 < len(url) <= _LONGEST_CALLBACK:
            return
        case "editors", "list", []:
            return
        case "editors", "open", [{"folder": str(), "editor": str(), **rest}] if _is_place(rest):
            return
        case "editors", "link", [{"folder": str(), **rest}] if "line" not in rest and _is_place(rest):
            return
        case "triage", "prepare", [{"version": version, "os": system, **rest}] if not rest and _are_texts(version, system):
            return
        case "wrapped", "read", [time_zone] if _is_time_zone(time_zone):
            return
        case "handoff", "linked", []:
            return
        case "handoff", "start", [chat_id, computer, *project] if len(project) <= 1 and _are_ids(
            chat_id, computer, *project
        ):
            return
        case "handoff", "start", [chat_id, computer, project, request_id] if (
            _are_ids(chat_id, computer) and (project is None or _are_ids(project)) and _is_request_id(request_id)
        ):
            return
        case "requests", "read" | "declineSecret" | "declineLink" | "declineHandoff", [chat_id, request_id] if (
            _are_ids(chat_id) and _is_request_id(request_id)
        ):
            return
        case "requests", "saveSecret", [chat_id, request_id, values] if (
            _are_ids(chat_id) and _is_request_id(request_id) and _are_secrets(values)
        ):
            return
        case "requests", "closeReport", [chat_id, request_id, "send" | "decline"] if (
            _are_ids(chat_id) and _is_request_id(request_id)
        ):
            return
        case "requests", "sendToMaker", [chat_id] | [chat_id, None] if _are_ids(chat_id):
            return
        case "requests", "sendToMaker", [chat_id, str(reason)] if (
            _are_ids(chat_id) and len(reason) <= _LONGEST_REASON
        ):
            return
        case "providers", "setColor", [account, None] if _are_ids(account):
            return
        case "providers", "setColor", [account, str(color)] if _are_ids(account) and _COLOR.fullmatch(color):
            return
        case (
            "providers",
            "modelServers" | "canRemoveInstall" | "removeInstall" | "startInstall" | "unfinishedSignIns",
            [account],
        ) if _are_ids(account):
            return
        case (
            "providers",
            "disableModelServer" | "acceptSignInAddress" | "cancelInstall" | "removeSignIn",
            [account, target],
        ) if _are_ids(account, target):
            return
        case (
            "providers",
            "setModelServer",
            [{"account": account, "server": server, "protocol": protocol, "address": address, **rest}],
        ) if (
            _are_ids(account, server, protocol)
            and _is_address(address)
            and (not rest or (rest.keys() == {"headers"} and _are_secrets(rest["headers"])))
        ):
            return
        case "providers", "setApiKey", [account, key] if _are_ids(account) and _is_secret(key):
            return
        # The route checks the folder itself.
        case "providers", "modeLimits", [account, str()] if _are_ids(account):
            return
        case "requests", "storeSecret", [chat_id, value] if _are_ids(chat_id) and _is_secret(value):
            return
        case "requests", "saveReference", [chat_id, request_id, value] if (
            _are_ids(chat_id) and _is_request_id(request_id) and is_secret_reference(value)
        ):
            return
        case "requests", "storeReference", [chat_id, value] if _are_ids(chat_id) and is_secret_reference(value):
            return
        case "requests", "useLinked", [chat_id, request_id, computer] if (
            _are_ids(chat_id, computer) and _is_request_id(request_id)
        ):
            return
        case "handoff", "options" | "retry" | "cancel" | "limit" | "adopt", [chat_id] if _are_ids(chat_id):
            return
        case "browser", "stopServer", [int(pid), int(port)] if not isinstance(pid, bool) and not isinstance(port, bool):
            if 1 < pid <= _LARGEST_PID and 0 < port <= _LARGEST_PORT:
                return
        # The route checks the folder itself.
        case "browser" | "devices", "agentAccess", [] | [str()]:
            return
        case "browser" | "devices", "setAgentAccess", [{"on": bool(), **rest}] if not rest:
            return
        case "browser" | "devices", "setAgentAccess", [{"on": bool() | None, "folder": str(), **rest}] if not rest:
            return
        case "browser", "report", [report] if _is_browser_report(report):
            return
        case "browser", "clearProfile", [profile_id] if _is_profile_id(profile_id):
            return
        case "browser", "openPage", [page] if _is_new_page(page):
            return
        case "browser", "closePage", [chat_id, page_id] if _is_page(chat_id, page_id):
            return
        case "browser", "resizePage", [chat_id, page_id, size] if _is_page(chat_id, page_id) and _is_page_size(size):
            return
        case "browser", "adjustPage", [chat_id, page_id, change] if (
            _is_page(chat_id, page_id) and _is_page_change(change)
        ):
            return
        case "browser", "readDownload", [chat_id, page_id, download] if (
            _is_page(chat_id, page_id) and _are_ids(download)
        ):
            return
        # The engine checks the files themselves.
        case (
            "browser",
            "sendFiles",
            [{"chatId": chat_id, "pageId": page_id, "chooserId": chooser, "attachments": list(), **rest}],
        ) if not rest and _is_page(chat_id, page_id) and _are_ids(chooser):
            return
        case (
            "browser",
            "openView",
            [{"chatId": chat_id, "pageId": page_id, "width": int(width), "height": int(height), **rest}],
        ) if not rest and _is_page(chat_id, page_id) and 0 < width <= _LONGEST_SIDE and 0 < height <= _LONGEST_SIDE:
            return
        case "homeWidgets", "track", [request] if _is_widget_request(request):
            return
        case "homeWidgets", "refresh", [widget_id, chat_id, text] if _are_ids(widget_id, chat_id) and _is_request(text):
            return
        case "homeWidgets", "ask", [chat_id, text] if _are_ids(chat_id) and _is_request(text):
            return
        case "homeWidgets", "edit", [widget_id, edit] if _are_ids(widget_id) and _is_widget_edit(edit):
            return
        case "homeWidgets", "dismiss" | "remove", [one] if _are_ids(one):
            return
        case "mcp", "revokeApprovals", [[_, *_] as approvals] if len(approvals) <= _MOST_APPROVALS and all(
            _is_tool_approval(approval) for approval in approvals
        ):
            return
        case _ if group not in _CHECKED and (group, method) not in _CHECKED_METHODS:
            return
    raise T3EngineError("invalid", "The arguments do not fit this method.")
