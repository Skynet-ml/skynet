"""Start a vendor CLI's sign-in or sign-out from the Skynet app.

This sign-in runs the CLI in a VM, not on the host (SKY-1219). Chats and local
optimization runs use the user's own CLI on the Mac instead. When the Mac app
runs its boxes as Apple container VMs and the CLI is installed in its own
login folder, ``cli_login_folders`` does the work (SKY-1215). Sign-in runs
``claude setup-token``, ``codex login --device-auth`` or ``agy login
--no-browser`` in a helper VM on that folder. Nothing opens a browser on the
host: the app opens the returned URL. Sign-out runs no command for Claude
Code: the host deletes its token files, and the token stays valid at Anthropic
until the user revokes it there. Codex and Antigravity sign out in a helper VM.
In each case a check after the sign-out decides the result.

On another provider, or before the CLI is in its login folder, sign-in and
sign-out answer ``error``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..config import Settings
from . import cli_login_folders
from .cli_catalog import CliProvider


def start_cli_login(
    cli: CliProvider,
    settings: Settings,
    *,
    url_wait: float = cli_login_folders.URL_WAIT_SECONDS,
    on_signed_in: Callable[[], object] | None = None,
) -> dict[str, Any]:
    """Start the CLI's sign-in in a helper VM, or return the one that already runs.

    Args:
        cli: The CLI to sign in.
        settings: Settings with the sandbox provider and the state folder.
        url_wait: How long to wait for the CLI to print its URL.
        on_signed_in: Called when the sign-in worked; see ``cli_login_folders.start_login``.

    Returns:
        The answer of ``cli_login_folders.start_login``: ``{status, url,
        user_code, seconds_left}``. With no login folder,
        ``{status: "error", url: None, seconds_left: None}``.
    """
    if not cli_login_folders.uses_login_folder(cli, settings):
        return {"status": "error", "url": None, "seconds_left": None}
    return cli_login_folders.start_login(cli, settings, url_wait=url_wait, on_signed_in=on_signed_in)


def sign_out_cli(cli: CliProvider, settings: Settings) -> dict[str, str]:
    """Sign the CLI out of its login folder.

    Args:
        cli: The CLI to sign out.
        settings: Settings with the sandbox provider and the state folder.

    Returns:
        ``{status}``: the answer of ``cli_login_folders.sign_out``. For Claude
        Code, ``signed_out`` when the token file is gone; for Codex and
        Antigravity, when a status check in a separate helper VM finds no
        login. With no login folder, ``error``.
    """
    if not cli_login_folders.uses_login_folder(cli, settings):
        return {"status": "error"}
    return cli_login_folders.sign_out(cli, settings)
