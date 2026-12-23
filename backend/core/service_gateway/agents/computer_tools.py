"""Build the chat agent's computer-use tools: native Mac apps, driven by the desktop app.

The desktop app drives apps through cua-driver and serves a control channel on
127.0.0.1, like the built-in browser. It writes the channel's address and a
random token to ``agent-computer.json`` in the local state folder. Each tool
posts one call there, with the chat's id, because the user allows apps for one
chat at a time.

The agent first asks for apps with ``request_access``. The desktop app shows a
card in the chat, and only the apps the user allows answer later calls.
Browsers are view only, and terminals, IDEs and script tools take only left
clicks and scrolls. A screenshot comes back as the image itself, a PNG file and a numbered
list of the window's elements. The image reaches the model when its route takes
images (``tool_images``); the other routes use the list and the file.

As in Claude, full-screen control and the clipboard each have their own card.
``request_full_control`` asks before the agent sees the whole screen or moves
the real pointer. Full-screen keys go only to an allowed app in front, and a
click, scroll or drag also needs an allowed app under each of its points. The
clipboard tools ask before the first read or write. Full-screen control and
clipboard access both end with the turn; the app grants stay while the chat is
open.
"""

from __future__ import annotations

import asyncio
from typing import Any

import dspy
import httpx

from ...local.chat_providers.base import ChatMode
from .browser_tools import BrowserTool, read_control, result_text

CONTROL_FILE = "agent-computer.json"
SHOTS_DIR = "agent-computer-shots"
# request_access waits for the user's answer, and the desktop app gives up after four minutes.
_CALL_TIMEOUT_SECONDS = 300.0

_APP = {"type": "string", "description": "The app: its bundle id (best) or its name, as request_access returned it."}
_WINDOW_ID = {
    "type": "integer",
    "description": "The window to act on, from app_list_windows. Leave it out to use the window of the last "
    "app_screenshot, or the app's front window.",
}
_POINT = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 2,
    "maxItems": 2,
    "description": "[x, y] in pixels of the app_screenshot image of the window.",
}
_ELEMENT = {"type": "integer", "description": "An element number [N] from the latest app_screenshot of the window."}
_COMBO = {"type": "string", "description": "A key or chord, such as return, escape, tab, cmd+s or cmd+shift+t."}
_REGION = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
    "description": "[x0, y0, x1, y1] in pixels of the window's screenshot.",
}
_PATH = {
    "type": "array",
    "items": {"type": "string"},
    "description": 'The menu labels from the menu bar down, such as ["File", "Export…"].',
}

_SCREEN_POINT = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 2,
    "maxItems": 2,
    "description": "[x, y] in pixels of the latest full-screen screenshot.",
}
_REASON = {"type": "string", "description": "One short sentence that tells the user why you need it."}
_FULL_SCREEN = "Needs full-screen control. The app in front must be allowed in this chat."
_FULL_SCREEN_POINT = _FULL_SCREEN + " The window under each point must also belong to an allowed app."

_SPECS: dict[str, tuple[str, dict[str, dict[str, Any]], list[str]]] = {
    "request_access": (
        "Ask the user to allow apps for this chat. Call it before any other app tool, and again when a task "
        "needs another app. The user sees a card with each app and its access level and answers Allow or "
        "Deny. Browsers are view only; terminals, IDEs and script tools allow only left clicks and scrolls; "
        "other apps allow full control. The result lists what the user allowed.",
        {
            "apps": {
                "type": "array",
                "items": {"type": "string"},
                "description": "App names or bundle ids, such as Notes or com.apple.Notes.",
            },
            "reason": {"type": "string", "description": "One short sentence that tells the user why you need them."},
        },
        ["apps", "reason"],
    ),
    "list_apps": (
        "List the apps on this Mac, running ones first, with bundle ids and access levels. Needs no grant.",
        {
            "query": {"type": "string", "description": "Only apps whose name or bundle id has this text."},
            "limit": {"type": "integer", "description": "At most this many apps (default 50)."},
        },
        [],
    ),
    "list_granted_applications": ("List the apps the user allowed in this chat and their access levels.", {}, []),
    "open_application": (
        "Open an allowed app, or bring it up if it runs. It opens in the background; take an app_screenshot next.",
        {"app": _APP},
        ["app"],
    ),
    "app_screenshot": (
        "See one window of an allowed app: its screenshot and a numbered list of its elements, each line "
        '`[N] role "label" (x,y)`. Act on an element with its number, which is the most exact way. A new '
        "screenshot makes the old numbers stale.",
        {
            "app": _APP,
            "window_id": _WINDOW_ID,
            "scale": {"type": "number", "description": "Below 1 makes a smaller image."},
        },
        ["app"],
    ),
    "app_click": (
        "Click in an allowed app: at an element number, or at a point of the window's screenshot.",
        {
            "app": _APP,
            "element_index": _ELEMENT,
            "coordinate": _POINT,
            "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Default left."},
            "count": {"type": "integer", "description": "2 for a double click, 3 for a triple click."},
            "modifiers": {
                "type": "array",
                "items": {"type": "string", "enum": ["cmd", "shift", "option", "ctrl"]},
                "description": "Keys to hold during the click.",
            },
            "window_id": _WINDOW_ID,
        },
        ["app"],
    ),
    "app_type": (
        "Type text in an allowed app: into an element, at a point, or into the focused field.",
        {
            "app": _APP,
            "text": {"type": "string", "description": "The text to type."},
            "element_index": _ELEMENT,
            "coordinate": _POINT,
            "mode": {"type": "string", "enum": ["append", "replace"], "description": "replace selects all first."},
            "window_id": _WINDOW_ID,
        },
        ["app", "text"],
    ),
    "app_key": (
        "Press a key or a key chord in an allowed app.",
        {
            "app": _APP,
            "combo": _COMBO,
            "repeat": {"type": "integer", "description": "Press it this many times (default 1)."},
            "element_index": _ELEMENT,
            "window_id": _WINDOW_ID,
        },
        ["app", "combo"],
    ),
    "app_scroll": (
        "Scroll in an allowed app, at an element, at a point, or in the window.",
        {
            "app": _APP,
            "dy": {"type": "number", "description": "Lines to scroll; positive scrolls down."},
            "dx": {"type": "number", "description": "Columns to scroll; positive scrolls right."},
            "element_index": _ELEMENT,
            "coordinate": _POINT,
            "window_id": _WINDOW_ID,
        },
        ["app"],
    ),
    "app_drag": (
        "Drag from one point to another in an allowed app's window.",
        {"app": _APP, "coordinate": _POINT, "to_coordinate": _POINT, "window_id": _WINDOW_ID},
        ["app", "coordinate", "to_coordinate"],
    ),
    "app_zoom": (
        "See one region of an allowed app's window in more detail.",
        {"app": _APP, "region": _REGION, "window_id": _WINDOW_ID},
        ["app", "region"],
    ),
    "app_menu": (
        "Choose an item in an allowed app's menu bar.",
        {"app": _APP, "path": _PATH, "window_id": _WINDOW_ID},
        ["app", "path"],
    ),
    "app_ax_find": (
        "Find elements in an allowed app's window by role or text, with their numbers.",
        {
            "app": _APP,
            "role": {"type": "string", "description": "A role such as button, textfield or menuitem."},
            "title_contains": {"type": "string", "description": "Text in the element's label or value."},
            "window_id": _WINDOW_ID,
        },
        ["app"],
    ),
    "app_list_windows": ("List an allowed app's windows and their ids.", {"app": _APP}, ["app"]),
    "app_batch": (
        "Run several steps in one allowed app, in order. It stops at the first step that fails. Each step is "
        "an object with action (click, type, key, scroll, drag, zoom, menu or screenshot) and that tool's "
        "other fields. End with a screenshot step to see the result.",
        {
            "app": _APP,
            "actions": {"type": "array", "items": {"type": "object"}, "description": "The steps."},
            "window_id": _WINDOW_ID,
        },
        ["app", "actions"],
    ),
    "app_release": (
        "Say you are done with an app, or with all apps when app is left out. The user's screen stops "
        "showing that you use it. The grants stay for this chat.",
        {"app": _APP},
        [],
    ),
    "request_full_control": (
        "Ask the user for full-screen control: to see the whole screen and use the real pointer and keyboard "
        "across apps. Use the app_* tools when they can do the task; ask for this only for a step they cannot "
        "do, such as a drag between two apps. The user answers a card in the chat. The control ends when your "
        "turn ends.",
        {"reason": _REASON},
        ["reason"],
    ),
    "release_full_control": ("Give full-screen control back to the user when you finish with it.", {}, []),
    "screenshot": ("See the whole screen. Needs full-screen control.", {}, []),
    "left_click": (
        "Click at a point of the screen. " + _FULL_SCREEN_POINT,
        {
            "coordinate": _SCREEN_POINT,
            "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Default left."},
            "count": {"type": "integer", "description": "2 for a double click, 3 for a triple click."},
            "modifiers": {
                "type": "array",
                "items": {"type": "string", "enum": ["cmd", "shift", "option", "ctrl"]},
                "description": "Keys to hold during the click.",
            },
        },
        ["coordinate"],
    ),
    "type": (
        "Type text into the focused field of the app in front. " + _FULL_SCREEN,
        {"text": {"type": "string", "description": "The text to type."}},
        ["text"],
    ),
    "key": (
        "Press a key or a key chord in the app in front. System shortcuts such as cmd+space and cmd+tab, and F-keys, "
        "are refused: use open_application and the app_* tools for another app, or app_key for one app. "
        + _FULL_SCREEN,
        {"combo": _COMBO},
        ["combo"],
    ),
    "scroll": (
        "Scroll at a point of the screen. " + _FULL_SCREEN_POINT,
        {
            "coordinate": _SCREEN_POINT,
            "dy": {"type": "number", "description": "Lines to scroll; positive scrolls down."},
            "dx": {"type": "number", "description": "Columns to scroll; positive scrolls right."},
        },
        ["coordinate"],
    ),
    "left_click_drag": (
        "Drag from one point of the screen to another. " + _FULL_SCREEN_POINT,
        {"coordinate": _SCREEN_POINT, "to_coordinate": _SCREEN_POINT},
        ["coordinate", "to_coordinate"],
    ),
    "read_clipboard": (
        "Read the text on the clipboard. The first clipboard call in a turn shows the user a card; a deny "
        "ends clipboard use until the user asks again.",
        {"reason": _REASON},
        [],
    ),
    "write_clipboard": (
        "Put text on the clipboard, in place of what is there. The first clipboard call in a turn shows the "
        "user a card.",
        {"text": {"type": "string", "description": "The text."}, "reason": _REASON},
        ["text"],
    ),
}

COMPUTER_TOOLS = frozenset(_SPECS)

# Looking never asks; every action in an app asks in the modes that review actions. The desktop
# app's own cards stay the approval for full-screen control and the clipboard in every mode.
_LOOK_TOOLS = frozenset(
    {
        "request_access",
        "request_full_control",
        "release_full_control",
        "screenshot",
        "read_clipboard",
        "list_apps",
        "list_granted_applications",
        "app_screenshot",
        "app_zoom",
        "app_ax_find",
        "app_list_windows",
        "app_release",
    }
)


def computer_needs_approval(tool_name: str, trust_mode: str) -> bool:
    """Say whether one computer-use call waits for the user's approval.

    The access card is the user's approval to look. Supervised and auto-accept
    edits also ask before each action in an app; auto and full access do not.

    Args:
        tool_name: The tool's name.
        trust_mode: The chat mode.

    Returns:
        True when the call waits for the user's approval.
    """
    if tool_name in _LOOK_TOOLS:
        return False
    return ChatMode(trust_mode) in (ChatMode.SUPERVISED, ChatMode.AUTO_ACCEPT_EDITS)


def computer_available(state_dir: str) -> bool:
    """Say whether the desktop app serves computer use now.

    Args:
        state_dir: The local state folder.

    Returns:
        True when a live desktop app wrote the control file.
    """
    return read_control(state_dir, CONTROL_FILE) is not None


async def call_computer(state_dir: str, chat: str, name: str, payload: dict[str, Any]) -> str:
    """Send one tool call to the desktop app's computer use.

    Args:
        state_dir: The local state folder.
        chat: The chat's id; the user's grants belong to it.
        name: The tool's name.
        payload: The tool's input.

    Returns:
        The result text; a ``ToolImageResult`` that also carries any screenshot.

    Raises:
        ValueError: When computer use is not running or the call fails.
    """
    control = read_control(state_dir, CONTROL_FILE)
    if control is None:
        raise ValueError("Computer use is not running. Ask the user to open the Skynet desktop app.")
    url, token = control
    async with httpx.AsyncClient(timeout=_CALL_TIMEOUT_SECONDS, trust_env=False) as client:
        try:
            response = await client.post(
                f"{url}/tool",
                json={"name": name, "input": payload, "chat": chat},
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError as err:
            raise ValueError(f"The desktop app did not answer: {err}") from err
    if response.status_code != 200:
        raise ValueError(f"The desktop app refused the call (HTTP {response.status_code}).")
    return await asyncio.to_thread(result_text, state_dir, response.json(), SHOTS_DIR)


def computer_tools(state_dir: str, chat: str) -> list[dspy.Tool]:
    """Build the computer-use tools for one turn of one chat.

    Args:
        state_dir: The local state folder, where the desktop app writes its control file.
        chat: The chat's id.

    Returns:
        One tool for each computer-use tool name, unwrapped.
    """

    def make(name: str) -> BrowserTool:
        """Build one tool.

        Args:
            name: The tool's name.

        Returns:
            The tool.
        """
        desc, props, required = _SPECS[name]

        async def run(**kwargs: Any) -> str:
            """Run one call of this tool.

            Args:
                **kwargs: The tool's input.

            Returns:
                The result text.
            """
            return await call_computer(
                state_dir, chat, name, {key: value for key, value in kwargs.items() if value is not None}
            )

        return BrowserTool(name, desc, props, required, run)

    return [make(name) for name in _SPECS]
