"""The life of the engine process: start, restart, fatal exit codes and stop."""

from __future__ import annotations

import asyncio
import json
import os
import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ....config import settings
from ....platform_compat import IS_WINDOWS, new_group_kwargs
from ... import cli_secrets, paired_access
from ...tests.fake_wsl import turn_on
from .. import accounts, keep_awake, model_lists
from .. import engine as engine_mod
from ..client import T3Client, T3DisconnectedError
from ..engine import T3Engine, _end_leftovers, _ready_port

Noted = Callable[[str], list[dict[str, Any]]]


async def _until(check: Callable[[], bool]) -> None:
    """Wait for a condition.

    Args:
        check: The condition.
    """
    async with asyncio.timeout(20):
        while not check():  # noqa: ASYNC110 -- the state has no event
            await asyncio.sleep(0.01)


def _alive(pid: int) -> bool:
    """Tell whether a process runs.

    Args:
        pid: Its id.

    Returns:
        True when it runs.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_t3_connect_is_off_until_all_its_settings_are_set(
    engine_data: Path, noted: Noted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine gets the addresses of T3 Connect only as a full set, and only from Skynet's own settings."""
    monkeypatch.setattr(settings, "t3_connect_clerk_key", "pk_test_made-up")
    monkeypatch.setattr(settings, "t3_connect_client_id", "made-up")
    for address in ("", "https://relay.example.test"):
        monkeypatch.setattr(settings, "t3_connect_relay_url", address)
        engine = T3Engine()
        await engine.start()
        await _until(lambda engine=engine: engine.status()["state"] == "ready")
        await engine.stop()
    without, with_all = [
        {key: value for key, value in start["settings"]["t3"]["env"].items() if key.startswith("T3CODE_")}
        for start in noted("starts")
    ]
    assert without == {}
    assert with_all == {
        "T3CODE_RELAY_URL": "https://relay.example.test",
        "T3CODE_CLERK_PUBLISHABLE_KEY": "pk_test_made-up",
        "T3CODE_CLERK_CLI_OAUTH_CLIENT_ID": "made-up",
        "T3CODE_CLERK_JWT_TEMPLATE": "t3-relay",
    }


async def test_the_gateway_for_browsers_gets_a_secret_for_one_run(
    engine_data: Path, noted: Noted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine learns where the app's pages and API are. Its secret ends with the process."""
    monkeypatch.setattr(settings, "app_public_url", "http://127.0.0.1:4321")
    monkeypatch.setattr(settings, "port", 4322)
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] == "ready")
    (start,) = noted("starts")
    web = start["settings"]["web"]
    assert (web["pages"], web["api"]) == ("http://127.0.0.1:4321", "http://127.0.0.1:4322")
    assert paired_access.gate.knows(web["secret"])
    await engine.stop()
    assert not paired_access.gate.knows(web["secret"])


async def test_starts_calls_and_stops(
    engine_data: Path, noted: Noted, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The engine becomes ready, gets a clean environment, answers a call and ends."""
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setenv("SKYNET_TEST_SECRET", "do-not-pass")
    engine = T3Engine()
    with pytest.raises(T3DisconnectedError) as refused:
        engine.client()
    assert refused.value.reason == "off"
    await engine.start()
    await engine.start()
    assert engine.status()["state"] == "starting"
    await _until(lambda: engine.status()["state"] == "ready")
    assert await engine.client().call("threads", "get", "c1") == {"path": "/v1/threads/get", "args": ["c1"]}
    (start,) = noted("starts")
    assert "SKYNET_TEST_SECRET" not in start["env"]
    assert start["settings"]["token"] not in str(start["env"])
    assert len(start["settings"]["token"]) >= 32
    assert start["settings"]["t3"]["baseDir"] == str(engine_data)
    assert start["settings"]["browserFile"] == str(tmp_path / "agent-browser.json")
    assert start["settings"]["powerFile"] == str(tmp_path / "host-power.json")
    await engine.stop()
    assert engine.status()["state"] == "off"
    assert not _alive(start["pid"])
    await engine.start()
    await _until(lambda: engine.status()["state"] == "ready")
    await engine.stop()


async def test_the_engine_reads_secrets_for_the_clis_that_skynet_starts(noted: Noted) -> None:
    """A thread waits for an engine that starts. An engine that is off gives no value and no old one."""
    good, locked = ({"provider": "work", "reference": f"op://Work/{name}/key"} for name in ("api", "locked"))
    engine = T3Engine()
    with pytest.raises(OSError, match="off"):
        await asyncio.to_thread(engine.read_secrets, [good], False)
    await engine.start()
    assert engine.status()["state"] == "starting"
    assert await asyncio.to_thread(engine.read_secrets, [good, locked], False) == ["made-up-7731", None]
    with pytest.raises(cli_secrets.UnreadableSecretError, match="LOCKED"):
        await asyncio.to_thread(cli_secrets.read, {"GOOD": good, "LOCKED": locked})
    assert cli_secrets.known({"GOOD": good, "LOCKED": locked}) == {"GOOD": "made-up-7731"}
    (asked, *_) = [json.loads(one["body"]) for one in noted("requests") if one["path"] == "/v1/secretSources/read"]
    assert asked == [[good, locked], {"fresh": False}]
    await engine.stop()
    assert cli_secrets.known({"GOOD": good}) == {}
    with pytest.raises(cli_secrets.UnreadableSecretError):
        await asyncio.to_thread(cli_secrets.read, {"GOOD": good})
    with pytest.raises(OSError, match="no answer"):
        await asyncio.to_thread(engine.read_secrets, [good], False)


async def test_each_start_gets_the_tool_servers_of_now(noted: Noted) -> None:
    """T3 continues a cut turn by itself, so the addresses go in the first line."""
    engine = T3Engine()
    asked: list[int] = []

    async def tool_servers() -> dict[str, dict[str, int]]:
        """Return another value for each start."""
        asked.append(len(asked))
        return {"toolServers": {"c1": asked[-1]}}

    engine.tool_servers = tool_servers
    await engine.start()
    await _until(lambda: engine.status()["state"] == "ready")
    os.kill(noted("starts")[0]["pid"], signal.SIGKILL)
    await _until(lambda: len(noted("starts")) == 2 and engine.status()["state"] == "ready")
    assert [start["settings"]["toolServers"] for start in noted("starts")] == [{"c1": 0}, {"c1": 1}]
    await engine.stop()


async def test_a_lost_engine_comes_back_with_a_new_token(noted: Noted) -> None:
    """After a crash the state is clear, and a new process with a new token takes over."""
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] == "ready")
    os.kill(noted("starts")[0]["pid"], signal.SIGKILL)
    await _until(lambda: engine.status()["state"] == "starting")
    assert engine.status()["message"]
    with pytest.raises(T3DisconnectedError):
        engine.client()
    await _until(lambda: engine.status()["state"] == "ready")
    first, second = noted("starts")
    assert first["settings"]["token"] != second["settings"]["token"]
    await engine.stop()


async def test_each_start_gives_the_engine_the_accounts_once(noted: Noted, monkeypatch: pytest.MonkeyPatch) -> None:
    """A restarted engine is a new one, so it gets the accounts again."""
    synced: list[T3Client] = []

    async def sync(client: T3Client) -> None:
        """Note the client.

        Args:
            client: The client of the engine.
        """
        synced.append(client)

    monkeypatch.setattr(accounts, "sync", sync)
    engine = T3Engine()
    await engine.start()
    await _until(lambda: len(synced) == 1)
    assert synced == [engine.client()]
    os.kill(noted("starts")[0]["pid"], signal.SIGKILL)
    await _until(lambda: len(synced) == 2)
    assert synced[1] is engine.client()
    await asyncio.sleep(0.1)
    assert len(synced) == len(noted("starts")) == 2
    await engine.stop()


async def test_a_failed_account_sync_leaves_the_engine_ready(
    noted: Noted, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The log tells the kind of the error, but not its text, which can name an account."""

    async def sync(_client: T3Client) -> None:
        """Fail.

        Args:
            _client: The client of the engine.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("someone's account")

    monkeypatch.setattr(accounts, "sync", sync)
    switched, listed = AsyncMock(), AsyncMock()
    monkeypatch.setattr(keep_awake, "sync", switched)
    monkeypatch.setattr(model_lists, "sync", listed)
    engine = T3Engine()
    await engine.start()
    await _until(lambda: "did not get the accounts: RuntimeError" in caplog.text)
    assert "someone" not in caplog.text
    await _until(lambda: switched.await_count == listed.await_count == 1)
    assert engine.status() == {"state": "ready", "message": None}
    assert await engine.client().call("threads", "get", "c1")
    assert len(noted("starts")) == 1
    await engine.stop()


async def test_a_stop_during_the_account_sync_ends_it(noted: Noted, monkeypatch: pytest.MonkeyPatch) -> None:
    """A sync that hangs does not hold back the stop."""
    states: list[str] = []

    async def sync(_client: T3Client) -> None:
        """Wait without an end.

        Args:
            _client: The client of the engine.
        """
        states.append("started")
        try:
            await asyncio.Event().wait()
        finally:
            states.append("ended")

    monkeypatch.setattr(accounts, "sync", sync)
    engine = T3Engine()
    await engine.start()
    await _until(lambda: states == ["started"])
    await engine.stop()
    assert states == ["started", "ended"]
    assert not _alive(noted("starts")[0]["pid"])


@pytest.mark.parametrize("code", [76, 77, 78])
async def test_a_fatal_exit_code_does_not_start_again(engine_data: Path, noted: Noted, code: int) -> None:
    """Another start would end the same way, so the engine stays failed and says why."""
    (engine_data / "exit-code").write_text(str(code))
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] == "failed")
    await asyncio.sleep(0.2)
    assert len(noted("starts")) == 1
    with pytest.raises(T3DisconnectedError) as refused:
        engine.client()
    assert refused.value.reason == "failed"
    assert refused.value.message == engine.status()["message"]
    await engine.stop()


@pytest.mark.skipif(IS_WINDOWS, reason="Windows cannot find the processes of an ended parent")
@pytest.mark.parametrize(("sleep", "seconds"), [("0.3", 5.0), ("30", 0.2)])
async def test_the_server_of_a_lost_engine_is_gone_before_the_next_start(sleep: str, seconds: float) -> None:
    """A chat server that outlives its engine ends by itself, or is killed after the wait."""
    process = await asyncio.create_subprocess_exec(
        "/bin/sh", "-c", f"sleep {sleep} >/dev/null & echo $!", stdout=asyncio.subprocess.PIPE, **new_group_kwargs()
    )
    assert process.stdout is not None
    server = int(await process.stdout.readline())
    await process.wait()
    assert _alive(server)
    await _end_leftovers(process, seconds)
    await _until(lambda: not _alive(server))


async def test_another_exit_code_starts_again(engine_data: Path, noted: Noted) -> None:
    """A start that fails for another reason gets a new try, and the retry can work."""
    (engine_data / "exit-code").write_text("1")
    engine = T3Engine()
    await engine.start()
    await _until(lambda: len(noted("starts")) >= 2)
    (engine_data / "exit-code").unlink()
    await _until(lambda: engine.status()["state"] == "ready")
    await engine.stop()


async def test_a_stop_during_the_start_leaves_no_process(noted: Noted) -> None:
    """A stop before the ready line also ends the process."""
    engine = T3Engine()
    await engine.start()
    await _until(lambda: bool(noted("starts")))
    await engine.stop()
    assert not _alive(noted("starts")[0]["pid"])


@pytest.mark.parametrize("missing", ["engine_node", "engine_entry", "engine_t3_entry", "engine_data_dir"])
async def test_a_missing_path_turns_the_engine_off(
    engine_data: Path, noted: Noted, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """The backend still starts, and the state names what is missing."""
    monkeypatch.setattr(settings, missing, "")
    engine = T3Engine()
    await engine.start()
    assert engine.status()["state"] == "off"
    assert missing.upper() in str(engine.status()["message"])
    assert not noted("starts")
    await engine.stop()


@pytest.mark.parametrize("line", [b"[]\n", b"{}\n", b"null\n", b'{"port": null}\n', b"no json\n"])
def test_a_wrong_first_line_is_a_failed_start(line: bytes) -> None:
    """The supervisor starts the engine again after a ``ValueError``; another error would end it."""
    with pytest.raises(ValueError):
        _ready_port(line)


def test_the_ready_line_names_the_port() -> None:
    """The port comes from the ready line."""
    assert _ready_port(b'{"event": "ready", "port": 4312}\n') == 4312


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_the_engine_runs_in_the_linux_system(
    noted: Noted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine starts from the Linux files, keeps its data there, and nothing starts on Windows."""
    home = turn_on(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    # A missing Windows engine must not stop the one in WSL.
    monkeypatch.setattr(settings, "engine_node", "")
    # The relay settings go to each engine, so this test has none of them.
    monkeypatch.setattr(settings, "t3_connect_relay_url", "")
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] == "ready")
    await engine.stop()
    data, root = home / ".skynet" / "engine", tmp_path / "runtime"
    (start,) = [json.loads(line) for line in (data / "starts").read_text().splitlines()]
    sent = start["settings"]
    assert sent["inheritEnv"] is True
    assert "browserFile" not in sent
    assert "powerFile" not in sent
    assert "web" not in sent
    assert sent["t3"]["entry"] == f"{root}/t3/dist/bin.mjs"
    assert sent["t3"]["nodePath"] == f"{root}/node"
    # A variable of Windows means nothing in Linux.
    assert sent["t3"]["env"] == {}
    (call,) = [line for line in (tmp_path / "calls").read_text().splitlines() if "engine.mjs" in line]
    assert call.startswith("-d Ubuntu --cd ~ --exec env -u SHELL PATH=")
    assert sent["token"] not in call
    assert noted("starts") == []


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_an_engine_that_never_starts_in_wsl_goes_back_to_windows(
    tmp_path: Path, engine_data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the last start, the desktop app finds the file that makes it start again on Windows."""
    turn_on(monkeypatch, tmp_path)
    (tmp_path / "broken").touch()
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(engine_mod, "_WSL_STARTS", 2)
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] == "failed")
    await engine.stop()
    assert len((tmp_path / "calls").read_text().splitlines()) == 2
    assert json.loads((tmp_path / "wsl-engine-failed.json").read_text()) == {"distro": "Ubuntu"}


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_a_policy_that_comes_later_stops_the_next_start_in_wsl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine in WSL cannot read a Windows policy, so after its end it does not start there again."""
    home = turn_on(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] == "ready")
    (tmp_path / "policy.json").touch()
    starts = home / ".skynet" / "engine" / "starts"
    os.kill(json.loads(starts.read_text())["pid"], signal.SIGKILL)
    await _until(lambda: engine.status()["state"] == "failed")
    await engine.stop()
    assert len(starts.read_text().splitlines()) == 1
    assert json.loads((tmp_path / "wsl-engine-failed.json").read_text()) == {"distro": "Ubuntu"}


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_an_engine_that_windows_does_not_reach_goes_back_to_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Without localhost forwarding the engine writes its ready line in Linux, but no call arrives."""
    turn_on(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(engine_mod, "_WSL_STARTS", 1)
    monkeypatch.setattr(engine_mod, "_REACH_SECONDS", 0.1)
    # Nothing listens at port 1.
    monkeypatch.setattr(engine_mod, "_ready_port", lambda _line: 1)
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] in ("failed", "ready"))
    assert engine.status()["state"] == "failed"
    with pytest.raises(T3DisconnectedError):
        engine.client()
    await engine.stop()
    assert "localhostForwarding in .wslconfig" in caplog.text
    assert json.loads((tmp_path / "wsl-engine-failed.json").read_text()) == {"distro": "Ubuntu"}


@pytest.mark.skipif(IS_WINDOWS, reason="The fake wsl.exe is a shell script")
async def test_an_engine_that_refuses_its_linux_data_goes_back_to_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another start in the Linux system gives the same result, so the app returns to Windows at once."""
    home = turn_on(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    (home / ".skynet" / "engine" / "exit-code").write_text("78")
    engine = T3Engine()
    await engine.start()
    await _until(lambda: engine.status()["state"] == "failed")
    await engine.stop()
    assert json.loads((tmp_path / "wsl-engine-failed.json").read_text()) == {"distro": "Ubuntu"}
