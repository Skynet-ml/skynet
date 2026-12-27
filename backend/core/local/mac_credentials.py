"""Read the sign-in files and Keychain items that the user's own CLIs keep on this Mac.

Only a local run that the user started reads them. Nothing here logs a value, and no
error text holds one.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .cli_login_folders import LoginFolderError

_SECURITY = "/usr/bin/security"
# ``security`` exits with this code when the Keychain has no such item.
_NOT_FOUND = 44
# The user can need time to answer the Keychain prompt of macOS.
_KEYCHAIN_SECONDS = 120.0


def keychain(service: str, account: str, name: str) -> str | None:
    """Read one item that the CLI saved in the user's Keychain.

    Args:
        service: The item's service name.
        account: The item's account name.
        name: The CLI's name, for the error text.

    Returns:
        The item, or ``None`` when there is none.

    Raises:
        LoginFolderError: macOS or the user did not allow the read.
    """
    try:
        found = subprocess.run(
            [_SECURITY, "find-generic-password", "-a", account, "-w", "-s", service],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=_KEYCHAIN_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        # ``from None``: a timeout error holds the output that came in before it.
        raise _refused(name) from None
    if found.returncode == _NOT_FOUND:
        return None
    if found.returncode:
        raise _refused(name)
    return found.stdout.strip() or None


def _refused(name: str) -> LoginFolderError:
    """Build the error for a Keychain read that did not work.

    Args:
        name: The CLI's name.

    Returns:
        The error.
    """
    return LoginFolderError(
        f"macOS did not let Skynet read the {name} sign-in. Start the run again and allow the Keychain access."
    )


def json_object(text: str | None) -> dict[str, Any]:
    """Parse a JSON object.

    Args:
        text: The text, or ``None``.

    Returns:
        The object; empty for anything else.
    """
    try:
        data = json.loads(text or "")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def file_text(path: Path) -> str | None:
    """Read a file of the user's CLI.

    Args:
        path: The file.

    Returns:
        Its text, or ``None`` when it cannot be read.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
