"""Keep the desktop app's local MCP secrets in the macOS Keychain (SKY-1237), or encrypted on Windows (SKY-1468).

Each secret is a generic password of the service ``Skynet MCP`` (``Skynet
Staging MCP`` in the staging build, which runs beside the release app). The account
name is a hash of the store key, as Codex names its MCP OAuth secrets. When the
Keychain is missing, locked or refuses a call, the secret goes to a file in the
local state folder that only the user can read, as the desktop shell keeps its
own local secrets.

The secret never goes on a command line, where other processes could read it:
``security -i`` reads the add command from stdin, with the value in hex.
That command reads each line into a buffer of about 4 KB, so a longer secret
goes into several Keychain items: the account item names the part count, and
the parts are ``<account>.<index>``.

Windows has no such tool, and its Credential Manager takes only 2,560 bytes for one entry. So the same file is the
only store there, and the Windows data protection API (DPAPI) encrypts each secret in it for the Windows user. When
Windows does not encrypt a secret, the save fails: no plain text goes to the disk.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from ..config import HOSTED_TARGET_STAMP
from ..platform_compat import IS_WINDOWS, lock_file
from .vault_key import protect, unprotect, wait_while_busy


def service_name(stamp_file: Path = HOSTED_TARGET_STAMP) -> str:
    """Return the Keychain service of this build.

    The staging build (Skynet Staging) runs beside the release app, so it keeps
    its own items and never reads or deletes the release app's (SKY-1303).

    Args:
        stamp_file: The build-target stamp; no stamp means a release build.

    Returns:
        ``Skynet Staging MCP`` for a staging stamp, otherwise ``Skynet MCP``.
    """
    stamp = stamp_file.read_text(encoding="utf-8").strip().lower() if stamp_file.is_file() else ""
    return "Skynet Staging MCP" if stamp == "staging" else "Skynet MCP"


SERVICE = service_name()
SECURITY = "/usr/bin/security"
FALLBACK_FILE = "mcp_credentials.json"
_NOT_FOUND = 44
_TIMEOUT_SECONDS = 10
# 1,500 characters become 3,000 hex digits, well under the 4 KB line buffer of ``security -i``.
_PART_SIZE = 1500
_PARTS_PREFIX = "skynet-keychain-parts:"
# On Windows, a damaged store file gets this ending and a unique id, so that no save removes the values in it.
_DAMAGED_SUFFIX = ".damaged-"

Runner = Callable[..., subprocess.CompletedProcess[str]]


def store_key(server_name: str, url: str) -> str:
    """Return the store key of one server's OAuth sign-in, as Codex builds it.

    Args:
        server_name: The local MCP server name.
        url: The MCP server URL.

    Returns:
        The server name and the first 16 hex digits of a hash of the URL.
    """
    payload = json.dumps({"type": "http", "url": url, "headers": {}}, separators=(",", ":"))
    return f"{server_name}|{hashlib.sha256(payload.encode()).hexdigest()[:16]}"


def secret_name(key: str, prefix: str = "MCP_OAUTH") -> str:
    """Return the Keychain account name for a store key.

    Args:
        key: The store key.
        prefix: The kind of secret.

    Returns:
        The prefix and the first 32 upper-case hex digits of a hash of the key.
    """
    return f"{prefix}_{hashlib.sha256(key.encode()).hexdigest().upper()[:32]}"


class SecretStore:
    """Read and write secrets in the Keychain, with a private file as the fallback; on Windows, in an encrypted file."""

    def __init__(self, state_dir: str | os.PathLike[str], *, runner: Runner = subprocess.run) -> None:
        """Bind the store to the local state folder.

        Args:
            state_dir: The local-mode state folder that holds the fallback file.
            runner: Runs ``security``; tests give a fake.
        """
        self.directory = Path(state_dir)
        self.path = self.directory / FALLBACK_FILE
        self.runner = runner

    def _security(self, argv: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str] | None:
        """Run one ``security`` command.

        Args:
            argv: The arguments after the tool path.
            stdin: Interactive commands, or ``None``.

        Returns:
            The finished process, or ``None`` when the tool cannot run.
        """
        try:
            return self.runner(
                [SECURITY, *argv], input=stdin, capture_output=True, text=True, timeout=_TIMEOUT_SECONDS, check=False
            )
        except (OSError, subprocess.SubprocessError):
            return None

    def _find(self, account: str) -> str | None:
        """Read one Keychain item.

        Args:
            account: The Keychain account name.

        Returns:
            The item's value, or ``None`` when the Keychain does not have it.
        """
        result = self._security(["find-generic-password", "-s", SERVICE, "-a", account, "-w"])
        if result is not None and result.returncode == 0:
            return result.stdout.removesuffix("\n")
        return None

    def _add(self, account: str, value: str) -> bool:
        """Write one Keychain item, short enough for one ``security -i`` line.

        Args:
            account: The Keychain account name.
            value: The value; ASCII, so ``security -w`` reads it back as text.

        Returns:
            Whether the Keychain took it.
        """
        command = f'add-generic-password -U -s "{SERVICE}" -a {account} -X {value.encode().hex()}\n'
        result = self._security(["-i"], stdin=command)
        return result is not None and result.returncode == 0

    @staticmethod
    def _part_count(head: str | None) -> int:
        """Return how many parts an account item names.

        Args:
            head: The account item's value.

        Returns:
            The part count, or 0 for a value stored in one item.
        """
        if head is None or not head.startswith(_PARTS_PREFIX):
            return 0
        try:
            return int(head.removeprefix(_PARTS_PREFIX))
        except ValueError:
            return 0

    def _remove_keychain(self, account: str) -> None:
        """Delete an account's Keychain item and its parts.

        Args:
            account: The Keychain account name.
        """
        for index in range(self._part_count(self._find(account))):
            self._security(["delete-generic-password", "-s", SERVICE, "-a", f"{account}.{index}"])
        self._security(["delete-generic-password", "-s", SERVICE, "-a", account])

    def load(self, account: str) -> str | None:
        """Read one secret.

        Args:
            account: The Keychain account name.

        Returns:
            The secret, or ``None`` when neither the Keychain nor the file has it, or when Windows cannot decrypt it.

        Raises:
            OSError: On Windows, when the file is there but cannot be read. "No secret" would be wrong then: a token
                refresh without its client secret ends the sign-in.
        """
        if IS_WINDOWS:
            return self._load_encrypted(account)
        head = self._find(account)
        count = self._part_count(head)
        if count:
            parts = [self._find(f"{account}.{index}") for index in range(count)]
            if all(part is not None for part in parts):
                return "".join(part for part in parts if part is not None)
        elif head is not None:
            return head
        return self._read_file().get(account)

    def save(self, account: str, value: str, *, fallback: bool = True) -> bool:
        """Write one secret, to the Keychain when it works and to the file when not.

        Args:
            account: The Keychain account name.
            value: The secret; ASCII, so ``security -w`` reads it back as text.
            fallback: Whether the file may hold the secret.

        Returns:
            Whether the secret is stored.

        Raises:
            OSError: When the file cannot take the secret. On Windows, only with ``fallback``: that is how a caller
                that does not look at the answer learns of the failure.
        """
        if IS_WINDOWS:
            try:
                encrypted = base64.b64encode(protect(value.encode())).decode("ascii")
                self._update_file(lambda data: data.__setitem__(account, encrypted))
            except OSError:
                if fallback:
                    raise
                return False
            return True
        old_count = self._part_count(self._find(account))
        parts = [value[start : start + _PART_SIZE] for start in range(0, len(value), _PART_SIZE)]
        if len(parts) <= 1:
            stored = self._add(account, value)
        else:
            # The parts go first, so a reader never finds a count with missing parts.
            stored = all(self._add(f"{account}.{index}", part) for index, part in enumerate(parts)) and self._add(
                account, f"{_PARTS_PREFIX}{len(parts)}"
            )
        if stored:
            for index in range(len(parts) if len(parts) > 1 else 0, old_count):
                self._security(["delete-generic-password", "-s", SERVICE, "-a", f"{account}.{index}"])
            self._update_file(lambda data: data.pop(account, None))
            return True
        # An older Keychain copy would win over the file on the next load.
        for index in range(max(len(parts), old_count)):
            self._security(["delete-generic-password", "-s", SERVICE, "-a", f"{account}.{index}"])
        self._security(["delete-generic-password", "-s", SERVICE, "-a", account])
        if fallback:
            self._update_file(lambda data: data.__setitem__(account, value))
        return fallback

    def delete(self, account: str) -> None:
        """Remove one secret from the Keychain and the file.

        Args:
            account: The Keychain account name.
        """
        if not IS_WINDOWS:
            self._remove_keychain(account)
        self._update_file(lambda data: data.pop(account, None))

    def _load_encrypted(self, account: str) -> str | None:
        """Read one secret from the encrypted file on Windows.

        Args:
            account: The account name.

        Returns:
            The secret, or ``None`` when the file does not have it or Windows cannot decrypt it.

        Raises:
            OSError: When the file is there but cannot be read.
        """
        if not self.path.exists():
            return None
        # Windows does not replace a file that a reader has open, so a reader takes the lock too.
        with self._locked():
            encrypted = self._read_file().get(account)
        if encrypted is None:
            return None
        try:
            return unprotect(base64.b64decode(encrypted, validate=True)).decode()
        except (OSError, ValueError):
            return None

    def _read_file(self) -> dict[str, str]:
        """Read the fallback file.

        Returns:
            The secrets by account, or an empty map when the file is missing or broken.

        Raises:
            OSError: On Windows, when the file is there but cannot be read. It is the only store there, so a save
                after an empty map would remove every other secret.
        """
        try:
            data = json.loads(wait_while_busy(lambda: self.path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            if IS_WINDOWS and isinstance(error, OSError) and not isinstance(error, FileNotFoundError):
                raise
            return {}
        return {str(key): str(value) for key, value in data.items()} if isinstance(data, dict) else {}

    @contextlib.contextmanager
    def _locked(self) -> Generator[None]:
        """Hold the fallback file's lock, so the API and the worker do not lose a write.

        Yields:
            Nothing; the lock is held while the block runs.
        """
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.directory / f"{FALLBACK_FILE}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            lock_file(fd)
            yield
        finally:
            os.close(fd)

    def _update_file(self, change: Callable[[dict[str, str]], Any]) -> None:
        """Change the fallback file under its lock, and replace it in one step.

        A missing file that the change leaves empty is not created.

        Args:
            change: Changes the secrets map in place.
        """
        with self._locked():
            exists = self.path.exists()
            data = self._read_file()
            if IS_WINDOWS and exists and not data and self.path.stat().st_size > len("{}"):
                damaged = self.path.with_name(f"{FALLBACK_FILE}{_DAMAGED_SUFFIX}{uuid.uuid4().hex}")
                wait_while_busy(lambda: self.path.replace(damaged))
            change(data)
            if not exists and not data:
                return
            # mkstemp makes the file readable only by the user from the start.
            fd, temp_name = tempfile.mkstemp(dir=self.directory, prefix=f".{FALLBACK_FILE}.")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle)
                    handle.flush()
                    os.fsync(handle.fileno())
                wait_while_busy(lambda: Path(temp_name).replace(self.path))
            finally:
                wait_while_busy(lambda: Path(temp_name).unlink(missing_ok=True))
