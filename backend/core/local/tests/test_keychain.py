"""Tests for the Mac app's local secret store: the Keychain first, a private file second."""

from __future__ import annotations

import json
import stat
import subprocess
from pathlib import Path
from typing import Any

from .. import keychain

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
