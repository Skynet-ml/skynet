"""Test the Antigravity usage read with a fake agy, a fake sign-in and temporary homes."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

import pytest

from .. import antigravity_usage

LEGACY = "antigravity-oauth-token"
UNIFIED = f"{LEGACY}-unified"
MARKER = f"{UNIFIED}-session"
TOKEN = json.dumps({"access_token": "fake-secret", "id_token_email": "stored@example.test"})

# It writes down what it got, then does what the plan says.
FAKE_AGY = """\
    #!{python}
    import json, os, stat, sys, time
    from pathlib import Path

    root = Path({root!r})
    plan = json.loads((root / "plan.json").read_text())
    if "--version" in sys.argv:
        print(plan.get("version", "agy 1.5.30"))
        sys.exit(0)
    home = Path(os.environ["HOME"])
    folder = home / ".gemini" / "antigravity-cli"
    seen = {{
        "argv": sys.argv[1:],
        "env": dict(os.environ),
        "cwd": os.getcwd(),
        "home_modes": [stat.S_IMODE(p.stat().st_mode) for p in (home, folder.parent, folder)],
        "files": {{p.name: [stat.S_IMODE(p.stat().st_mode), p.read_text()] for p in folder.iterdir()}},
    }}
    with (root / "seen.jsonl").open("a") as log:
        log.write(json.dumps(seen) + "\\n")
    if "log" in plan:
        Path(sys.argv[sys.argv.index("--log-file") + 1]).write_text(plan["log"])
    # The real agy can refresh its token file.
    for path in folder.iterdir():
        path.write_text("refreshed")
    if plan.get("change"):
        calls = len((root / "seen.jsonl").read_text().splitlines())
        if calls <= plan["change"]:
            Path(plan["token"]).write_text(f"other account {{calls}}")
    time.sleep(plan.get("sleep", 0))
    sys.stdout.write(plan.get("stdout", "usage"))
    sys.stderr.write(plan.get("stderr", ""))
    sys.exit(plan.get("code", 0))
"""


class FakeAgy:
    """A fake agy program, the profile of the chats, and what agy saw."""

    def __init__(self, root: Path) -> None:
        """Make the program and an empty profile.

        Args:
            root: The test folder.
        """
        self.root = root
        self.state = root / "state"
        self.profile = self.state / "chat-providers" / "antigravity" / "antigravity-acp"
        self.profile.mkdir(parents=True)
        self.temp = root / "temp"
        self.temp.mkdir()
        self.binary = root / "bin" / "agy"
        self.binary.parent.mkdir()
        self.binary.write_text(textwrap.dedent(FAKE_AGY).format(python=sys.executable, root=str(root)))
        self.binary.chmod(0o755)
        self.plan()

    def plan(self, **plan: Any) -> None:
        """Set what agy does.

        Args:
            **plan: ``version``, ``stdout``, ``stderr``, ``code``, ``log``, ``sleep`` or ``change``.
        """
        (self.root / "plan.json").write_text(json.dumps({"token": str(self.profile / LEGACY), **plan}))

    def sign_in(self, name: str = LEGACY, content: str = TOKEN) -> Path:
        """Write a token file into the chats' profile.

        Args:
            name: The file name.
            content: The content.

        Returns:
            The file.
        """
        path = self.profile / name
        path.write_text(content)
        return path

    def read(self) -> antigravity_usage.AntigravityUsage:
        """Read the usage, and check that no temporary home stays.

        Returns:
            The result.
        """
        result = antigravity_usage.read_usage(self.state)
        assert list(self.temp.iterdir()) == []
        return result

    @property
    def seen(self) -> list[dict[str, Any]]:
        """Return what each usage run of agy saw."""
        log = self.root / "seen.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeAgy:
    """Install a fake agy, with the temporary homes in the test folder.

    Args:
        tmp_path: The test folder.
        monkeypatch: The pytest monkeypatch.

    Returns:
        The fake.
    """
    fake = FakeAgy(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(fake.temp))
    monkeypatch.setattr(antigravity_usage, "find_cli", lambda _name: str(fake.binary))
    monkeypatch.setattr(antigravity_usage.cli_settings, "user_env", lambda _cli: {})
    antigravity_usage._versions.clear()
    return fake


def test_agy_gets_a_private_copy_of_the_sign_in(agy: FakeAgy) -> None:
    """agy runs in a private home with the copied token, and the user's file stays as it is."""
    token = agy.sign_in()
    before = token.stat()
    agy.plan(stdout="the usage")
    assert agy.read() == antigravity_usage.AntigravityUsage("ok", "the usage", "stored@example.test")
    [seen] = agy.seen
    assert seen["home_modes"] == [0o700, 0o700, 0o700]
    assert seen["files"] == {LEGACY: [0o600, TOKEN]}
    assert seen["argv"][-2:] == ["usage", "--json"]
    home = seen["env"]["HOME"]
    assert Path(home).parent == agy.temp
    assert os.path.realpath(home) == os.path.realpath(seen["cwd"])
    # The fake agy changed its copy, and the copy never goes back.
    assert token.read_text() == TOKEN
    assert (token.stat().st_mtime_ns, token.stat().st_mode) == (before.st_mtime_ns, before.st_mode)


def test_agy_gets_no_variable_that_selects_another_account(agy: FakeAgy, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keys and profile variables do not reach agy, and it keeps its token in the file."""
    agy.sign_in()
    user = {"GEMINI_API_KEY": "fake-key", "GEMINI_HOME": "/other", "BROWSER": "open", "KEPT": "yes"}
    monkeypatch.setattr(antigravity_usage.cli_settings, "user_env", lambda _cli: user)
    agy.read()
    env = agy.seen[0]["env"]
    assert not {"GEMINI_API_KEY", "GEMINI_HOME", "BROWSER"} & env.keys()
    assert env["KEPT"] == "yes"
    assert (env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], env["AGY_ACP_FORCE_FILE_STORAGE"]) == ("1", "1")
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
    assert env["SSH_CONNECTION"]


@pytest.mark.parametrize(("setting", "name"), [("", UNIFIED), ("true", UNIFIED), ("0", LEGACY)])
def test_the_session_marker_selects_the_unified_sign_in(
    agy: FakeAgy, monkeypatch: pytest.MonkeyPatch, setting: str, name: str
) -> None:
    """The unified token counts only with its marker, and not when the user turned it off."""
    agy.sign_in()
    agy.sign_in(UNIFIED, "unified token")
    agy.sign_in(MARKER, "")
    monkeypatch.setattr(antigravity_usage.cli_settings, "user_env", lambda _cli: {"AGY_UNIFIED_LOGIN": setting})
    assert agy.read().state == "ok"
    files = agy.seen[0]["files"]
    assert files == (
        {UNIFIED: [0o600, "unified token"], MARKER: [0o600, ""]} if name == UNIFIED else {LEGACY: [0o600, TOKEN]}
    )


@pytest.mark.parametrize("marker", [False, True], ids=["no_file", "marker_without_its_token"])
def test_a_missing_sign_in_file_starts_nothing(agy: FakeAgy, marker: bool) -> None:
    """With no token, agy must not run: it could use the sign-in of the user's terminal."""
    if marker:
        agy.sign_in()
        agy.sign_in(MARKER, "")
    assert agy.read().state == "sign_in"
    assert agy.seen == []


@pytest.mark.parametrize("version", ["agy 1.5.21", "1.4.99"])
def test_an_old_agy_needs_an_update_and_gets_no_sign_in(agy: FakeAgy, version: str) -> None:
    """An agy without the usage command does not get the token."""
    agy.sign_in()
    agy.plan(version=version)
    assert agy.read().state == "update"
    assert agy.seen == []


def test_an_agy_with_no_version_shows_by_its_error_that_it_is_old(agy: FakeAgy) -> None:
    """The error of an unknown command also asks for an update."""
    agy.sign_in()
    agy.plan(version="dev", code=2, stderr='error: unexpected argument "usage"\n')
    assert agy.read().state == "update"


def test_a_missing_agy_fails(agy: FakeAgy, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no agy on this computer there is no usage."""
    agy.sign_in()
    monkeypatch.setattr(antigravity_usage, "find_cli", lambda _name: None)
    assert agy.read().state == "failed"


@pytest.mark.parametrize(
    ("stderr", "state"),
    [("Error: Please sign in to view account usage.\n", "sign_in"), ("network fake-secret\n", "failed")],
    ids=["signed_out", "failed"],
)
def test_a_failed_run_deletes_the_copy_and_logs_no_content(
    agy: FakeAgy, caplog: pytest.LogCaptureFixture, stderr: str, state: str
) -> None:
    """The copy goes away after a failure, and the log has no token, email or output."""
    agy.sign_in()
    agy.plan(code=1, stderr=stderr)
    with caplog.at_level(logging.DEBUG):
        assert agy.read().state == state
    assert len(agy.seen) == 1
    assert "fake-secret" not in caplog.text
    assert "example.test" not in caplog.text


def test_a_slow_agy_stops_and_its_copy_goes_away(agy: FakeAgy, monkeypatch: pytest.MonkeyPatch) -> None:
    """At the deadline agy ends and the copy is deleted."""
    agy.sign_in()
    agy.plan(sleep=60)
    antigravity_usage._versions[(str(agy.binary), agy.binary.stat().st_mtime_ns)] = (1, 5, 30)
    monkeypatch.setattr(antigravity_usage, "_TIMEOUT_SECONDS", 2.0)
    assert agy.read().state == "failed"


@pytest.mark.parametrize("linked", ["file", "folder"])
def test_a_linked_sign_in_is_not_copied(agy: FakeAgy, linked: str) -> None:
    """A link could point to another file of the user, so the read refuses it."""
    if linked == "file":
        target = agy.root / "target"
        target.write_text(TOKEN)
        (agy.profile / LEGACY).symlink_to(target)
    else:
        agy.sign_in()
        moved = agy.profile.rename(agy.root / "moved")
        agy.profile.symlink_to(moved)
    assert agy.read().state == "failed"
    assert agy.seen == []


@pytest.mark.parametrize(("changes", "state"), [(1, "ok"), (2, "failed")])
def test_a_sign_in_that_changes_during_the_read_gives_one_more_read(agy: FakeAgy, changes: int, state: str) -> None:
    """An answer of the account before the change does not count, and the read tries again only once."""
    agy.sign_in()
    agy.plan(change=changes)
    assert agy.read().state == state
    assert len(agy.seen) == 2


def test_the_log_names_the_account_before_the_sign_in_file(agy: FakeAgy) -> None:
    """agy's own log is the newer source of the email."""
    agy.sign_in()
    agy.plan(log="server_oauth.go:88] applyAuthResult: email=log@example.test, authMethod=x\n")
    assert agy.read().email == "log@example.test"
