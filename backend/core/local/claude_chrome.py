"""Find the Claude in Chrome extension on this Mac, and decide whether a chat connects to it.

Ported from T3 Code ``apps/server/src/provider/Drivers/ClaudeChrome.ts``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path

from core.local import cli_settings
from core.local.claude_code import claude_env, cli_argv, find_claude
from core.platform_compat import IS_WINDOWS

# The Chrome Web Store id of Claude in Chrome, the extension that Claude Code connects to.
_EXTENSION_ID = "fcoeoabgfenejglbffodgkkbkcdhcgfn"
# The Chromium browsers that Claude Code connects to, as folders of Application Support.
_BROWSER_FOLDERS = (
    "Google/Chrome",
    "Google/Chrome Beta",
    "Google/Chrome Canary",
    "Chromium",
    "Microsoft Edge",
    "BraveSoftware/Brave-Browser",
    "Arc/User Data",
    "Vivaldi",
    "com.operasoftware.Opera",
)
# The same browsers on Windows: the variable of the parent folder, and the folder. Arc has no fixed folder there.
_WINDOWS_BROWSER_FOLDERS = (
    ("LOCALAPPDATA", "Google/Chrome/User Data"),
    ("LOCALAPPDATA", "Google/Chrome Beta/User Data"),
    ("LOCALAPPDATA", "Google/Chrome SxS/User Data"),
    ("LOCALAPPDATA", "Chromium/User Data"),
    ("LOCALAPPDATA", "Microsoft/Edge/User Data"),
    ("LOCALAPPDATA", "BraveSoftware/Brave-Browser/User Data"),
    ("LOCALAPPDATA", "Vivaldi/User Data"),
    ("APPDATA", "Opera Software/Opera Stable"),
)
# Opera keeps its one profile in the data folder itself, so the empty name is a profile too.
_PROFILES = ("", "Default", *(f"Profile {number}" for number in range(1, 100)))
_CLOUD_VARIABLES = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
_STATUS_SECONDS = 10.0
_STATUS_KEEP_SECONDS = 60.0
# Each turn asks, and a status check starts a process, so an answer stays for a minute.
_sign_ins: dict[str | None, tuple[float, bool]] = {}


def extension_installed() -> bool:
    """Tell whether a browser profile on this computer has the Claude in Chrome extension.

    Returns:
        Whether one has it; a folder that cannot be checked counts as one without it.
    """
    support = Path.home() / "Library" / "Application Support"
    roots = [support / folder for folder in _BROWSER_FOLDERS]
    if IS_WINDOWS:
        roots = [Path(os.environ[name]) / folder for name, folder in _WINDOWS_BROWSER_FOLDERS if os.environ.get(name)]
    # macOS can refuse to list a browser's folder to another app, but not a check for one path in it. So
    # each profile is tried by its name.
    for root in roots:
        for profile in _PROFILES:
            with contextlib.suppress(OSError):
                if (root / profile / "Extensions" / _EXTENSION_ID).is_dir():
                    return True
    return False


def chrome_on() -> bool:
    """Tell whether Claude Code chats on this Mac connect to Claude in Chrome.

    Returns:
        Whether the user left the setting on, the extension is there and no cloud provider answers the chat.
    """
    if cli_settings.value_for("claude-code", "chrome") is False:
        return False
    own = cli_settings.user_env("claude-code")
    return not any(own.get(name) for name in _CLOUD_VARIABLES) and extension_installed()


def _read_sign_in(env: Mapping[str, str]) -> bool | None:
    """Ask ``claude auth status`` whether Claude Code has its own Anthropic sign-in: a plan or the Console.

    Args:
        env: The environment of a chat, with no token.

    Returns:
        Whether it has one, or ``None`` when the CLI gave no answer.
    """
    binary = find_claude()
    if binary is None:
        return None
    try:
        answer = subprocess.run(
            [*cli_argv(binary), "auth", "status", "--json"],
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_STATUS_SECONDS,
            check=False,
        )
        status = json.loads(answer.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(status, dict):
        return None
    method = re.sub(r"[\s_-]", "", str(status.get("authMethod") or "")).lower()
    key_source = str(status.get("apiKeySource") or "").lower()
    # A token or key from a variable or a helper command is not a sign-in. The key of a Console sign-in is.
    return (
        status.get("loggedIn") is True
        and status.get("apiProvider") in (None, "firstParty")
        and not any(word in method for word in ("token", "helper"))
        and not any(word in key_source for word in ("anthropic_api_key", "helper"))
    )


def mac_signed_in(folder: Mapping[str, str] | None = None) -> bool:
    """Tell whether Claude Code on this Mac has its own sign-in, which its chats and local runs then use.

    Args:
        folder: The folder variable of an added account; nothing for the first account.

    Returns:
        Whether it is; the last answer counts when the CLI gives none.
    """
    env = {**claude_env(), **(folder or {})}
    key = env.get("CLAUDE_CONFIG_DIR")
    now = time.monotonic()
    asked, last = _sign_ins.get(key, (None, False))
    if asked is not None and now - asked < _STATUS_KEEP_SECONDS:
        return last
    answer = _read_sign_in(env)
    signed_in = last if answer is None else answer
    _sign_ins[key] = (now, signed_in)
    return signed_in


def forget_sign_ins() -> None:
    """Forget the answers, so the next question asks the CLI again after a sign-in or a sign-out."""
    _sign_ins.clear()
