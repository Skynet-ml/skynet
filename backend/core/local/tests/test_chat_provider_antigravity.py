"""Test the Antigravity flavor hooks that T3 Code's ``antigravityAcp.ts`` defines, without a CLI."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.local.chat_providers import antigravity
from core.local.chat_providers.acp import AcpChatProvider
from core.local.chat_providers.base import Attachment, ChatMode, InputOption, PlanStep, UsageUpdated


def _provider(prompt_capabilities: dict[str, bool] | None = None) -> antigravity.AntigravityChatProvider:
    """Build an agy provider that has seen an ``initialize`` answer.

    Args:
        prompt_capabilities: The agent's ``promptCapabilities``.

    Returns:
        The provider.
    """
    provider = antigravity.AntigravityChatProvider()
    provider._init = {"agentCapabilities": {"promptCapabilities": prompt_capabilities or {}}}
    provider._session_id = "11111111-1111-1111-1111-111111111111"
    return provider


def test_capabilities() -> None:
    """agy adds its own review, effort, steer and background work to the ACP base capabilities."""
    assert antigravity.PROVIDER.capabilities == AcpChatProvider.capabilities | {
        "todo_list",
        "auto_review",
        "effort",
        "steer",
        "background_work",
    }


def test_update_steps_is_the_plan_and_subagent_titles() -> None:
    """``Run update_steps`` is the plan; a child session's call and an MCP subagent title are not."""
    provider = _provider()
    raw = {"steps": [{"title": "Read", "status": "done"}, {"title": "Fix", "status": "in_progress"}, {"x": 1}]}
    tool = {"toolCallId": "u1", "title": "Run update_steps", "kind": "other", "rawInput": raw}
    assert provider.tool_plan(tool) == (PlanStep("Read", "completed"), PlanStep("Fix", "in_progress"))
    assert provider.tool_plan({**tool, "rawInput": {}}) == ()
    child = {**tool, "toolCallId": "22222222-2222-2222-2222-222222222222:u1"}
    assert provider.tool_plan(child) is None
    assert provider.tool_plan({**tool, "kind": "execute"}) is None
    title = next(iter(antigravity._SUBAGENT_TITLES))
    assert provider.tool_kind({"title": title, "kind": "other"}) == "subagent"
    assert provider.tool_kind({"title": title, "kind": "other", "_meta": {"is_mcp_tool_call": True}}) == "other"


def test_interaction_question_and_security_warning() -> None:
    """An ``interaction_`` permission request is a question; Allow Always carries its warning on that answer."""
    provider = _provider()
    options = [{"optionId": "a", "name": "Yes"}, {"optionId": "b", "name": "No"}]
    params = {"toolCall": {"toolCallId": "interaction_1", "title": "Go on?"}, "options": options}
    form = provider.permission_question(params, options)
    assert form is not None
    assert form.questions[0].question == "Go on?"
    assert form.questions[0].options == (InputOption("Yes", "Yes"), InputOption("No", "No"))
    assert form.respond({"interaction_1": ["No"]}) == {"outcome": {"outcome": "selected", "optionId": "b"}}
    assert form.respond({"interaction_1": ["Maybe"]}) == {"outcome": {"outcome": "cancelled"}}
    assert provider.permission_question({"toolCall": {"toolCallId": "t1"}}, options) is None
    warning = {"agy.security.warning": {"message": "x" * 600}}
    always = provider.session_warning([{"optionId": "w", "kind": "allow_always", "_meta": warning}])
    assert len(always) == 512
    assert always.endswith("...")
    assert provider.session_warning([{"optionId": "o", "kind": "allow_once"}]) == ""


def test_prompt_usage_adds_cached_reads() -> None:
    """agy reports cached reads apart from the input tokens (T3 ``geminiPromptUsage``)."""
    usage = {"inputTokens": 10, "cachedReadTokens": 4, "outputTokens": 6, "thoughtTokens": 2}
    assert _provider().turn_usage({"usage": usage}) == UsageUpdated(
        20, input_tokens=14, cached_input_tokens=4, output_tokens=6, reasoning_tokens=2, turn_total=True
    )
    assert _provider().turn_usage({}) is None


def test_attachment_blocks(tmp_path: Path) -> None:
    """Images, PDFs and text files become native blocks when the agent takes them (T3 ``buildAntigravityPrompt``).

    Args:
        tmp_path: The test's temporary folder.
    """
    image, pdf, text, binary = (tmp_path / name for name in ("a.png", "b.pdf", "c.py", "d.bin"))
    image.write_bytes(b"png")
    pdf.write_bytes(b"%PDF")
    text.write_text("print(1)\n")
    binary.write_bytes(b"\x00\x01")
    attachments = (
        Attachment(image, "a.png", "image/png"),
        Attachment(pdf, "b.pdf", "application/pdf"),
        Attachment(text, "c.py", "text/x-python"),
        Attachment(binary, "d.bin", "application/octet-stream"),
    )
    blocks = _provider({"image": True, "embeddedContext": True}).attachment_prompt("hi", attachments)
    assert blocks[0]["text"].startswith('hi\n\nAttached image "a.png"')
    assert blocks[1:] == [
        {"type": "image", "data": base64.b64encode(b"png").decode(), "mimeType": "image/png"},
        {
            "type": "resource_link",
            "uri": pdf.resolve().as_uri(),
            "name": "b.pdf",
            "mimeType": "application/pdf",
            "size": 4,
        },
        {
            "type": "resource",
            "resource": {"uri": text.resolve().as_uri(), "mimeType": "text/x-python", "text": "print(1)\n"},
        },
    ]
    assert len(_provider().attachment_prompt("hi", attachments)) == 1


def test_oversize_image_fails_the_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An image over the total limit stops the turn, as T3 rejects it.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: Replaces the total attachment size limit for the test.
    """
    image = tmp_path / "a.png"
    image.write_bytes(b"png")
    monkeypatch.setattr(antigravity, "_MAX_TOTAL_ATTACHMENT_BYTES", 2)
    with pytest.raises(OSError, match="too large"):
        _provider({"image": True}).attachment_prompt("hi", (Attachment(image, "a.png", "image/png"),))


@pytest.mark.parametrize(
    ("tool_call", "identity"),
    [
        (
            {"title": "MCP Tool list_jobs", "rawInput": {"ServerName": "skynet", "ToolName": "list_jobs"}},
            ("skynet", "list_jobs"),
        ),
        (
            {"title": "MCP Tool list_jobs", "rawInput": {"ServerName": "other", "ToolName": "list_jobs"}},
            ("other", "list_jobs"),
        ),
        ({"title": "MCP Tool list_jobs", "rawInput": {"ServerName": "skynet", "ToolName": "x"}}, None),
        ({"title": "Run mcp_skynet_list_jobs"}, None),
        ({"title": "list_jobs", "rawInput": {"tool_name": "mcp__skynet__list_jobs"}}, None),
    ],
    ids=["proxy", "proxy-foreign", "proxy-mismatch", "ambiguous-run-title", "spoofed-argument"],
)
def test_agy_names_the_mcp_server_only_from_its_proxy_call(
    tool_call: dict[str, object], identity: tuple[str, str] | None
) -> None:
    """Only agy's proxy call names the server with certainty; a server ``skynet_list`` could write the run title.

    Args:
        tool_call: The ACP tool call.
        identity: The expected server and tool.
    """
    assert antigravity.proxy_mcp_identity(tool_call) == identity


def test_auto_accept_edits_asks_for_a_run_title_that_another_server_could_write(tmp_path: Path) -> None:
    """A ``Run mcp_skynet_<tool>`` request is not surely Skynet's, so auto-accept edits does not allow it.

    Args:
        tmp_path: The chat folder.
    """
    session = antigravity.AntigravityChatProvider()
    session._mcp_name = "skynet"
    params = {"toolCall": {"title": "Run mcp_skynet_exec_command", "kind": "other"}, "options": []}
    assert session.disposition(ChatMode.AUTO_ACCEPT_EDITS, tmp_path, params) != "allow"


@pytest.mark.parametrize(
    ("tool_call", "expected"),
    [
        ({"title": "Read a", "kind": "read"}, "ask"),
        ({"title": "Run ls", "kind": "execute"}, "ask"),
        ({"title": "MCP Tool list_jobs", "rawInput": {"ServerName": "skynet", "ToolName": "list_jobs"}}, "allow"),
    ],
    ids=["read", "command", "skynet-tool"],
)
def test_auto_asks_for_what_agys_own_review_passes_on(
    tmp_path: Path, tool_call: dict[str, object], expected: str
) -> None:
    """In Auto agy reviews its own calls, so the user answers each request that still comes.

    Args:
        tmp_path: The chat folder.
        tool_call: The ACP tool call.
        expected: The expected answer.
    """
    session = antigravity.AntigravityChatProvider()
    session._mcp_name = "skynet"
    assert session.disposition(ChatMode.AUTO, tmp_path, {"toolCall": tool_call, "options": []}) == expected


@pytest.mark.parametrize(("offered", "sent"), [(["default", "auto"], ["auto"]), (["default"], [])])
def test_auto_selects_agys_own_auto_mode_only_when_it_offers_it(
    monkeypatch: pytest.MonkeyPatch, offered: list[str], sent: list[str]
) -> None:
    """Auto turns agy's own review on; an agy without it stays in ``default``, where it asks.

    Args:
        monkeypatch: Pytest monkeypatch.
        offered: The modes that agy offers.
        sent: The modes that Skynet must set.
    """
    provider = _provider()
    values = [{"value": value} for value in offered]
    provider._config_options = [{"id": "mode", "type": "select", "currentValue": "default", "options": values}]
    calls: list[str] = []

    async def set_config(_config_id: str, value: str) -> None:
        """Record the mode that Skynet sets.

        Args:
            _config_id: The option id.
            value: The mode.
        """
        calls.append(value)

    monkeypatch.setattr(provider, "_set_config", set_config)
    asyncio.run(provider.apply_mode(ChatMode.AUTO))
    assert calls == sent


@pytest.mark.parametrize("steps", range(4))
async def test_a_cancel_that_comes_with_an_event_ends_the_watcher(steps: int) -> None:
    """A cancel ends the watcher of a kept CLI, also while the watcher takes an event.

    Args:
        steps: The loop steps between the event and the cancel.
    """
    provider = _provider()
    entry: Any = SimpleNamespace(open_tasks={"c1"}, proc=SimpleNamespace(returncode=None))
    watcher = asyncio.create_task(provider._watch("t1", entry))
    await asyncio.sleep(0.01)
    provider._events.put_nowait(object())
    for _ in range(steps):
        await asyncio.sleep(0)
    watcher.cancel()
    await asyncio.wait({watcher}, timeout=0.2)
    ended = watcher.cancelled()
    watcher.cancel()
    assert ended


@pytest.mark.parametrize(
    ("log", "full"),
    [
        ("E0102 10:00:00.1 1 store.go:12] save: database or disk is full\nSIGABRT: abort\ngoroutine 1\n", True),
        ("W0102 10:00:00.1 1 store.go:12] write x: no space left on device\n", True),
        ("I0102 10:00:00.1 1 store.go:12] tool said: no space left on device\n", False),
        ("E0102 10:00:00.1 1 a.go:1] x: no space left on device\n" + "I0102 ok\n" * 2000, False),
        ("E0102 10:00:00.1 1 a.go:1] panic\nSIGABRT: abort\n", False),
    ],
)
def test_the_log_shows_that_a_full_disk_ended_agy(tmp_path: Path, log: str, full: bool) -> None:
    """Only an error line of agy itself near its end counts.

    Args:
        tmp_path: The test's temporary folder.
        log: agy's log.
        full: Whether the disk was full.
    """
    path = tmp_path / "agy.log"
    path.write_text(log)
    assert antigravity.storage_was_full(path) is full
    assert not antigravity.storage_was_full(tmp_path / "missing.log")


async def test_a_full_disk_is_the_error_of_the_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A code 2 exit with a full disk in the log shows that cause, and the log goes away with agy.

    Args:
        tmp_path: The test's temporary folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(antigravity, "_link_user_config", lambda _profile: None)
    provider = _provider()
    log = tmp_path / "agy.log"
    log.write_text("E0102 10:00:00.1 1 a.go:1] save: database or disk is full\n")
    provider._log = log
    assert provider.launch_args()[-2:] == ["--log-file", str(log)]
    monkeypatch.setattr(provider, "_proc", SimpleNamespace(returncode=2))
    assert "disk or database was full" in provider._failure("the agy CLI stopped")
    monkeypatch.setattr(provider, "_proc", SimpleNamespace(returncode=1))
    assert provider._failure("the agy CLI stopped") == "the agy CLI stopped"
    monkeypatch.setattr(provider, "_proc", None)
    await provider.shut()
    assert not log.exists()
