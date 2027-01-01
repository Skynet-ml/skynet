"""Read Factory Droid's own sign-in, and share the user's Droid setup with an added account.

Droid keeps everything in ``<home>/.factory``, where the home is ``FACTORY_HOME_OVERRIDE`` or the user's
home folder. An added account has a home of its own, so it also has its own sign-in, chats and logs there.
:func:`link_setup` links the user's settings, skills, MCP servers and custom droids into it.

The sign-in is an encrypted file. Its key is in the user's Keychain, and one key serves every home. For a
sign-in without a Keychain, the key is in a file next to it. Nothing here writes a sign-in or uses the refresh
token, because a refresh would sign Droid out. No error text and no log line holds a value.
"""

from __future__ import annotations

import base64
import binascii
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core.local.cli_login_folders import LoginFolderError
from core.local.mac_credentials import file_text, json_object, keychain
from core.local.user_links import link

DATA_FOLDER = ".factory"

_KEYCHAIN_SERVICE = "Factory CLI"
# The sign-in files whose key is in the Keychain, with the key's account name there. Droid reads them in this order.
_SECURE_FILES = (
    ("auth.v2.loginkeychain", "auth-encryption-key-security-cli"),
    ("auth.v2.keyring", "auth-encryption-key"),
)
_PLAIN_FILE = "auth.v2.file"
_PLAIN_KEY = "auth.v2.key"
_SIGN_IN_FILES = (*(name for name, _ in _SECURE_FILES), _PLAIN_FILE)

# Droid's own chats, logs, caches, state and MCP sign-ins are not here, so they stay apart.
_SHARED_FOLDERS = ("skills", "droids", "commands", "plugins")
_SHARED_FILES = ("settings.json", "settings.local.json", "config.json", "mcp.json", "hooks.json", "AGENTS.md")


@dataclass(frozen=True)
class DroidSignIn:
    """The part of a Droid sign-in that Skynet reads.

    Attributes:
        access_token: The token for Factory's service.
        email: The account's email, or an empty string when the token does not name it.
        account_id: Factory's id of the user, or an empty string.
        expires_at: When the token ends, in epoch seconds, or ``None`` when it does not say.
    """

    access_token: str = field(repr=False)
    email: str
    account_id: str
    expires_at: float | None


def signed_in(home: Path) -> bool:
    """Tell whether a home has a Droid sign-in, without opening it.

    Args:
        home: The home folder.

    Returns:
        Whether one of the sign-in files is there and has content.
    """
    for name in _SIGN_IN_FILES:
        try:
            if (home / DATA_FOLDER / name).stat().st_size:
                return True
        except OSError:
            continue
    return False


def read_sign_in(home: Path) -> DroidSignIn | None:
    """Read the sign-in that Droid uses in a home, in Droid's own order.

    Args:
        home: The home folder.

    Returns:
        The sign-in, or ``None`` when there is none.

    Raises:
        LoginFolderError: There is a sign-in, but Skynet cannot read it.
    """
    if not signed_in(home):
        return None
    folder = home / DATA_FOLDER
    if sys.platform == "darwin":
        for name, account in _SECURE_FILES:
            try:
                text = file_text(folder / name)
                if not text:
                    continue
                found = _decrypt(text, keychain(_KEYCHAIN_SERVICE, account, "Droid"))
            except LoginFolderError:
                # As for Droid, a file or key that cannot be read leaves the next file.
                continue
            if found is not None:
                return found
    found = _decrypt(file_text(folder / _PLAIN_FILE), file_text(folder / _PLAIN_KEY))
    if found is None:
        raise LoginFolderError("Skynet could not read the Droid sign-in.")
    return found


def _decrypt(text: str | None, key: str | None) -> DroidSignIn | None:
    """Decrypt one sign-in file.

    Args:
        text: The file's ``iv:tag:ciphertext``, each part in base64.
        key: The key in base64.

    Returns:
        The sign-in, or ``None`` when the key does not fit or the text is not a sign-in.
    """
    if not text or not key:
        return None
    try:
        iv, tag, body = (base64.b64decode(part, validate=True) for part in text.strip().split(":"))
        plain = AESGCM(base64.b64decode(key.strip(), validate=True)).decrypt(iv, body + tag, None).decode()
    except (ValueError, InvalidTag):
        return None
    token = json_object(plain).get("access_token")
    if not isinstance(token, str) or not token:
        return None
    claims = _claims(token)
    expires_at = claims.get("exp")
    return DroidSignIn(
        access_token=token,
        email=_text(claims.get("email")),
        account_id=_text(claims.get("sub")) or _text(claims.get("id")),
        expires_at=expires_at if isinstance(expires_at, int | float) and not isinstance(expires_at, bool) else None,
    )


def _claims(token: str) -> dict[str, Any]:
    """Read what a token says about itself. Factory checks the signature, not Skynet.

    Args:
        token: The access token.

    Returns:
        The claims; empty for a token that is not a JWT.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, binascii.Error):
        return {}
    return claims if isinstance(claims, dict) else {}


def _text(value: Any) -> str:
    """Read a JSON string.

    Args:
        value: The JSON value.

    Returns:
        The string, or an empty string for another value.
    """
    return value if isinstance(value, str) else ""


def forget(home: Path) -> None:
    """Delete the sign-in in an added account's home.

    The key in the Keychain stays, because the other accounts use it too.

    Args:
        home: The added account's folder.
    """
    for name in (*_SIGN_IN_FILES, _PLAIN_KEY):
        (home / DATA_FOLDER / name).unlink(missing_ok=True)


def link_setup(home: Path) -> None:
    """Give an added account the user's Droid settings, skills, MCP servers and custom droids.

    Args:
        home: The added account's folder.
    """
    user, own = Path.home() / DATA_FOLDER, home / DATA_FOLDER
    own.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in _SHARED_FOLDERS:
        link(user / name, own / name, True)
    for name in _SHARED_FILES:
        link(user / name, own / name, False)
