"""What a chat shows after the engine stopped during its turn: the real engine with its fake CLI, started two times."""

import asyncio
import json
import os
import signal
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from core.local.t3.client import T3Client
from core.local.t3.tests.test_turns_real import ADAPTER, MODEL, NODE, OPTIONS, _env, _in_sandbox, _project

KILLED = "Cancelled because the server restarted before the provider work completed."
STOPPED = "Cancelled because the server shut down before the provider work completed."
RESUMED = "T3 Code restarted and resumed this turn"
CHATS = {"text": "[[say:half an answer]][[sleep:25000]][[say: end]]", "none": "[[sleep:25000]][[say:late]]"}

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not NODE.exists(), reason="the engine's source and its Node are not here"),
]


async def _options() -> dict:
    """Make the options of an engine with its own data folder.

    Returns:
        The options.
    """
    process = await asyncio.create_subprocess_exec(
        str(NODE),
        "--input-type=module",
        "-e",
        OPTIONS,
        cwd=ADAPTER,
        stdout=asyncio.subprocess.PIPE,
        env=_env(),
    )
    out, _ = await asyncio.wait_for(process.communicate(), 60)
    return json.loads(out)


@asynccontextmanager
async def _engine(t3: dict, *, end: str = "stop"):
    """Run the engine for the block.

    Args:
        t3: Its options.
        end: How the block ends: ``stop``, ``kill`` (all its processes), or ``kill_main`` (T3's server is a child process
            that sees the end of the main process and stops by itself).

    Yields:
        A client.
    """
    token = uuid.uuid4().hex
    process = await asyncio.create_subprocess_exec(
        str(NODE),
        str(ADAPTER / "src/main.ts"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_env(),
        start_new_session=True,
    )
    assert process.stdin is not None
    assert process.stdout is not None
    try:
        process.stdin.write(json.dumps({"token": token, "t3": t3}).encode() + b"\n")
        await process.stdin.drain()
        ready = json.loads(await asyncio.wait_for(process.stdout.readline(), 60))
        async with T3Client(f"http://127.0.0.1:{ready['port']}", token) as client:
            yield client
        if end != "stop":
            (os.killpg if end == "kill" else os.kill)(process.pid, signal.SIGKILL)
            await process.wait()
    finally:
        if process.returncode is None:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 30)
            except TimeoutError:
                os.killpg(process.pid, signal.SIGKILL)


def _remove_account(base: str) -> None:
    """Remove the chat's account from the engine's settings.

    Args:
        base: The engine's data folder.
    """
    file = Path(base) / "userdata/settings.json"
    saved = json.loads(file.read_text())
    del saved["providerInstances"][MODEL["account"]]
    file.write_text(json.dumps(saved))


async def _until(client: T3Client, chat: str, ready) -> dict:
    """Read a chat until it is as expected.

    Args:
        client: The engine.
        chat: The chat's id.
        ready: Tells whether the snapshot is the expected one.

    Returns:
        The snapshot.
    """
    for _ in range(240):
        snapshot = await client.call("threads", "get", chat)
        if ready(snapshot):
            return snapshot
        await asyncio.sleep(0.25)
    raise AssertionError(f"The chat {chat} stayed as it was: {snapshot}")


def _said(snapshot: dict) -> bool:
    """Tell whether the answer began.

    Args:
        snapshot: The chat.

    Returns:
        The answer.
    """
    return any(each["event"] == "message_patch" for message in snapshot["messages"] for each in message["frames"])


def _answers(snapshot: dict) -> list[tuple[list[str], bool]]:
    """Read the answers of a chat.

    Args:
        snapshot: The chat.

    Returns:
        For each answer, its notices and whether its turn ended.
    """
    return [
        (
            [each["data"]["message"] for each in message["frames"] if each["event"] == "provider_notice"],
            any(each["event"] == "turn_end" for each in message["frames"]),
        )
        for message in snapshot["messages"]
        if message["role"] == "assistant"
    ]


@pytest.mark.parametrize(
    ("end", "account_removed", "expected"),
    [
        ("kill", False, [([KILLED], True), ([RESUMED], True)]),
        ("kill_main", False, [([STOPPED], True), ([RESUMED], True)]),
        ("stop", False, [([STOPPED], True), ([RESUMED], True)]),
        ("kill", True, [([KILLED], True)]),
    ],
    ids=["killed", "main_killed", "clean_stop", "account_removed"],
)
async def test_a_cut_turn_ends_with_one_line_and_goes_on_at_most_once(
    end: str, account_removed: bool, expected: list[tuple[list[str], bool]]
) -> None:
    """The engine ends the cut turn and says it, and starts it again only when the account is still there."""
    if _in_sandbox():
        pytest.skip("This process is in a sandbox.")
    t3 = await _options()
    project = _project(t3["baseDir"])
    async with _engine(t3, end=end) as client:
        for chat, text in CHATS.items():
            await client.call(
                "threads",
                "create",
                {"id": chat, "folder": project, "title": chat, "model": MODEL, "permissionMode": "full-access"},
            )
            await client.call("turns", "send", chat, {"messageId": f"{chat}-1", "text": text})
        await _until(client, "none", lambda each: each["chat"]["status"] == "running")
        await _until(client, "text", _said)
    if account_removed:
        _remove_account(t3["baseDir"])
    async with _engine(t3) as client:
        for chat in CHATS:
            await _until(
                client,
                chat,
                lambda each: each["activeTurnId"] is None and len(_answers(each)) == len(expected),
            )
        # A second continuation would come in this time.
        await asyncio.sleep(5)
        for chat in CHATS:
            snapshot = await client.call("threads", "get", chat)
            assert (snapshot["chat"]["status"], snapshot["activeTurnId"], snapshot["queued"]) == ("idle", None, [])
            assert _answers(snapshot) == expected
