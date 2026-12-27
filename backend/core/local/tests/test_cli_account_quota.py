"""Tests for the plan limits of the added Claude Code and Codex accounts, with a fake CLI and a temporary HOME."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from core.api.routers import local_accounts
from core.config import settings
from core.local import cli_accounts, cli_quota, host_login
from core.local.chat_providers import kept_clis, registry

# Logs ``folder|arguments|token``. The file ``used`` in an account's folder holds its session percent, and a
# file ``slow`` keeps a read of the limits open. The Codex answers do not wait for the requests.
_FAKE_CLI = """#!/bin/sh
folder="${CLAUDE_CONFIG_DIR:-${CODEX_HOME:-first}}"
echo "$folder|$*|${CLAUDE_CODE_OAUTH_TOKEN:-none}" >> "CALLS_LOG"
case "$*" in
  *status) [ -f "$folder/used" ] || exit 1; exit 0 ;;
  *logout) rm -f "$folder/used"; exit 0 ;;
  *login) echo 5 > "$folder/used"; exit 0 ;;
esac
[ -f "$folder/slow" ] && { echo $$ > "$folder/pid"; exec sleep 60; }
used="$(cat "$folder/used" 2>/dev/null)"
case "$*" in
  *app-server*)
    echo '{"id": 1, "result": {}}'
    if [ -n "$used" ]; then
      echo '{"id": 3, "result": {"account": {"email": "user@example.com", "planType": "pro"}}}'
      echo '{"id": 2, "result": {"rateLimits": {"primary": {"usedPercent": '"$used"', "windowDurationMins": 300}}}}'
    else
      echo '{"id": 3, "result": {"account": null, "requiresOpenaiAuth": true}}'
      echo '{"id": 2, "error": {"message": "codex account authentication required to read rate limits"}}'
    fi
    exec sleep 60 ;;
  *) [ -n "$used" ] && echo "Current session: $used% used" || echo "Total cost: \\$0.00" ;;
esac
"""

_BOTH = pytest.mark.parametrize(("provider", "cli"), [("claude-code", "claude"), ("codex-cli", "codex")])


@pytest.fixture
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Install the fake CLI, a fake Trash and an empty state folder, and start and end with no cached quota.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Yields:
        The file with one line for each call of the fake CLI.
    """
    log = tmp_path / "calls.log"
    log.touch()
    fake = tmp_path / "fake-cli"
    fake.write_text(_FAKE_CLI.replace("CALLS_LOG", str(log)))
    fake.chmod(0o755)
    (tmp_path / "home").mkdir()
    (tmp_path / "trash").mkdir()
    trash = tmp_path / "fake-trash"
    trash.write_text(f'#!/bin/sh\nmv "$1" "{tmp_path}/trash/"\n')
    trash.chmod(0o755)
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "inherited-token")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: str(fake))
    monkeypatch.setattr(cli_accounts, "claude_login_token", lambda _settings: "skynet-token")
    monkeypatch.setattr(cli_accounts, "_TRASH_BINARY", str(trash))
    monkeypatch.setattr(cli_quota, "find_codex", lambda: str(fake))
    monkeypatch.setattr(kept_clis, "sign_outs", kept_clis.sign_outs.copy())
    cli_quota.clear_quota_cache()
    yield log
    cli_quota.clear_quota_cache()


def _add(provider: str, name: str, used: int | None) -> tuple[str, Path]:
    """Add an account, signed in when it has a used percent.

    Args:
        provider: The provider.
        name: The label that the app shows for the account, kept as its email.
        used: The session percent that the fake CLI reports, or ``None`` for a signed-out account.

    Returns:
        The account's id and folder.
    """
    account = cli_accounts.add(provider).id
    cli_accounts.keep_email(provider, account, name)
    folder = cli_accounts.folder(provider, account)
    if used is not None:
        (folder / "used").write_text(str(used))
    return account, folder


def _shown(cli: str) -> list[tuple[str, str, list[float]]]:
    """Read the limits of the added accounts.

    Args:
        cli: ``claude`` or ``codex``.

    Returns:
        The name, status and used percents of each account.
    """
    listed = cli_quota.read_account_quotas(wait_seconds=30)[cli]["accounts"]
    return [
        (item["name"], item["quota"]["status"], [window["used_percent"] for window in item["quota"]["windows"]])
        for item in listed
    ]


async def _until(done: Callable[[], bool]) -> None:
    """Wait up to 30 s for a step of another process.

    Args:
        done: Return ``True`` once the step ended.
    """
    deadline = time.monotonic() + 30
    while not done():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.02)


def _reads(log: Path) -> list[str]:
    """Return the logged reads of the limits, without the status, logout and login calls.

    Args:
        log: The file that ``calls`` returns.

    Returns:
        One ``folder|arguments|token`` line for each read.
    """
    return [line for line in log.read_text().splitlines() if "/usage" in line or "app-server" in line]


@_BOTH
def test_each_account_shows_its_own_limits(calls: Path, provider: str, cli: str) -> None:
    """Each account's read uses its own folder and no token of Skynet, and a signed-out account says so."""
    _, work = _add(provider, "Work", 40)
    _, home = _add(provider, "Home", 7)
    _add(provider, "New", None)
    assert _shown(cli) == [("Work", "ok", [40.0]), ("Home", "ok", [7.0]), ("New", "reconnect", [])]
    reads = _reads(calls)
    assert {line.split("|")[0] for line in reads} >= {str(work), str(home)}
    assert "token" not in "".join(reads)
    cli_accounts.keep_email(provider, cli_accounts.FIRST, "mine@example.com")
    assert cli_quota.read_account_quotas()[cli]["account_name"] == "mine@example.com"
    # A second look uses the cache.
    _shown(cli)
    assert len(_reads(calls)) == len(reads) == 3


def test_a_message_reads_the_kept_account_and_starts_no_cli(calls: Path) -> None:
    """The details of a chat turn use the last quota read, and say nothing before the first one (SKY-1443)."""
    account, _ = _add("codex-cli", "Work", 40)
    assert cli_quota.cached_account("codex-cli", account) is None
    assert _reads(calls) == []
    _shown("codex")
    reads = len(_reads(calls))
    assert cli_quota.cached_account("codex-cli", account) == {"email": "user@example.com", "plan": "Pro"}
    assert cli_quota.cached_account("codex-cli", "another") is None
    assert len(_reads(calls)) == reads


def test_an_added_codex_account_offers_no_reset(calls: Path) -> None:
    """The reset acts on the first account, so an added account has no credits to use."""
    _add("codex-cli", "Work", 40)
    [item] = cli_quota.read_account_quotas(wait_seconds=30)["codex"]["accounts"]
    assert item["quota"]["credits"] is None


@_BOTH
def test_a_cli_that_is_not_installed_is_unavailable(
    calls: Path, monkeypatch: pytest.MonkeyPatch, provider: str, cli: str
) -> None:
    """With no CLI on this Mac, the account stays on the list and shows no numbers."""
    _add(provider, "Work", 40)
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: None)
    monkeypatch.setattr(cli_quota, "find_codex", lambda: None)
    assert _shown(cli) == [("Work", "unavailable", [])]


@pytest.mark.parametrize("answer", [True, None])
def test_a_read_with_no_numbers_is_no_sign_out(
    calls: Path, monkeypatch: pytest.MonkeyPatch, answer: bool | None
) -> None:
    """Only the CLI's clear answer asks the user to sign in again."""
    _add("claude-code", "Work", None)
    monkeypatch.setattr(cli_accounts, "signed_in", lambda _provider, _account: answer)
    assert _shown("claude") == [("Work", "unknown", [])]


def test_a_damaged_account_list_shows_no_added_accounts(calls: Path, tmp_path: Path) -> None:
    """The first account's limits come from another read, so a damaged list must not raise."""
    _add("codex-cli", "Work", 40)
    [saved] = (tmp_path / "state").rglob("*.json")
    saved.write_text("{")
    none = {"account_name": "", "accounts": [], "order": []}
    assert cli_quota.read_account_quotas(wait_seconds=30) == {"claude": none, "codex": none}
    assert saved.read_text() == "{"


@pytest.mark.parametrize("how", ["sign_out", "remove"])
@_BOTH
async def test_leaving_an_account_stops_its_read_first(
    calls: Path, monkeypatch: pytest.MonkeyPatch, provider: str, cli: str, how: str
) -> None:
    """No CLI of the account runs after its sign-out, the folder does not come back, and other reads go on."""
    account, folder = _add(provider, "Work", 40)
    _, other = _add(provider, "Home", 7)
    for each in (folder, other):
        (each / "slow").touch()
    assert cli_quota.read_account_quotas(wait_seconds=0)[cli]["accounts"][0]["quota"]["status"] == "loading"
    await _until(lambda: all((each / "pid").is_file() and (each / "pid").read_text() for each in (folder, other)))
    keys = [cli_quota._account_key(provider, item.id) for item in cli_accounts.accounts(provider)[1:]]
    await _until(lambda: all(key in cli_quota._account_processes for key in keys))
    ([running], [others]) = (cli_quota._account_processes[key] for key in keys)
    run = cli_accounts._command

    def after_the_read(*args: Any) -> subprocess.CompletedProcess[str] | None:
        """Run the vendor's own command, once the read's CLI ended.

        Args:
            args: The arguments of ``_command``.

        Returns:
            The result of the command.
        """
        running.wait(10)
        return run(*args)

    monkeypatch.setattr(cli_accounts, "_command", after_the_read)
    try:
        await getattr(cli_accounts, how)(provider, account)
        assert running.poll() is not None
        assert others.poll() is None
        assert folder.exists() is (how == "sign_out")
    finally:
        cli_quota._forget_account(provider, keys[1].split("@")[1])
        await _until(lambda: not cli_quota._account_processes)
    if how == "sign_out":
        (folder / "slow").unlink()
        (other / "slow").unlink()
        # The next sign-in can be another person, so the sign-out forgets the email.
        assert _shown(cli) == [("", "reconnect", []), ("Home", "ok", [7.0])]


async def test_a_sign_out_stops_each_of_two_reads(calls: Path) -> None:
    """The email read and the limits read of one account run at the same time, and an ended one hides no other."""
    account, folder = _add("codex-cli", "me@example.com", 40)
    row = cli_accounts.find("codex-cli", account)
    key = cli_quota._account_key("codex-cli", account)
    (folder / "slow").touch()
    reads = [
        asyncio.create_task(asyncio.to_thread(read, row))
        for read in (cli_quota.keep_codex_email, cli_quota._read_codex_account, cli_quota.keep_codex_email)
    ]
    await _until(lambda: len(cli_quota._account_processes.get(key, ())) == 3)
    running = list(cli_quota._account_processes[key])
    try:
        cli_quota._kill_group(running[0])
        await _until(lambda: len(cli_quota._account_processes[key]) == 2)
        await cli_accounts.sign_out("codex-cli", account)
        assert [process.poll() is not None for process in running] == [True, True, True]
        (folder / "slow").unlink()
        await asyncio.gather(*reads)
        assert key not in cli_quota._account_processes
        assert cli_accounts.find("codex-cli", account).email == ""
    finally:
        for process in running:
            cli_quota._kill_group(process)


@pytest.mark.parametrize("ended", [False, True])
def test_a_cli_that_registers_late_stops(calls: Path, monkeypatch: pytest.MonkeyPatch, ended: bool) -> None:
    """A CLI that started before a sign-out stops, also when it registers after the sign-out began or ended.

    Args:
        calls: The folder of the fake CLI.
        monkeypatch: The patcher.
        ended: Whether the sign-out ended before the CLI registers.
    """
    account, _ = _add("codex-cli", "Work", 40)
    row = cli_accounts.find("codex-cli", account)
    stopped: list[object] = []
    monkeypatch.setattr(cli_quota, "_kill_group", stopped.append)
    process: Any = subprocess.Popen(["/usr/bin/true"], text=True)
    process.wait(10)
    before = cli_accounts.sign_in_generation("codex-cli", account)
    with cli_quota._account_process(row, process, before):
        assert stopped == []
    if ended:
        cli_accounts.login_changed("codex-cli", account)
    else:
        monkeypatch.setattr(cli_accounts, "is_leaving", lambda *_args: True)
    with cli_quota._account_process(row, process, before):
        assert stopped == [process]


@pytest.mark.parametrize("read", [cli_quota.keep_codex_email, cli_quota._read_codex_account])
def test_codex_saves_no_email_from_before_a_sign_out(
    calls: Path, monkeypatch: pytest.MonkeyPatch, read: Callable[[cli_accounts.CliAccount], Any]
) -> None:
    """The answer of the old sign-in comes after a whole sign-out, and the email stays forgotten.

    Args:
        calls: The folder of the fake CLI.
        monkeypatch: The patcher.
        read: The read that gets the old answer.
    """
    account, _ = _add("codex-cli", "", 40)
    row = cli_accounts.find("codex-cli", account)
    emails = ["old@example.com"]

    def answer(*_args: Any) -> dict[Any, dict[str, Any]]:
        """Answer with the old sign-in once, while the account signs out, and then as signed out.

        Args:
            _args: Unused.

        Returns:
            The answers.
        """
        if not emails:
            return {number: {"result": {"account": None, "requiresOpenaiAuth": True}} for number in (2, 3)}
        cli_accounts.login_changed("codex-cli", account)
        old = {"account": {"email": emails.pop(), "planType": "pro"}}
        return {2: {"result": old}, 3: {"result": old}}

    monkeypatch.setattr(cli_quota, "_host_codex_requests", answer)
    read(row)
    assert cli_accounts.find("codex-cli", account).email == ""


def test_the_usage_panel_and_settings_name_the_first_account_alike(calls: Path) -> None:
    """Only the limits of a Claude sign-in made in Skynet name its email, and both screens show it."""
    quota = cli_quota._quota("ok", account={"email": "me@example.com", "plan": "max"})
    cli_quota._cache["claude"] = (time.monotonic(), quota)
    shown = local_accounts._rows(cli_accounts.accounts("claude-code"))[0]["name"]
    assert shown == "me@example.com"
    assert cli_quota.read_account_quotas(wait_seconds=30)["claude"]["account_name"] == shown


@_BOTH
@pytest.mark.parametrize("email", ["new@example.com", ""], ids=["email", "no_email"])
def test_a_new_sign_in_on_the_first_account_forgets_the_old_limits(
    calls: Path, provider: str, cli: str, email: str
) -> None:
    """The email and the plan of the old sign-in go too, also when the new sign-in has no email.

    Args:
        calls: The folder of the fake CLI.
        provider: The provider.
        cli: The CLI id.
        email: The email of the new sign-in.
    """
    old = (time.monotonic(), cli_quota._quota("ok", account={"email": "old@example.com", "plan": "pro"}))
    cli_quota._cache[cli] = cli_quota._last_good[cli] = old
    cli_accounts.keep_email(provider, cli_accounts.FIRST, "old@example.com")
    cli_accounts.login_changed(provider, cli_accounts.FIRST)
    cli_accounts.keep_email(provider, cli_accounts.FIRST, email)
    assert cli not in cli_quota._cache
    assert cli not in cli_quota._last_good
    assert cli_quota.cached_account(provider, cli_accounts.FIRST) is None
    assert cli_quota.account_name(cli_accounts.find(provider, cli_accounts.FIRST)) == email


@_BOTH
async def test_a_read_that_starts_during_the_sign_out_stops(
    calls: Path, monkeypatch: pytest.MonkeyPatch, provider: str, cli: str
) -> None:
    """A usage poll during the vendor's logout does not leave a CLI that uses the login."""
    account, folder = _add(provider, "Work", 40)
    (folder / "slow").touch()
    seen: list[dict[str, Any]] = []
    run = cli_accounts._command

    def poll_first(*args: Any) -> subprocess.CompletedProcess[str] | None:
        """Poll the usage before the vendor's own command.

        Args:
            args: The arguments of ``_command``.

        Returns:
            The result of the command.
        """
        if not seen:
            seen.append(cli_quota.read_account_quotas(wait_seconds=30)[cli]["accounts"][0]["quota"])
        return run(*args)

    monkeypatch.setattr(cli_accounts, "_command", poll_first)
    started = time.monotonic()
    await cli_accounts.sign_out(provider, account)
    assert seen[0]["status"] == "unavailable"
    assert time.monotonic() - started < 15
    (folder / "slow").unlink()
    assert _shown(cli) == [("", "reconnect", [])]


@_BOTH
async def test_a_sign_in_shows_the_new_limits_at_once(
    calls: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, cli: str
) -> None:
    """The end of an account's sign-in drops the cached signed-out answer."""
    monkeypatch.setattr(host_login, "find_cli", lambda _name: str(tmp_path / "fake-cli"))
    monkeypatch.setitem(registry.PROVIDERS, provider, object())
    account, _ = _add(provider, "Work", None)
    assert _shown(cli) == [("Work", "reconnect", [])]
    key = f"{provider}@{account}"
    try:
        await host_login.start(key)
        await _until(lambda: (host_login.state(key) or {"status": "running"})["status"] != "running")
        await _until(lambda: cli_quota._account_key(provider, account) not in cli_quota._cache)
    finally:
        host_login.cancel(key)
    assert [row[1:] for row in _shown(cli)] == [("ok", [5.0])]


def test_the_fake_answers_are_valid_json() -> None:
    """A broken fake answer would show as an unavailable account."""
    lines = [
        line.strip()[6:-1]
        for line in _FAKE_CLI.splitlines()
        if line.strip().startswith("echo '{") and "$used" not in line
    ]
    assert [json.loads(line)["id"] for line in lines] == [1, 3, 3, 2]


@pytest.mark.parametrize("first", [False, True])
def test_codex_gives_the_email_of_the_asked_account(calls: Path, monkeypatch: pytest.MonkeyPatch, first: bool) -> None:
    """The first account is asked on its own folder, and an added one on its separate folder.

    Args:
        calls: The folder of the fake CLI.
        monkeypatch: The patcher.
        first: Whether the first account is asked.
    """
    asked: list[str | None] = []

    def answer(_binary: str, requests: list[dict[str, Any]], account: Any = None) -> dict[Any, dict[str, Any]]:
        """Answer as a codex that is signed in.

        Args:
            _binary: Unused.
            requests: The requests.
            account: The added account.

        Returns:
            The answer.
        """
        asked.append(account and account.id)
        assert [request["method"] for request in requests] == ["account/read"]
        return {requests[0]["id"]: {"result": {"account": {"email": "new@example.com", "planType": "pro"}}}}

    monkeypatch.setattr(cli_quota, "_host_codex_requests", answer)
    account = cli_accounts.FIRST if first else cli_accounts.add("codex-cli").id
    cli_quota.keep_codex_email(cli_accounts.find("codex-cli", account))
    assert cli_accounts.find("codex-cli", account).email == "new@example.com"
    assert asked == [None if first else account]


@pytest.mark.parametrize(
    ("answers", "email"),
    [
        ({}, "old@example.com"),
        ({2: {"error": {"code": -32601, "message": "Method not found"}}}, "old@example.com"),
        ({2: {"result": {"account": None, "requiresOpenaiAuth": True}}}, ""),
        ({2: {"result": {"account": {"type": "apiKey"}}}}, ""),
    ],
    ids=["no_answer", "old_codex", "signed_out", "api_key"],
)
def test_codex_forgets_an_email_only_on_an_answer_without_one(
    calls: Path, monkeypatch: pytest.MonkeyPatch, answers: dict[Any, dict[str, Any]], email: str
) -> None:
    """A read that failed keeps the saved email; an account that has none loses it.

    Args:
        calls: The folder of the fake CLI.
        monkeypatch: The patcher.
        answers: The answers of Codex.
        email: The email that stays saved.
    """
    work = cli_accounts.add("codex-cli").id
    cli_accounts.keep_email("codex-cli", work, "old@example.com")
    monkeypatch.setattr(cli_quota, "_host_codex_requests", lambda *_args: answers)
    cli_quota.keep_codex_email(cli_accounts.find("codex-cli", work))
    assert cli_accounts.find("codex-cli", work).email == email


def test_codex_saves_the_id_that_its_sessions_name(calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The id stays without a new answer, and another sign-in without an id clears it."""
    work = cli_accounts.add("codex-cli").id
    result: dict[str, Any] = {}
    monkeypatch.setattr(cli_quota, "_host_codex_requests", lambda *_args: {2: {"result": result}})
    saved = []
    for email, routing in (
        ("a@example.com", {"chatgptAccountId": "chatgpt-1"}),
        ("a@example.com", None),
        ("b@example.com", None),
        ("b@example.com", {"chatgptAccountId": "chatgpt-2"}),
        ("c@example.com", {"chatgptAccountId": 3}),
    ):
        result.clear()
        result.update(account={"email": email}, workspaceRouting=routing)
        cli_quota.keep_codex_email(cli_accounts.find("codex-cli", work))
        saved.append(cli_accounts.find("codex-cli", work).vendor_id)
    assert saved == ["chatgpt-1", "chatgpt-1", "", "chatgpt-2", ""]


def test_an_id_from_before_a_new_sign_in_is_not_saved(calls: Path) -> None:
    """The id of the earlier sign-in would give its use to the new one."""
    work = cli_accounts.add("codex-cli").id
    before = cli_accounts.sign_in_generation("codex-cli", work)
    cli_accounts.login_changed("codex-cli", work)
    cli_accounts.keep_vendor_id("codex-cli", work, "chatgpt-1", before)
    assert cli_accounts.find("codex-cli", work).vendor_id == ""


def test_a_codex_that_is_not_installed_keeps_the_saved_email(calls: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """There is nobody to ask, so nothing changes."""
    work = cli_accounts.add("codex-cli").id
    cli_accounts.keep_email("codex-cli", work, "old@example.com")
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: None)
    cli_quota.keep_codex_email(cli_accounts.find("codex-cli", work))
    assert cli_accounts.find("codex-cli", work).email == "old@example.com"
