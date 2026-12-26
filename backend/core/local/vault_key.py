"""The desktop app's BYOK vault key, kept in a file in the local state directory.

A hosted deployment gets ``BYOK_VAULT_KEY`` from its environment. The desktop app
has no operator to set it, so without this file the vault stays read-only and
the user cannot save a provider key. The file has the same protection as the
desktop shell's other local secrets: it is readable only by the user.

File modes do nothing on Windows. There, the Windows data protection API (DPAPI) encrypts the key for the Windows
user, and a failed call is an error: the key never goes to the disk as plain text. ``keychain`` also uses
:func:`protect`, :func:`unprotect` and :func:`wait_while_busy`. They are here because ``core.config`` cannot import
``keychain``.

Only standard-library, ``cryptography`` and ``core.platform_compat`` imports, because ``core.config``
loads this module while it builds the settings.
"""

from __future__ import annotations

import ctypes
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from cryptography.fernet import Fernet

from ..platform_compat import IS_WINDOWS, lock_file

VAULT_KEY_FILE = "byok_vault.key"
_LOCK_FILE = f"{VAULT_KEY_FILE}.lock"
# LOAD_LIBRARY_SEARCH_SYSTEM32, so that no DLL with this name in another folder gets the secrets.
_SYSTEM32_ONLY = 0x0800
# CRYPTPROTECT_UI_FORBIDDEN: the backend has no window, so a call that needs one must fail.
_NO_DIALOG = 0x1
# How long to wait on Windows for another program, such as a virus scanner, that has a file open.
_BUSY_SECONDS = 2.0
_BUSY_POLL_SECONDS = 0.05

_T = TypeVar("_T")


class _Blob(ctypes.Structure):
    """The ``DATA_BLOB`` of Windows: a size and a pointer to the bytes."""

    _fields_ = (("size", ctypes.c_uint32), ("data", ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    """Encrypt data on Windows, so that only this Windows user can read it.

    Args:
        data: The plain data.

    Returns:
        The encrypted data.

    Raises:
        OSError: When Windows does not encrypt it. The caller must not store the plain data.
    """
    return _dpapi("CryptProtectData", data)


def unprotect(data: bytes) -> bytes:
    """Decrypt data of :func:`protect`.

    Args:
        data: The encrypted data.

    Returns:
        The plain data.

    Raises:
        OSError: When the data is damaged, or another Windows user encrypted it.
    """
    return _dpapi("CryptUnprotectData", data)


def _dpapi(name: str, data: bytes) -> bytes:
    """Call one of the two DPAPI functions, which take the same arguments.

    Args:
        name: The function.
        data: Its input.

    Returns:
        Its output.

    Raises:
        OSError: When the call fails.
    """
    crypt32 = ctypes.WinDLL("crypt32.dll", use_last_error=True, winmode=_SYSTEM32_ONLY)  # ty: ignore[missing-attribute]
    local_free = ctypes.WinDLL("kernel32.dll", winmode=_SYSTEM32_ONLY).LocalFree  # ty: ignore[missing-attribute]
    local_free.argtypes, local_free.restype = [ctypes.c_void_p], ctypes.c_void_p
    call = getattr(crypt32, name)
    blob, pointer = ctypes.POINTER(_Blob), ctypes.c_void_p
    call.argtypes, call.restype = [blob, pointer, blob, pointer, pointer, ctypes.c_uint32, blob], ctypes.c_int
    buffer = ctypes.create_string_buffer(data, len(data))
    source, result = _Blob(len(data), ctypes.cast(buffer, pointer)), _Blob()
    ok = call(ctypes.byref(source), None, None, None, None, _NO_DIALOG, ctypes.byref(result))
    code = ctypes.get_last_error()  # ty: ignore[missing-attribute]
    # This copy of the input can hold the plain data too.
    ctypes.memset(buffer, 0, len(data))
    if not ok:
        raise OSError(f"{name} failed with Windows error {code}")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        # Windows does not clear the memory, and it can hold the plain data.
        ctypes.memset(result.data, 0, result.size)
        local_free(result.data)


def wait_while_busy(action: Callable[[], _T]) -> _T:
    """Do a file action, and on Windows try it again for a short time while another program has the file open.

    Args:
        action: The action.

    Returns:
        Its result.

    Raises:
        PermissionError: When the action still fails. On other systems, after the first try.
    """
    deadline = time.monotonic() + _BUSY_SECONDS
    while True:
        try:
            return action()
        except PermissionError:
            if not IS_WINDOWS or time.monotonic() >= deadline:
                raise
        time.sleep(_BUSY_POLL_SECONDS)


def load_or_create_vault_key(state_dir: str | os.PathLike[str]) -> str:
    """Read the vault key from the state directory, creating it on first use.

    The API and the worker start at the same time and must use one key, so
    creation runs under an exclusive file lock. The key is written to a
    private temp file first and then linked into place, so the key file is
    never seen half written. An empty key file, left by a crash of an older
    build between creating and writing it, protects no saved secret and is
    replaced.

    Args:
        state_dir: The local-mode state directory.

    Returns:
        The urlsafe-base64 Fernet key.

    Raises:
        ValueError: When the file holds data that is not a valid Fernet key.
            A new key would make every saved provider key unreadable, so the
            app must not replace it.
        OSError: When Windows cannot encrypt a new key or decrypt the saved
            one. The file then stays as it is.
    """
    directory = Path(state_dir)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / VAULT_KEY_FILE
    lock_fd = os.open(directory / _LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        lock_file(lock_fd)
        existing = _read_key(path)
        if existing is not None:
            return existing
        key = Fernet.generate_key()
        _install_key(path, key, replace_empty=path.exists())
        return key.decode("ascii")
    finally:
        os.close(lock_fd)


def _install_key(path: Path, key: bytes, *, replace_empty: bool) -> None:
    """Write a new key to a private temp file and move it into place.

    ``mkstemp`` creates the temp file readable only by the user, so the key
    file is private from the moment it appears. On Windows the file gets only
    the encrypted key.

    Args:
        path: The key file.
        key: The new Fernet key.
        replace_empty: Whether an empty key file is in the way. Only then is
            the file replaced; otherwise ``os.link`` refuses to overwrite.
    """
    if IS_WINDOWS:
        key = protect(key)
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{VAULT_KEY_FILE}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
            handle.flush()
            os.fsync(handle.fileno())
        if replace_empty:
            wait_while_busy(lambda: Path(temp_name).replace(path))
        else:
            os.link(temp_name, path)
    finally:
        try:
            wait_while_busy(lambda: Path(temp_name).unlink(missing_ok=True))
        except PermissionError:
            # The key can be in place already, and on Windows the file that stays holds only the encrypted key.
            if not IS_WINDOWS:
                raise


def _read_key(path: Path) -> str | None:
    """Read and check an existing vault key file.

    Args:
        path: The key file.

    Returns:
        The stored Fernet key, or ``None`` when the file is missing or empty.

    Raises:
        ValueError: When the file holds data that is not a valid Fernet key.
        OSError: When Windows cannot read or decrypt the file.
    """
    try:
        data = wait_while_busy(path.read_bytes)
    except FileNotFoundError:
        return None
    if IS_WINDOWS and data.strip():
        try:
            data = unprotect(data)
        except OSError as exc:
            raise OSError(f"Windows cannot decrypt the BYOK vault key in {path}: {exc}") from exc
    key = data.decode("ascii").strip()
    if not key:
        return None
    try:
        Fernet(key.encode("ascii"))
    except ValueError as exc:
        raise ValueError(f"{path} does not hold a valid BYOK vault key") from exc
    return key
