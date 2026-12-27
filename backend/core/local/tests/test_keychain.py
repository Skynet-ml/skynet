"""Tests for the desktop app's local secret store: the Keychain first, a private file second, an encrypted file on Windows.

The ``windows`` cases use the real encryption of Windows. The other Windows cases use a fake.
"""

from __future__ import annotations

import ctypes
import json
import stat
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from .. import keychain, vault_key
from .test_vault_key import FakeDpapi, break_real_encryption, use_fake_dpapi

LINE_LIMIT = 4096


class FakeSecurity:
    """Stand in for ``/usr/bin/security`` with an in-memory Keychain."""

    def __init__(self, *, broken: bool = False) -> None:
        """Start with an empty Keychain.

        Args:
            broken: Make every call fail, as a locked or missing Keychain does.
        """
        self.items: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[list[str], str | None]] = []
        self.broken = broken

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Run one ``security`` command.

        Args:
            argv: The command line.
            **kwargs: ``subprocess.run`` options; ``input`` holds interactive commands.

        Returns:
            The finished process.
        """
        stdin = str(kwargs.get("input") or "")
        self.calls.append((list(argv), stdin))
        if self.broken:
            return subprocess.CompletedProcess(argv, 51, "", "security: SecKeychain error")
        if argv[1] == "-i":
            # ``security -i`` reads each command into a fixed buffer of about 4 KB.
            if any(len(line) >= LINE_LIMIT for line in stdin.splitlines()):
                return subprocess.CompletedProcess(argv, 1, "", "security: command line too long")
            words = stdin.split()
            service = stdin.split('"')[1]
            account = words[words.index("-a") + 1]
            self.items[(service, account)] = bytes.fromhex(words[words.index("-X") + 1]).decode()
            return subprocess.CompletedProcess(argv, 0, "", "")
        service = argv[argv.index("-s") + 1]
        account = argv[argv.index("-a") + 1]
        if argv[1] == "find-generic-password":
            if (service, account) not in self.items:
                return subprocess.CompletedProcess(argv, 44, "", "not found")
            return subprocess.CompletedProcess(argv, 0, self.items[(service, account)] + "\n", "")
        if argv[1] == "delete-generic-password":
            found = self.items.pop((service, account), None)
            return subprocess.CompletedProcess(argv, 0 if found is not None else 44, "", "")
        raise AssertionError(argv)


def test_names_follow_codex_server_name_and_url_hash() -> None:
    """The store key is the server name and a URL hash; the Keychain account hashes that key."""
    key = keychain.store_key("linear", "https://mcp.linear.app/mcp")

    assert key.startswith("linear|")
    assert len(key.split("|")[1]) == 16
    assert keychain.store_key("linear", "https://other.example/mcp") != key
    account = keychain.secret_name(key)
    assert account.startswith("MCP_OAUTH_")
    assert len(account) == len("MCP_OAUTH_") + 32
    assert account == account.upper()


def test_staging_build_uses_its_own_keychain_service(tmp_path: Path) -> None:
    """The staging stamp gives the staging app its own items; no stamp means the release service."""
    stamp = tmp_path / "hosted_target.txt"
    assert keychain.service_name(stamp) == "Skynet MCP"
    stamp.write_text("staging\n", encoding="utf-8")
    assert keychain.service_name(stamp) == "Skynet Staging MCP"
    stamp.write_text("production\n", encoding="utf-8")
    assert keychain.service_name(stamp) == "Skynet MCP"


def test_keychain_round_trip_never_puts_the_secret_on_the_command_line(tmp_path: Path) -> None:
    """Save, load and delete go to the Keychain; the secret goes only through stdin."""
    security = FakeSecurity()
    store = keychain.SecretStore(tmp_path, runner=security)

    store.save("MCP_OAUTH_A", '{"access_token": "tok-123"}')

    assert store.load("MCP_OAUTH_A") == '{"access_token": "tok-123"}'
    assert ("Skynet MCP", "MCP_OAUTH_A") in security.items
    assert all("tok-123" not in " ".join(argv) for argv, _ in security.calls)
    assert not (tmp_path / keychain.FALLBACK_FILE).exists()
    store.delete("MCP_OAUTH_A")
    assert store.load("MCP_OAUTH_A") is None


def test_a_failing_keychain_falls_back_to_a_private_file(tmp_path: Path) -> None:
    """When ``security`` fails, the secret goes to a 0600 file in the state folder."""
    store = keychain.SecretStore(tmp_path, runner=FakeSecurity(broken=True))

    store.save("MCP_OAUTH_B", "secret-b")

    path = tmp_path / keychain.FALLBACK_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"MCP_OAUTH_B": "secret-b"}
    assert store.load("MCP_OAUTH_B") == "secret-b"
    store.delete("MCP_OAUTH_B")
    assert store.load("MCP_OAUTH_B") is None
    assert json.loads(path.read_text()) == {}


def test_a_missing_security_tool_falls_back_to_the_file(tmp_path: Path) -> None:
    """A machine without ``/usr/bin/security`` still keeps the secret, in the file."""

    def missing(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Fail as a missing executable does.

        Args:
            argv: The command line.
            **_kwargs: Unused options.

        Raises:
            FileNotFoundError: Always.
        """
        raise FileNotFoundError(argv[0])

    store = keychain.SecretStore(tmp_path, runner=missing)
    store.save("MCP_OAUTH_C", "secret-c")

    assert store.load("MCP_OAUTH_C") == "secret-c"


def test_a_keychain_save_removes_an_older_file_copy(tmp_path: Path) -> None:
    """After the Keychain works again, the file no longer keeps the old secret."""
    security = FakeSecurity(broken=True)
    store = keychain.SecretStore(tmp_path, runner=security)
    store.save("MCP_OAUTH_D", "old")
    security.broken = False

    store.save("MCP_OAUTH_D", "new")

    assert store.load("MCP_OAUTH_D") == "new"
    assert json.loads((tmp_path / keychain.FALLBACK_FILE).read_text()) == {}


def test_a_large_secret_stays_in_the_keychain_in_parts(tmp_path: Path) -> None:
    """A secret too long for one ``security -i`` line goes to the Keychain in parts, not to the file."""
    security = FakeSecurity()
    store = keychain.SecretStore(tmp_path, runner=security)
    value = json.dumps({"access_token": "a" * 6000, "refresh_token": "r" * 3000})

    store.save("MCP_OAUTH_E", value)

    assert store.load("MCP_OAUTH_E") == value
    assert not (tmp_path / keychain.FALLBACK_FILE).exists()
    assert all(len(line) < LINE_LIMIT for _argv, stdin in security.calls for line in (stdin or "").splitlines())
    store.save("MCP_OAUTH_E", "short")
    assert store.load("MCP_OAUTH_E") == "short"
    assert [account for _service, account in security.items] == ["MCP_OAUTH_E"]
    store.save("MCP_OAUTH_E", value)
    store.delete("MCP_OAUTH_E")
    assert security.items == {}
    assert store.load("MCP_OAUTH_E") is None


def _no_security(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
    """Fail the test: Windows must not start the Mac tool.

    Args:
        argv: The command line.
        **_kwargs: Unused options.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError(argv)


@pytest.fixture
def dpapi(monkeypatch: pytest.MonkeyPatch) -> FakeDpapi:
    """Give the store the Windows path with a fake encryption.

    Args:
        monkeypatch: Sets the fakes.

    Returns:
        The fake.
    """
    monkeypatch.setattr(keychain, "IS_WINDOWS", True)
    return use_fake_dpapi(monkeypatch)


def _files(directory: Path) -> dict[str, bytes]:
    """Read every file of a folder but the lock file.

    Args:
        directory: The folder.

    Returns:
        The contents by name.
    """
    return {path.name: path.read_bytes() for path in directory.iterdir() if path.suffix != ".lock"}


def test_windows_keeps_only_encrypted_secrets(tmp_path: Path, dpapi: FakeDpapi) -> None:
    """Save, load, change and delete long secrets in one file that has no plain text, and never start ``security``."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    value = "made-up-token-" * 800
    assert store.load("MCP_OAUTH_A") is None

    assert store.save("MCP_OAUTH_A", value)
    assert store.save("MCP_OAUTH_B", "second-token", fallback=False)

    files = _files(tmp_path)
    assert list(files) == [keychain.FALLBACK_FILE]
    assert b"token" not in files[keychain.FALLBACK_FILE]
    assert (store.load("MCP_OAUTH_A"), store.load("MCP_OAUTH_B")) == (value, "second-token")
    store.delete("MCP_OAUTH_A")
    assert (store.load("MCP_OAUTH_A"), store.load("MCP_OAUTH_B")) == (None, "second-token")
    assert dpapi.memory == {}


def test_windows_save_fails_closed(tmp_path: Path, dpapi: FakeDpapi) -> None:
    """Raise, or answer no to a caller that asks, and keep the file as it was when the encryption fails."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    dpapi.broken = True
    with pytest.raises(OSError, match="CryptProtectData failed") as caught:
        store.save("MCP_OAUTH_A", "made-up-token")
    assert "made-up-token" not in str(caught.value)
    assert not store.save("MCP_OAUTH_A", "made-up-token", fallback=False)
    assert _files(tmp_path) == {}

    dpapi.broken = False
    store.save("MCP_OAUTH_A", "first")
    before = _files(tmp_path)
    dpapi.broken = True
    with pytest.raises(OSError, match="CryptProtectData failed"):
        store.save("MCP_OAUTH_A", "made-up-token")
    assert _files(tmp_path) == before


def test_windows_does_not_use_plain_or_damaged_values(tmp_path: Path, dpapi: FakeDpapi) -> None:
    """Give no secret for a value that Windows did not encrypt, and keep the other secrets."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    store.save("MCP_OAUTH_A", "good")
    path = tmp_path / keychain.FALLBACK_FILE
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, "PLAIN": "plain-token", "BASE64": "cGxhaW4="}))

    assert store.load("PLAIN") is None
    assert store.load("BASE64") is None
    assert store.load("MCP_OAUTH_A") == "good"


def test_windows_save_keeps_a_file_that_it_cannot_read(
    tmp_path: Path, dpapi: FakeDpapi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Do not replace the only store with a new one because another program has it open."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    store.save("MCP_OAUTH_A", "good")
    before = _files(tmp_path)

    def refuse(*_args: Any, **_kwargs: Any) -> str:
        """Fail as Windows does for a file that another program has open.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            PermissionError: Always.
        """
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", refuse)
        patch.setattr(vault_key, "_BUSY_SECONDS", 0.01)
        with pytest.raises(PermissionError):
            store.load("MCP_OAUTH_A")
        with pytest.raises(PermissionError):
            store.save("MCP_OAUTH_B", "new")
    assert _files(tmp_path) == before


@pytest.mark.parametrize("busy", [2, None], ids=["for_a_moment", "all_the_time"])
def test_windows_waits_for_a_program_that_has_the_file(
    busy: int | None, tmp_path: Path, dpapi: FakeDpapi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Try the replacement again for a short time, then fail and keep the old file.

    Args:
        busy: How many tries fail, or ``None`` for all of them.
        tmp_path: The state folder.
        dpapi: The fake encryption.
        monkeypatch: Makes the replacement fail.
    """
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    store.save("MCP_OAUTH_A", "old")
    before = _files(tmp_path)
    real, tries = Path.replace, []

    def replace(path: Path, target: Path) -> Path:
        """Refuse the first tries.

        Args:
            path: The new file.
            target: The old file.

        Returns:
            The new path.

        Raises:
            PermissionError: While the other program has the file.
        """
        tries.append(path)
        if busy is None or len(tries) <= busy:
            raise PermissionError
        return real(path, target)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(vault_key, "_BUSY_POLL_SECONDS", 0.001)
    monkeypatch.setattr(vault_key, "_BUSY_SECONDS", 30 if busy else 0.01)
    if busy:
        store.save("MCP_OAUTH_A", "new")
        assert store.load("MCP_OAUTH_A") == "new"
    else:
        with pytest.raises(PermissionError):
            store.save("MCP_OAUTH_A", "new")
        assert _files(tmp_path) == before


def test_windows_load_waits_for_a_program_that_has_the_file(
    tmp_path: Path, dpapi: FakeDpapi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give the secret after a failed read, because "no secret" would end a good sign-in."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    store.save("MCP_OAUTH_A", "good")
    real, tries = Path.read_text, []

    def read_text(path: Path, *args: Any, **kwargs: Any) -> str:
        """Refuse the first read.

        Args:
            path: The file.
            *args: The options.
            **kwargs: The options by name.

        Returns:
            The text.

        Raises:
            PermissionError: On the first read.
        """
        tries.append(path)
        if len(tries) == 1:
            raise PermissionError
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)

    assert store.load("MCP_OAUTH_A") == "good"
    assert len(tries) == 2


def test_windows_load_reads_under_the_lock(tmp_path: Path, dpapi: FakeDpapi, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold the lock during the read, because Windows does not replace a file that a reader has open."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    store.save("MCP_OAUTH_A", "good")
    real_lock, real_read, held = store._locked, store._read_file, []

    @contextmanager
    def locked() -> Generator[None]:
        """Take the lock and note it.

        Yields:
            Nothing.
        """
        with real_lock():
            held.append("locked")
            yield
            held.append("unlocked")

    def read_file() -> dict[str, str]:
        """Note the read.

        Returns:
            The data.
        """
        held.append("read")
        return real_read()

    monkeypatch.setattr(store, "_locked", locked)
    monkeypatch.setattr(store, "_read_file", read_file)

    assert store.load("MCP_OAUTH_A") == "good"
    assert held == ["locked", "read", "unlocked"]


def test_windows_save_keeps_a_damaged_file(tmp_path: Path, dpapi: FakeDpapi) -> None:
    """Put a damaged file aside, because it can still hold good encrypted values, and leave an empty one alone."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    store.save("MCP_OAUTH_A", "good")
    path = tmp_path / keychain.FALLBACK_FILE
    damaged = path.read_bytes()[:-1]
    path.write_bytes(damaged)

    store.save("MCP_OAUTH_B", "new")
    store.delete("MCP_OAUTH_B")
    store.save("MCP_OAUTH_C", "newer")
    damaged_again = path.read_bytes()[:-1]
    path.write_bytes(damaged_again)
    store.save("MCP_OAUTH_D", "newest")

    assert store.load("MCP_OAUTH_D") == "newest"
    files = _files(tmp_path)
    files.pop(keychain.FALLBACK_FILE)
    assert all(name.startswith(f"{keychain.FALLBACK_FILE}.damaged-") for name in files)
    assert sorted(files.values()) == sorted([damaged, damaged_again])


def test_other_systems_do_not_wait_or_raise_for_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Off Windows, an unreadable file has no secret, and a refused replacement fails after one try."""
    monkeypatch.setattr(keychain, "IS_WINDOWS", False)
    monkeypatch.setattr(vault_key, "IS_WINDOWS", False)
    store = keychain.SecretStore(tmp_path, runner=FakeSecurity(broken=True))
    store.save("MCP_OAUTH_A", "good")
    tries: list[str] = []

    def refuse(path: Path, *_args: Any, **_kwargs: Any) -> Any:
        """Refuse every try.

        Args:
            path: The file.
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            PermissionError: Always.
        """
        tries.append(path.name)
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", refuse)
        assert store.load("MCP_OAUTH_A") is None
    assert tries == [keychain.FALLBACK_FILE]
    tries.clear()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", refuse)
        with pytest.raises(PermissionError):
            store.save("MCP_OAUTH_A", "new")
    assert len(tries) == 1
    assert store.load("MCP_OAUTH_A") == "good"


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows")
def test_real_windows_waits_for_a_program_that_has_the_file(tmp_path: Path) -> None:
    """Load and save while another handle has the file with no sharing, as a virus scanner can."""
    kernel32 = ctypes.WinDLL("kernel32.dll")  # ty: ignore[missing-attribute]
    pointer, number = ctypes.c_void_p, ctypes.c_uint32
    kernel32.CreateFileW.argtypes = [ctypes.c_wchar_p, number, number, pointer, number, number, pointer]
    kernel32.CreateFileW.restype = pointer
    kernel32.CloseHandle.argtypes = [pointer]
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    store.save("MCP_OAUTH_A", "old")

    def hold() -> threading.Timer:
        """Open the file for reading with no sharing, and close it a little later.

        Returns:
            The timer that closes it.
        """
        # GENERIC_READ, no sharing, OPEN_EXISTING.
        handle = kernel32.CreateFileW(str(store.path), 0x8000_0000, 0, None, 3, 0, None)
        assert handle != pointer(-1).value
        timer = threading.Timer(0.3, kernel32.CloseHandle, [handle])
        timer.start()
        return timer

    timer = hold()
    with pytest.raises(PermissionError):
        store.path.read_bytes()
    assert store.load("MCP_OAUTH_A") == "old"
    timer.join()
    timer = hold()
    store.save("MCP_OAUTH_A", "new")
    timer.join()
    assert store.load("MCP_OAUTH_A") == "new"


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows")
def test_real_windows_keeps_a_long_token_encrypted(tmp_path: Path) -> None:
    """Save and read a token of 10,000 characters, which is not in any file."""
    store = keychain.SecretStore(tmp_path, runner=_no_security)
    token = ("made-up-token-" * 715)[:10_000]

    assert store.save("MCP_OAUTH_A", token)

    files = _files(tmp_path)
    assert list(files) == [keychain.FALLBACK_FILE]
    assert b"made-up-token" not in files[keychain.FALLBACK_FILE]
    assert keychain.SecretStore(tmp_path, runner=_no_security).load("MCP_OAUTH_A") == token
    store.delete("MCP_OAUTH_A")
    assert store.load("MCP_OAUTH_A") is None


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows")
def test_real_windows_failure_writes_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise and write nothing when the real encryption call fails."""
    break_real_encryption(monkeypatch)
    store = keychain.SecretStore(tmp_path, runner=_no_security)

    with pytest.raises(OSError, match=r"CryptProtectData failed with Windows error [1-9]"):
        store.save("MCP_OAUTH_A", "made-up-token")

    assert _files(tmp_path) == {}
