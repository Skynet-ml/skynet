"""Tests for the desktop app's BYOK vault key file and the settings that load it.

The ``windows`` cases use the real encryption of Windows. The other Windows cases use :class:`FakeDpapi`.
"""

from __future__ import annotations

import ctypes
import stat
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from ...config import Settings
from .. import vault_key
from ..vault_key import VAULT_KEY_FILE, load_or_create_vault_key

_BACKEND = Path(__file__).parents[3]
# Says that it is ready, waits for the start, and gives the key.
_LOAD_KEY = """
import sys
from core.local.vault_key import load_or_create_vault_key
print("ready", flush=True)
sys.stdin.readline()
print(load_or_create_vault_key(sys.argv[1]))
"""


class FakeDpapi:
    """Stand in for ``crypt32.dll`` and ``kernel32.dll``: "encrypts" by turning every bit, after a mark."""

    MARK = b"dpapi:"

    def __init__(self) -> None:
        """Start with calls that work."""
        self.broken = False
        self.memory: dict[int, Any] = {}

    def library(self, name: str, **options: Any) -> SimpleNamespace:
        """Load a library, only from the system folder.

        Args:
            name: The library.
            **options: How to load it.

        Returns:
            The functions of both libraries.
        """
        assert name in {"crypt32.dll", "kernel32.dll"}
        assert options["winmode"] == 0x0800

        def encrypt(*args: Any) -> int:
            """Encrypt as ``CryptProtectData``.

            Args:
                *args: The arguments of Windows.

            Returns:
                Whether it worked.
            """
            return self._call(encrypt, args, lambda data: self.MARK + bytes(byte ^ 0xFF for byte in data))

        def decrypt(*args: Any) -> int:
            """Decrypt as ``CryptUnprotectData``.

            Args:
                *args: The arguments of Windows.

            Returns:
                Whether it worked.
            """
            return self._call(
                decrypt,
                args,
                lambda data: (
                    bytes(byte ^ 0xFF for byte in data.removeprefix(self.MARK)) if data.startswith(self.MARK) else None
                ),
            )

        def free(address: int) -> None:
            """Free one output, which must hold no data any more.

            Args:
                address: The output.
            """
            assert (functions.LocalFree.argtypes, functions.LocalFree.restype) == ([ctypes.c_void_p], ctypes.c_void_p)
            assert not any(self.memory.pop(address).raw)

        functions = SimpleNamespace(CryptProtectData=encrypt, CryptUnprotectData=decrypt, LocalFree=free)
        return functions

    def _call(self, function: Any, args: tuple[Any, ...], change: Any) -> int:
        """Read the input structure and fill the output structure.

        Args:
            function: The called function, with the types that the module declared.
            args: The arguments of Windows.
            change: Gives the output, or ``None`` for input that it refuses.

        Returns:
            Whether it worked.
        """
        # Without these types, ``ctypes`` cuts a 64-bit pointer to 32 bits on Windows.
        blob, pointer = ctypes.POINTER(vault_key._Blob), ctypes.c_void_p
        assert function.argtypes == [blob, pointer, blob, pointer, pointer, ctypes.c_uint32, blob]
        assert function.restype is ctypes.c_int
        source, *unused, flags, result = args
        assert unused == [None] * 4
        assert flags == 1
        output = None if self.broken else change(ctypes.string_at(source._obj.data, source._obj.size))
        if output is None:
            return 0
        buffer = ctypes.create_string_buffer(output, len(output))
        address = ctypes.addressof(buffer)
        self.memory[address] = buffer
        result._obj.data, result._obj.size = address, len(output)
        return 1


def use_fake_dpapi(monkeypatch: pytest.MonkeyPatch) -> FakeDpapi:
    """Give the module the Windows path with the fake libraries.

    Args:
        monkeypatch: Sets the fakes.

    Returns:
        The fake.
    """
    fake = FakeDpapi()
    monkeypatch.setattr(vault_key, "IS_WINDOWS", True)
    monkeypatch.setattr(ctypes, "WinDLL", fake.library, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 13, raising=False)
    return fake


def break_real_encryption(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the real encryption of Windows fail: plain data goes to its decryption, which refuses it.

    Args:
        monkeypatch: Changes the function that the module finds.
    """
    real = ctypes.WinDLL  # ty: ignore[missing-attribute]

    def library(name: str, **options: Any) -> Any:
        """Load the real library, with the wrong function under the name of the encryption.

        Args:
            name: The library.
            **options: How to load it.

        Returns:
            The library.
        """
        loaded = real(name, **options)
        if name == "crypt32.dll":
            return SimpleNamespace(CryptProtectData=loaded.CryptUnprotectData)
        return loaded

    monkeypatch.setattr(ctypes, "WinDLL", library)


def test_creates_a_private_key_once_and_reads_it_back(tmp_path: Path) -> None:
    """Create a valid key readable only by the user, then return the same key on every later call.

    Args:
        tmp_path: Holds the state directory.
    """
    state = tmp_path / "state"
    key = load_or_create_vault_key(state)
    Fernet(key.encode("ascii"))
    path = state / VAULT_KEY_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_or_create_vault_key(state) == key
    assert path.read_text(encoding="ascii") == key


def test_concurrent_starts_share_one_key(tmp_path: Path) -> None:
    """Give the API and the worker the same key when they start at the same time.

    Args:
        tmp_path: The state directory.
    """
    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = set(pool.map(lambda _: load_or_create_vault_key(tmp_path), range(16)))
    assert len(keys) == 1


def test_refuses_to_replace_a_damaged_key(tmp_path: Path) -> None:
    """Raise on a damaged key file, because a new key would make every saved provider key unreadable.

    Args:
        tmp_path: The state directory.
    """
    (tmp_path / VAULT_KEY_FILE).write_text("not-a-fernet-key", encoding="ascii")
    with pytest.raises(ValueError, match="does not hold a valid BYOK vault key"):
        load_or_create_vault_key(tmp_path)
    assert (tmp_path / VAULT_KEY_FILE).read_text(encoding="ascii") == "not-a-fernet-key"


def test_recovers_from_an_empty_key_file(tmp_path: Path) -> None:
    """Replace an empty key file left by a crash, so the app starts, and keep the new key after that.

    Args:
        tmp_path: The state directory.
    """
    path = tmp_path / VAULT_KEY_FILE
    path.write_bytes(b"")
    key = load_or_create_vault_key(tmp_path)
    Fernet(key.encode("ascii"))
    assert path.read_text(encoding="ascii") == key
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_or_create_vault_key(tmp_path) == key
    assert sorted(p.name for p in tmp_path.iterdir()) == [VAULT_KEY_FILE, f"{VAULT_KEY_FILE}.lock"]


def test_concurrent_starts_after_a_crash_share_one_key(tmp_path: Path) -> None:
    """Give every concurrent start the same new key when an empty key file is in the way.

    Args:
        tmp_path: The state directory.
    """
    (tmp_path / VAULT_KEY_FILE).write_bytes(b"\n")
    with ThreadPoolExecutor(max_workers=8) as pool:
        keys = set(pool.map(lambda _: load_or_create_vault_key(tmp_path), range(16)))
    assert len(keys) == 1
    assert (tmp_path / VAULT_KEY_FILE).read_text(encoding="ascii") == keys.pop()


def test_concurrent_processes_share_one_key(tmp_path: Path) -> None:
    """Give separate processes, as the API and the worker are, the same key.

    Args:
        tmp_path: The state directory.
    """
    with ProcessPoolExecutor(max_workers=4) as pool:
        keys = set(pool.map(load_or_create_vault_key, [str(tmp_path)] * 8))
    assert len(keys) == 1


def test_local_settings_load_the_key_and_hosted_settings_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fill the vault key only in local mode, and let an explicit key win.

    Args:
        tmp_path: Holds the state directories.
        monkeypatch: Clears a vault key from the environment.
    """
    monkeypatch.delenv("BYOK_VAULT_KEY", raising=False)
    local_dir = tmp_path / "local"
    local = Settings(_env_file=None, APP_LOCAL_MODE=True, APP_LOCAL_STATE_DIR=str(local_dir), API_HOST="127.0.0.1")
    assert local.byok_vault_key is not None
    assert local.byok_vault_key.get_secret_value() == (local_dir / VAULT_KEY_FILE).read_text(encoding="ascii")

    hosted_dir = tmp_path / "hosted"
    hosted = Settings(_env_file=None, APP_LOCAL_STATE_DIR=str(hosted_dir))
    assert hosted.byok_vault_key is None
    assert not hosted_dir.exists()

    explicit = Fernet.generate_key().decode("ascii")
    pinned_dir = tmp_path / "pinned"
    pinned = Settings(
        _env_file=None,
        APP_LOCAL_MODE=True,
        APP_LOCAL_STATE_DIR=str(pinned_dir),
        API_HOST="127.0.0.1",
        BYOK_VAULT_KEY=explicit,
    )
    assert pinned.byok_vault_key == SecretStr(explicit)
    assert not (pinned_dir / VAULT_KEY_FILE).exists()


def test_windows_encrypts_the_key_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep only the encrypted key on the disk, give the same key again, and free all memory of Windows.

    Args:
        tmp_path: The state directory.
        monkeypatch: Sets the fake encryption.
    """
    fake = use_fake_dpapi(monkeypatch)
    key = load_or_create_vault_key(tmp_path)

    Fernet(key.encode("ascii"))
    stored = (tmp_path / VAULT_KEY_FILE).read_bytes()
    assert stored.startswith(FakeDpapi.MARK)
    assert key.encode("ascii") not in stored
    assert load_or_create_vault_key(tmp_path) == key
    assert fake.memory == {}


@pytest.mark.parametrize("empty", [False, True], ids=["no_file", "empty_file"])
def test_windows_writes_no_key_when_the_encryption_fails(
    empty: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raise, and leave no key and no temporary file.

    Args:
        empty: Whether an empty key file is there from a crash.
        tmp_path: The state directory.
        monkeypatch: Sets the fake encryption.
    """
    use_fake_dpapi(monkeypatch).broken = True
    path = tmp_path / VAULT_KEY_FILE
    if empty:
        path.touch()

    with pytest.raises(OSError, match="CryptProtectData failed with Windows error 13"):
        load_or_create_vault_key(tmp_path)

    left = {file.name: file.read_bytes() for file in tmp_path.iterdir() if file.suffix != ".lock"}
    assert left == ({VAULT_KEY_FILE: b""} if empty else {})


def test_windows_keeps_a_key_that_it_cannot_decrypt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Raise and keep the file, also for a key in plain text, because a new key would lose every saved provider key.

    Args:
        tmp_path: The state directory.
        monkeypatch: Sets the fake encryption.
    """
    use_fake_dpapi(monkeypatch)
    plain = Fernet.generate_key()
    (tmp_path / VAULT_KEY_FILE).write_bytes(plain)

    with pytest.raises(OSError, match="cannot decrypt the BYOK vault key") as caught:
        load_or_create_vault_key(tmp_path)

    assert plain.decode("ascii") not in str(caught.value)
    assert (tmp_path / VAULT_KEY_FILE).read_bytes() == plain


@pytest.mark.parametrize("busy", [1, None], ids=["for_a_moment", "all_the_time"])
def test_windows_starts_while_a_program_has_the_temporary_file(
    busy: int | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give the installed key, also when the temporary file, which is encrypted, cannot go away.

    Args:
        busy: How many tries fail, or ``None`` for all of them.
        tmp_path: The state directory.
        monkeypatch: Sets the fake encryption and refuses the removal.
    """
    use_fake_dpapi(monkeypatch)
    real, tries = Path.unlink, []

    def unlink(path: Path, missing_ok: bool = False) -> None:
        """Refuse the first tries.

        Args:
            path: The file.
            missing_ok: Whether a missing file is fine.

        Raises:
            PermissionError: While the other program has the file.
        """
        tries.append(path)
        if busy is None or len(tries) <= busy:
            raise PermissionError
        real(path, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        patch.setattr(vault_key, "_BUSY_SECONDS", 30 if busy else 0.01, raising=False)
        key = load_or_create_vault_key(tmp_path)

    assert load_or_create_vault_key(tmp_path) == key
    left = [file for file in tmp_path.iterdir() if file.name.startswith(".")]
    assert len(left) == (0 if busy else 1)
    assert all(key.encode("ascii") not in file.read_bytes() for file in left)


@pytest.mark.parametrize("action", ["replace", "read_bytes"])
def test_windows_waits_for_a_program_that_has_the_key_file(
    action: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Try again when the first replacement of an empty key file, or the first read, fails.

    Args:
        action: The method of ``Path`` that fails first.
        tmp_path: The state directory.
        monkeypatch: Sets the fake encryption and refuses the first try.
    """
    use_fake_dpapi(monkeypatch)
    (tmp_path / VAULT_KEY_FILE).touch()
    real, tries = getattr(Path, action), []

    def once_busy(path: Path, *args: Any) -> Any:
        """Refuse the first try.

        Args:
            path: The file.
            *args: The arguments of the method.

        Returns:
            The result of the method.

        Raises:
            PermissionError: On the first try.
        """
        tries.append(path)
        if len(tries) == 1:
            raise PermissionError
        return real(path, *args)

    monkeypatch.setattr(Path, action, once_busy)

    key = load_or_create_vault_key(tmp_path)

    assert len(tries) > 1
    assert load_or_create_vault_key(tmp_path) == key


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows")
def test_real_windows_processes_share_one_encrypted_key(tmp_path: Path) -> None:
    """Give two processes that start at the same time one key, which is not in the file.

    Args:
        tmp_path: The state directory.
    """
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", _LOAD_KEY, str(tmp_path)],
            cwd=_BACKEND,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    try:
        for process in processes:
            assert process.stdout is not None
            assert process.stdout.readline() == "ready\n"
        for process in processes:
            assert process.stdin is not None
            process.stdin.write("\n")
            process.stdin.flush()
        keys = {process.communicate(timeout=60)[0].strip() for process in processes}
    finally:
        for process in processes:
            process.kill()
            process.wait()

    assert [process.returncode for process in processes] == [0, 0]
    assert len(keys) == 1
    key = keys.pop().encode("ascii")
    Fernet(key)
    assert key not in (tmp_path / VAULT_KEY_FILE).read_bytes()
    assert load_or_create_vault_key(tmp_path).encode("ascii") == key


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows")
def test_real_windows_failures_write_and_replace_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a file that Windows cannot decrypt, and write no key when Windows does not encrypt it.

    Args:
        tmp_path: Holds the state directories.
        monkeypatch: Makes the encryption fail.
    """
    damaged = tmp_path / "damaged"
    damaged.mkdir()
    (damaged / VAULT_KEY_FILE).write_bytes(b"made-up damaged data")
    with pytest.raises(OSError, match="cannot decrypt the BYOK vault key"):
        load_or_create_vault_key(damaged)
    assert (damaged / VAULT_KEY_FILE).read_bytes() == b"made-up damaged data"

    break_real_encryption(monkeypatch)
    with pytest.raises(OSError, match=r"CryptProtectData failed with Windows error [1-9]"):
        load_or_create_vault_key(tmp_path / "new")
    assert [file.name for file in (tmp_path / "new").iterdir()] == [f"{VAULT_KEY_FILE}.lock"]
