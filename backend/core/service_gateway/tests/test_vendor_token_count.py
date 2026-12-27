"""Tests for the exact count of each context part at the vendor that served the chat (SKY-1333)."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncGenerator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import dspy
import httpx
import pytest
from anyio import to_thread
from dspy.signatures import make_signature
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, select, update
from sqlalchemy.orm import Session

from core.api.routers import generalist_agent as agent_route
from core.api.routers.late_subagents import AUTHOR_KEY, author_mark
from core.api.tests.test_chat_share_router import _ALICE, _BOB, _agent_client, _chat, _client, _MemStore
from core.billing import data_policy
from core.config import settings
from core.local.managed_models import HOSTED_INFERENCE_KEY
from core.models import ModelConfig
from core.service_gateway.agents import generalist, vendor_count_store, vendor_token_count
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.generalist import WizardState
from core.service_gateway.agents.vendor_token_count import CountMismatchError, PromptBlock, UncountableRequestError
from core.service_gateway.language_models import MeteredLM, install_openrouter_provider_patch
from core.service_gateway.tests.test_pi_react import _ScriptedLM, _Session
from core.storage.models import (
    AgentMessageModel,
    Base,
    ModelPrivacyPreferenceModel,
    VendorCountLimitModel,
    VendorCountModel,
)

_SECRET = "count-key-for-tests"
_CHAT_TEXT = "please read the private report"
_LISTING = "# Skills\n\n- review: reads a diff\n    and reports"
_PICKED = "Use this skill now:\n\n```\nstep one\n```"
_BASE, _TOOLS = 7, 40
_VENDORS = {
    "claude-sonnet-5.5": ("anthropic", "Anthropic", "anthropic_count_api_key"),
    "gpt-5.5": ("openai", "OpenAI", "openai_count_api_key"),
    "gemini-3-pro": ("google", "Google AI Studio", "gemini_count_api_key"),
    "muse-spark-1.3": ("meta", "Meta", "meta_count_api_key"),
    "grok-4.7": ("x-ai", "xAI", "xai_count_api_key"),
}


def _tool(name: str) -> dict[str, Any]:
    """Build a tool schema.

    Args:
        name: The tool name.

    Returns:
        The LiteLLM ``tools`` item.
    """
    parameters = {"type": "object", "properties": {"q": {"type": "string"}}}
    return {"type": "function", "function": {"name": name, "description": f"The {name} tool", "parameters": parameters}}


_TOOL_SPECS = [_tool("read_file"), _tool("linear_search")]
_MESSAGES = [
    {"role": "user", "content": [{"type": "text", "text": _CHAT_TEXT}]},
    {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"q":"a"}'}}],
    },
    {"role": "tool", "tool_call_id": "c1", "content": "report text"},
]


def _fake_count(body: dict[str, Any]) -> int:
    """Count a request as a vendor would: a base, the system text, the tools and the messages.

    Args:
        body: The request of any vendor.

    Returns:
        The tokens.
    """
    if "text" in body:
        return len(body["text"])
    request = body.get("generateContentRequest", body)
    system = request.get("system") or request.get("instructions") or ""
    if "systemInstruction" in request:
        system = request["systemInstruction"]["parts"][0]["text"]
    tools = request.get("tools", [])
    if tools and "functionDeclarations" in tools[0]:
        tools = tools[0]["functionDeclarations"]
    messages = request.get("messages") or request.get("input") or request.get("contents")
    return (
        _BASE + len(system) + (_TOOLS if tools else 0) + sum(len(t["name"]) for t in tools) + len(json.dumps(messages))
    )


class _Server:
    """A fake of the count endpoints.

    Attributes:
        requests: The path, headers and body of each request.
        status: The status of each answer.
        release: Unset, each request waits.
        waiting: Set when a request came in.
        headers: The extra headers of each answer.
        refused: A request with this text gets status 500.
        engine: The database of the saved counts and the limiter.
    """

    def __init__(self, engine: Engine) -> None:
        """Start with no requests, and answer at once.

        Args:
            engine: The database of the saved counts and the limiter.
        """
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []
        self.status = 200
        self.release = threading.Event()
        self.release.set()
        self.waiting = threading.Event()
        self.headers: dict[str, str] = {}
        self.refused: str | None = None
        self.engine = engine


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Server]:
    """Run the fake endpoints, set the keys, and let the user's policy allow the count.

    Args:
        monkeypatch: Points the module at the fake.
        tmp_path: Holds the database.

    Yields:
        The fake.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'counts.db'}")
    Base.metadata.create_all(
        engine, tables=[Base.metadata.tables[name] for name in ("vendor_count_cache", "vendor_count_limits")]
    )
    monkeypatch.setattr(vendor_count_store, "_engine", engine)
    fake = _Server(engine)

    class Handler(BaseHTTPRequestHandler):
        """Answers the count requests."""

        def log_message(self, format: str, *args: Any) -> None:
            """Write no log.

            Args:
                format: Ignored.
                *args: Ignored.
            """

        def do_POST(self) -> None:
            """Record the request and send its count."""
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            headers = {name.lower(): value for name, value in self.headers.items()}
            fake.requests.append((self.path, headers, body))
            fake.waiting.set()
            fake.release.wait(10)
            count = _fake_count(body)
            field = "totalTokens" if "generateContentRequest" in body else "input_tokens"
            answer = json.dumps({"token_ids": [{"token_id": 1}] * count} if "text" in body else {field: count})
            try:
                refused = fake.refused is not None and fake.refused in json.dumps(body)
                self.send_response(500 if refused else fake.status)
                for name, value in fake.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(answer.encode())
            except OSError:
                return  # The client gave up.

    # The parts are counted at the same time, and the default queue of five refuses the sixth.
    monkeypatch.setattr(ThreadingHTTPServer, "request_queue_size", 32)
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http.daemon_threads = True
    threading.Thread(target=http.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{http.server_port}"
    monkeypatch.setattr(vendor_token_count, "ANTHROPIC_URL", f"{url}/anthropic")
    for maker in ("openai", "meta"):
        vendor = vendor_token_count._VENDORS[maker]
        count = partial(vendor_token_count._count_responses, f"{url}/{maker}")
        monkeypatch.setitem(vendor_token_count._VENDORS, maker, vendor._replace(count=count))
    monkeypatch.setattr(vendor_token_count, "XAI_URL", f"{url}/x-ai")
    monkeypatch.setattr(vendor_token_count, "GEMINI_URL", url + "/gemini/{model}")
    for _, _, setting in _VENDORS.values():
        monkeypatch.setattr(settings, setting, SecretStr(_SECRET))
    monkeypatch.setattr(vendor_token_count, "data_policy_for", lambda _name: "allow")
    yield fake
    fake.release.set()
    http.shutdown()
    http.server_close()
    engine.dispose()


def _system() -> str:
    """Render a system prompt as DSPy does, with the skill texts among the other instructions.

    Returns:
        The system message.
    """
    signature = make_signature("question -> answer", f"Be helpful.\n\n{_LISTING}\n\nMiddle.\n\n{_PICKED}\n\nEnd.")
    system = dspy.ChatAdapter().format(signature, demos=[], inputs={"question": "q"})[0]["content"]
    assert _LISTING not in system
    return system


def _call(name: str = "claude-sonnet-5.5", messages: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Build the recorded first call of a turn, with the input tokens that the fake vendor would report.

    Args:
        name: The model's name.
        messages: The chat messages, or ``None`` for a turn with a tool call.

    Returns:
        The call.
    """
    return {
        "messages": [{"role": "system", "content": _system()}, *(messages or _MESSAGES)],
        "tools": _TOOL_SPECS,
        "provider": _VENDORS[name][1],
        "usage": {"prompt_tokens": 5_000, "completion_tokens": 3},
        "cost": None,
    }


def _options(name: str = "claude-sonnet-5.5", **changes: Any) -> dict[str, Any]:
    """Build the arguments of a report.

    Args:
        name: The model's name.
        **changes: The arguments to replace.

    Returns:
        The arguments.
    """
    return {
        "previous": None,
        "model": f"litellm_proxy/{_VENDORS[name][0]}/{name}",
        "connector_names": {"linear_search"},
        "skill_names": ["review"],
        "skill_texts": [_LISTING, _PICKED],
        "window": None,
        "max_output": None,
        **changes,
    }


async def _report(call: dict[str, Any], **options: Any) -> tuple[dict[str, int], dict[str, Any], int]:
    """Report a turn that may be counted exactly.

    Args:
        call: The turn's one call.
        **options: The arguments of the report.

    Returns:
        The rows, the stored state and the total.
    """
    events: list[dict[str, Any]] = []
    report: dict[str, Any] = {"sole_author": lambda: "ann", **options}
    # One worker: its end is also the end of the writes that the report does not wait for.
    with ThreadPoolExecutor(1) as pool:
        asyncio.get_running_loop().set_default_executor(pool)
        await generalist._report_context_usage([call], emit=events.append, todo_counts={}, **report)
    usage, state = (event["data"] for event in events)
    return {row["id"]: row["tokens"] for row in usage["rows"]}, state, usage["used_tokens"]


def _local(call: dict[str, Any], **options: Any) -> dict[str, int]:
    """Split a call with the local tokenizer only.

    Args:
        call: The call.
        **options: The arguments of the split.

    Returns:
        The rows.
    """
    vendor_only = ("blocks", "shared_connector_names")
    report = generalist.turn_context_usage([call], **{k: v for k, v in options.items() if k not in vendor_only})
    assert report is not None
    return {row["id"]: row["tokens"] for row in report[0]["rows"]}


def _full_count(server: _Server) -> int:
    """Read what the fake vendor counted for the whole request.

    Args:
        server: The fake.

    Returns:
        The largest count.
    """
    return max(_fake_count(body) for _, _, body in server.requests)


@pytest.mark.parametrize("name", [name for name in _VENDORS if name != "grok-4.7"])
async def test_each_vendor_gives_exact_rows_that_sum_to_the_total(server: _Server, name: str) -> None:
    """The rows are the vendor's own counts, and the next turn reuses them with no request.

    Args:
        server: The fake endpoints.
        name: The model's name.
    """
    call = _call(name)
    # The first report learns the total of this vendor's request; its own total does not fit.
    assert (await _report(call, **_options(name)))[0] == _local(call, **_options(name))
    total = _full_count(server)
    call["usage"]["prompt_tokens"] = total
    server.requests.clear()

    rows, state, used = await _report(call, **_options(name))

    skills = len(_system()) - len(_without_skills())
    assert rows["skills"] == skills > 0
    assert rows["system_prompt"] == len(_system()) - skills
    assert state["count_method"] == "vendor"
    assert state["items"] == {
        "builtin_tools": [{"name": "read_file", "tokens": rows["builtin_tools"]}],
        "connector_tools": [{"name": "linear_search", "tokens": rows["connector_tools"]}],
        "skills": state["items"]["skills"],
    }
    assert 0 < state["items"]["skills"][0]["tokens"] < rows["skills"]
    assert rows["builtin_tools"] == _TOOLS + len("read_file")
    assert rows["connector_tools"] == len("linear_search")
    assert sum(rows.values()) == used == total
    assert rows != _local(call, **_options(name))
    path, headers, _ = server.requests[0]
    assert path == {"google": f"/gemini/{name}"}.get(_VENDORS[name][0], f"/{_VENDORS[name][0]}")
    assert _SECRET in " ".join(headers.values())
    assert _SECRET not in path

    server.requests.clear()
    later = {**call, "usage": {"prompt_tokens": total + 900}}
    next_rows, _, _ = await _report(later, **_options(name, previous=state))
    assert not server.requests
    assert next_rows == {**rows, "messages": rows["messages"] + 900}


async def test_xai_counts_the_text_of_the_request(server: _Server) -> None:
    """xAI's endpoint takes one text, and its answer lists the tokens.

    Args:
        server: The fake endpoints.
    """
    call, options = _call("grok-4.7"), _options("grok-4.7")
    assert (await _report(call, **options))[0] == _local(call, **options)
    call["usage"]["prompt_tokens"] = _full_count(server)

    rows, state, used = await _report(call, **options)

    assert state["count_method"] == "vendor"
    assert rows["builtin_tools"] == len(json.dumps(_TOOL_SPECS[0]["function"])) + 1
    assert sum(rows.values()) == used
    path, headers, body = max(server.requests, key=lambda request: len(request[2]["text"]))
    assert (path, headers["authorization"], body["model"]) == ("/x-ai", f"Bearer {_SECRET}", "grok-4.7")
    assert body["text"].endswith(f'{_CHAT_TEXT}\nread_file{{"q":"a"}}\nreport text')


_OWN_KEY = "own-key-for-tests"


@pytest.mark.parametrize("model", ["anthropic/claude-sonnet-5-5", "openai/gpt-5.5", "gemini/gemini-3-pro"])
async def test_a_direct_turn_counts_with_the_users_own_key(
    server: _Server, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, model: str
) -> None:
    """The user's key counts at the vendor it already goes to, with no key of Skynet, and no log holds it.

    Args:
        server: The fake endpoints.
        monkeypatch: Takes Skynet's keys away and denies the second, direct route.
        caplog: The log.
        model: The turn's model id.
    """
    for _, _, setting in _VENDORS.values():
        monkeypatch.setattr(settings, setting, None)
    monkeypatch.setattr(vendor_token_count, "data_policy_for", lambda _name: "deny")
    call: dict[str, Any] = {**_call(), "provider": None}
    options = _options(model=model)
    await _report(call, own_key=_OWN_KEY, **options)
    call["usage"]["prompt_tokens"] = _full_count(server)

    _, state, _ = await _report(call, own_key=_OWN_KEY, **options)

    assert state["count_method"] == "vendor"
    assert all(_OWN_KEY in " ".join(headers.values()) for _, headers, _ in server.requests)
    assert all(_OWN_KEY not in path for path, _, _ in server.requests)
    server.status = 401
    _, state, _ = await _report(call, own_key=_OWN_KEY, **options)
    assert state["count_method"] != "vendor"
    assert "HTTPStatusError" in caplog.text
    assert _OWN_KEY not in caplog.text


@pytest.mark.parametrize(
    ("model", "provider", "author", "own_key"),
    [
        ("anthropic/claude-sonnet-5-5", None, None, _OWN_KEY),
        ("anthropic/claude-sonnet-5-5", "Anthropic", "ann", _OWN_KEY),
        ("openrouter/anthropic/claude-sonnet-5.5", None, "ann", _OWN_KEY),
        ("xai/grok-4.7", None, "ann", _OWN_KEY),
        ("meta_llama/muse-spark-1.3", None, "ann", _OWN_KEY),
        ("openai/gpt-oss-120b", None, "ann", _OWN_KEY),
        ("openrouter/openai/gpt-oss-120b", "OpenAI", "ann", None),
        ("openrouter/google/gemma-4-31b-it", "Google AI Studio", "ann", None),
        ("openrouter/meta/muse-glimmer-30b", "Meta", "ann", None),
    ],
)
async def test_no_other_host_and_no_open_weight_model_gets_a_count(
    server: _Server, model: str, provider: str | None, author: str | None, own_key: str | None
) -> None:
    """A user's key goes only to its own vendor, and an open-weight model never counts at an API.

    Args:
        server: The fake endpoints, which must get nothing.
        model: The turn's model id.
        provider: The host that the reply named.
        author: The one author of the chat, or ``None``.
        own_key: The user's own key, or ``None`` for a managed turn.
    """
    call = {**_call(), "provider": provider}
    _, state, _ = await _report(call, own_key=own_key, **_options(model=model, sole_author=lambda: author))
    assert server.requests == []
    assert state["count_method"] != "vendor"


def _without_skills() -> str:
    """Build the system prompt that is left when both skill texts are out.

    Returns:
        The text.
    """
    system = _system()
    for first, last in (("# Skills", "and reports"), ("Use this skill now:", "step one\n        ```")):
        start = system.index(first)
        system = system[:start] + system[system.index(last, start) + len(last) :]
    return system


async def test_the_vendors_get_the_tool_call_and_its_result_in_their_own_format(server: _Server) -> None:
    """A replayed tool call keeps its name, arguments and result, and the model id is the vendor's own.

    Args:
        server: The fake endpoints.
    """
    sent = {}
    for name in _VENDORS:
        server.requests.clear()
        await _report(_call(name), **_options(name))
        sent[name] = max((body for _, _, body in server.requests), key=lambda body: len(json.dumps(body)))

    claude = sent["claude-sonnet-5.5"]
    assert claude["model"] == "claude-sonnet-5-5"
    assert claude["messages"][1:] == [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "c1", "name": "read_file", "input": {"q": "a"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "report text"}]},
    ]
    assert claude["tools"][0]["input_schema"] == _TOOL_SPECS[0]["function"]["parameters"]
    gpt = sent["gpt-5.5"]
    assert gpt["model"] == "gpt-5.5"
    assert gpt["input"][1:] == [
        {"type": "function_call", "call_id": "c1", "name": "read_file", "arguments": '{"q":"a"}'},
        {"type": "function_call_output", "call_id": "c1", "output": "report text"},
    ]
    gemini = sent["gemini-3-pro"]["generateContentRequest"]
    assert gemini["model"] == "models/gemini-3-pro"
    assert gemini["contents"][1:] == [
        {"role": "model", "parts": [{"functionCall": {"name": "read_file", "args": {"q": "a"}}}]},
        {
            "role": "user",
            "parts": [{"functionResponse": {"name": "read_file", "response": {"result": "report text"}}}],
        },
    ]


@pytest.mark.parametrize(
    "case",
    ["no key", "blank key", "other host", "unknown host", "other maker", "deny", "zdr", "no sole author"],
)
async def test_nothing_leaves_when_a_condition_does_not_hold(
    server: _Server, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """No request goes out, and the rows are the local split.

    Args:
        server: The fake endpoints, which must get nothing.
        monkeypatch: Changes one condition.
        case: The condition.
    """
    call, options, report = _call(), _options(), {}
    if case in ("no key", "blank key"):
        monkeypatch.setattr(settings, "anthropic_count_api_key", SecretStr(" ") if case == "blank key" else None)
    elif case == "other host":
        call["provider"] = "Amazon Bedrock"
    elif case == "unknown host":
        call["provider"] = None
    elif case == "other maker":
        options["model"] = "litellm_proxy/qwen/claude-sonnet-5.5"
    elif case in ("deny", "zdr"):
        monkeypatch.setattr(vendor_token_count, "data_policy_for", lambda _name: case)
    else:
        report["sole_author"] = lambda: None

    rows, _, _ = await _report(call, **options, **report)

    assert server.requests == []
    assert rows == _local(call, **options)


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("error", httpx.HTTPStatusError),
        ("timeout", TimeoutError),
        ("mismatch", CountMismatchError),
        ("image", UncountableRequestError),
        ("skills not found", UncountableRequestError),
    ],
)
async def test_a_count_that_fails_keeps_the_local_split(
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
    error: type[Exception],
) -> None:
    """The rows stay the local split, only the error's type is logged, and the next turn does not try again.

    Args:
        server: The fake endpoints.
        monkeypatch: Shortens the time limit.
        caplog: The log.
        case: What goes wrong.
        error: The error that the log names.
    """
    call, options = _call(), _options()
    if case == "error":
        server.status = 500
    elif case == "timeout":
        # The first count of a process loads the tokenizer, which is not what is slow here.
        _local(call, **_options())
        monkeypatch.setattr(generalist, "_TOKEN_COUNT_SECONDS", 0.5)
        server.release.clear()
    elif case == "image":
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}
        call["messages"][1] = {"role": "user", "content": [{"type": "text", "text": _CHAT_TEXT}, image]}
    elif case == "skills not found":
        options["skill_texts"] = ["a text that the prompt does not hold"]

    async with asyncio.timeout(5):
        rows, state, _ = await _report(call, **options)

    assert rows == _local(call, **options)
    assert error.__name__ in caplog.text
    assert _CHAT_TEXT not in caplog.text
    assert _SECRET not in caplog.text
    server.requests.clear()
    assert (await _report(call, **{**options, "previous": state}))[0] == rows
    assert not server.requests


async def test_the_search_for_the_skills_does_not_run_on_the_event_loop(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search in a large prompt takes most of a second, and other chats share the loop.

    Args:
        server: The fake endpoints.
        monkeypatch: Records the thread of each search.
    """
    search, threads = vendor_token_count._without, []

    def record(system: str, text: str) -> str:
        """Record the thread, then search.

        Args:
            system: The system prompt.
            text: The skill text.

        Returns:
            The rest of the prompt.
        """
        threads.append(threading.get_ident())
        return search(system, text)

    monkeypatch.setattr(vendor_token_count, "_without", record)
    await _report(_call(), **_options())
    assert server.requests
    assert len(threads) == 2
    assert threading.get_ident() not in threads


async def test_a_stop_during_the_vendor_count_still_reports_the_local_split(server: _Server) -> None:
    """Stop ends the wait at once, both events go out, and the stop goes on.

    Args:
        server: The fake endpoints, which do not answer.
    """
    server.release.clear()
    events: list[dict[str, Any]] = []
    call = _call()
    task = asyncio.create_task(
        generalist._report_context_usage(
            [call], emit=events.append, todo_counts={}, sole_author=lambda: "ann", **_options()
        )
    )
    assert await asyncio.to_thread(server.waiting.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(1):
            await task
    assert [event["event"] for event in events] == ["context_usage", "context_state"]
    assert {row["id"]: row["tokens"] for row in events[0]["data"]["rows"]} == _local(call, **_options())


@pytest.mark.parametrize(
    ("case", "counted"),
    [
        ("own chat", True),
        ("new chat", True),
        ("owner denies", False),
        ("no policy", False),
        ("editor sends, owner denies", False),
        ("editor sends, all allow", False),
        ("chat has an editor", False),
        ("chat had an editor", False),
        ("editor before the marks", False),
        ("message with no author", False),
        ("quoted comment", False),
        ("history with no chat", False),
        ("unsaved chat", False),
        ("failed lookup", False),
    ],
)
def test_a_chat_goes_to_the_vendor_only_when_its_sole_author_allows_it(
    server: _Server, monkeypatch: pytest.MonkeyPatch, case: str, counted: bool
) -> None:
    """A turn sent through the chat route counts at the vendor only in the chat of one person who allows it.

    Args:
        server: The fake endpoints.
        monkeypatch: Fakes the MCP session and the Pi turn, and reads the real policies from the test's store.
        case: Who wrote in the chat, who sends the turn, and what they allow.
        counted: Whether the vendor may get the chat.
    """

    @asynccontextmanager
    async def session(mcp_url: str, *, auth_header: str | None = None) -> AsyncGenerator[_Session]:
        """Yield an empty fake session.

        Args:
            mcp_url: Ignored.
            auth_header: Ignored.
        """
        yield _Session([])

    async def turn(_react: Any, _inputs: Any, lm: Any, **_kwargs: Any) -> str:
        """Record one model call that Anthropic served.

        Args:
            _react: Ignored.
            _inputs: Ignored.
            lm: The turn's LM.
            **_kwargs: Ignored.

        Returns:
            The reply.
        """
        messages = [{"role": "system", "content": "s" * 400}, {"role": "user", "content": "go"}]
        total = _BASE + 400 + len(json.dumps([{"role": "user", "content": [{"type": "text", "text": "go"}]}]))
        response = SimpleNamespace(provider="Anthropic")
        lm.update_history({"messages": messages, "kwargs": {}, "usage": {"prompt_tokens": total}, "response": response})
        return "done"

    def refuse(*_args: Any) -> bool:
        """Fail as a lost database connection does.

        Args:
            *_args: Ignored.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError

    lm = _ScriptedLM([""])
    lm.model = "litellm_proxy/anthropic/claude-sonnet-5.5"
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "generalist_agent_base_url", None)
    monkeypatch.setattr(generalist, "_mcp_session", session)
    monkeypatch.setattr(generalist, "run_react_turn_on_pi", turn)
    monkeypatch.setattr(generalist, "build_turn_lm", lambda _config: lm)
    for name in ("queue_conversation_embed", "enforce_llm_balance", "_start_title_task"):
        monkeypatch.setattr(agent_route, name, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(agent_route, "chat_command_tools", lambda *_args, **_kwargs: (None, []))
    store = _MemStore()
    monkeypatch.setattr(data_policy, "_engine", store.engine)
    monkeypatch.setattr(vendor_token_count, "data_policy_for", data_policy.data_policy_for)
    chat_id = _chat(store)
    policies = {"alice": "deny" if "owner denies" in case else "allow", "bob": "allow"}
    if case == "no policy":
        del policies["alice"]
    with Session(store.engine) as db:
        db.add_all(ModelPrivacyPreferenceModel(username=name, data_policy=value) for name, value in policies.items())
        if case != "message with no author":
            writer = "bob" if case == "editor before the marks" else "alice"
            db.execute(
                update(AgentMessageModel)
                .where(AgentMessageModel.role == "user")
                .values(router_metadata={AUTHOR_KEY: author_mark(writer)})
            )
        db.commit()
    if case.startswith("editor sends") or case in ("chat has an editor", "chat had an editor"):
        owner = _client(store, _ALICE)
        members = f"/agent/conversations/{chat_id}/sharing/members"
        assert owner.post(members, json={"username": "bob", "role": "editor"}).status_code == 200
        if case == "chat had an editor":
            assert owner.delete(f"{members}/bob").status_code == 200
    if case == "failed lookup":
        monkeypatch.setattr(agent_route, "others_could_write", refuse)
    quote = "<quoted-0123456789abcdef>\nprivate\n</quoted-0123456789abcdef>"
    body = {
        "user_message": "go",
        "chat_history": [
            {"role": "user", "content": quote if case == "quoted comment" else "hi"},
            {"role": "assistant", "content": "hello"},
        ],
        "wizard_state": {},
        "conversation_id": chat_id,
        "persist": case != "unsaved chat",
    }
    if case in ("new chat", "history with no chat"):
        del body["conversation_id"]
    if case == "new chat":
        body["chat_history"] = []

    sender = _BOB if case.startswith("editor sends") else _ALICE
    reply = _agent_client(store, sender).post("/optimizations/generalist-agent", json=body)

    assert reply.status_code == 200, reply.text
    events = [part.split("\ndata: ", 1) for part in reply.text.replace("\r", "").split("\n\n") if "\ndata: " in part]
    usage = next(json.loads(data) for name, data in events if name == "event: context_usage")
    rows = {row["id"]: row["tokens"] for row in usage["rows"]}
    assert bool(server.requests) == counted
    assert (rows["system_prompt"] == 400) == counted
    assert sum(rows.values()) == usage["used_tokens"]


def _own(name: str, *, base_url: str | None = None, byok_provider: str | None = None, **extra: str) -> ModelConfig:
    """Build the config of a turn on the user's own key.

    Args:
        name: The model id.
        base_url: The user's own endpoint, or ``None``.
        byok_provider: The saved connection, or ``None``.
        **extra: More request arguments.

    Returns:
        The config.
    """
    key = {"api_key": _OWN_KEY, **extra}
    return ModelConfig(name=name, token_source="byok", base_url=base_url, byok_provider=byok_provider, extra=key)


@pytest.mark.parametrize(
    ("config", "changes", "allowed", "key"),
    [
        (None, {}, True, None),
        (ModelConfig(name="openrouter/anthropic/claude-sonnet-5.5", token_source="managed"), {}, True, None),
        (_own("anthropic/claude-sonnet-5.5"), {}, True, _OWN_KEY),
        (_own("gemini/gemini-3-pro", byok_provider="google"), {"local_mode": True}, True, _OWN_KEY),
        (_own("openrouter/anthropic/claude-sonnet-5.5"), {}, False, None),
        (_own("xai/grok-4.7"), {}, False, None),
        (_own("openai/gpt-5.5", base_url="https://gateway.example"), {}, False, None),
        (_own("openai/gpt-5.5", api_base="https://gateway.example"), {}, False, None),
        (_own("openai/gpt-5.5", byok_provider="my-endpoint"), {}, False, None),
        (_own("openai/gpt-5.5"), {"OPENAI_BASE_URL": "https://gateway.example"}, False, None),
        (ModelConfig(name="anthropic/claude-sonnet-5.5", token_source="byok"), {}, False, None),
        (ModelConfig(name="anthropic/claude-sonnet-5.5", extra={"api_key": "user-key"}), {}, False, None),
        (ModelConfig(name="anthropic/claude-sonnet-5.5", extra={HOSTED_INFERENCE_KEY: True}), {}, False, None),
        (ModelConfig(name="openai/local", base_url="http://127.0.0.1:11434/v1"), {}, False, None),
        (None, {"local_mode": True}, False, None),
        (None, {"generalist_agent_base_url": "https://gateway.example"}, False, None),
        (ModelConfig(name="claude-code/opus"), {}, False, None),
    ],
)
async def test_only_a_managed_or_direct_own_key_turn_may_be_counted(
    monkeypatch: pytest.MonkeyPatch,
    config: ModelConfig | None,
    changes: dict[str, Any],
    allowed: bool,
    key: str | None,
) -> None:
    """A CLI login, an OpenRouter key, a managed Mac app chat and another endpoint never let the count leave.

    Args:
        monkeypatch: Replaces the turn.
        config: The turn's model config.
        changes: The settings of this case, or an environment variable.
        allowed: Whether the vendor may count the turn.
        key: The user's own key that counts, or ``None``.
    """
    seen: list[tuple[bool, str | None]] = []

    async def drive(**kwargs: Any) -> str:
        """Record the permission.

        Args:
            **kwargs: The arguments of the turn.

        Returns:
            The reply.
        """
        seen.append((kwargs["sole_author"] is not None, kwargs["own_count_key"]))
        return "done"

    for prefix in ("ANTHROPIC", "OPENAI", "GEMINI"):
        monkeypatch.delenv(f"{prefix}_API_BASE", raising=False)
        monkeypatch.delenv(f"{prefix}_BASE_URL", raising=False)
    for name, value in changes.items():
        if name.isupper():
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    monkeypatch.setattr(generalist, "build_turn_lm", lambda _config: _ScriptedLM([""]))
    async for _ in generalist.run_generalist_agent(
        wizard_state=WizardState(),
        chat_history=[],
        user_message="go",
        model_config=config,
        sole_author=lambda: "ann",
        command_variables=True,
    ):
        pass
    assert seen == [(allowed, key)]


@pytest.mark.parametrize("prefix", ["openrouter", "litellm_proxy"])
async def test_a_streamed_reply_names_its_provider(prefix: str) -> None:
    """The host that OpenRouter names in its chunks is on the recorded call, direct and through the proxy.

    Args:
        prefix: The LiteLLM route.
    """
    install_openrouter_provider_patch()

    class Handler(BaseHTTPRequestHandler):
        """Answers one streamed chat completion as OpenRouter does."""

        def log_message(self, format: str, *args: Any) -> None:
            """Write no log.

            Args:
                format: Ignored.
                *args: Ignored.
            """

        def do_POST(self) -> None:
            """Send a text chunk and the finish chunk, then the usage chunk when the request asks for it."""
            request = json.loads(self.rfile.read(int(self.headers["content-length"])))
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            base = {"id": "g", "object": "chat.completion.chunk", "created": 1, "model": "m", "provider": "Anthropic"}
            usage = {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}
            chunks: list[dict[str, Any]] = [
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "hi"}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
            if (request.get("stream_options") or {}).get("include_usage"):
                chunks.append({"choices": [], "usage": usage})
            for chunk in chunks:
                self.wfile.write(f"data: {json.dumps({**base, **chunk})}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    lm = MeteredLM(
        model=f"{prefix}/anthropic/claude-sonnet-5.5",
        api_base=f"http://127.0.0.1:{http.server_port}",
        api_key="test",
        cache=False,
    )
    calls = generalist._record_model_calls(lm)
    send, receive = anyio.create_memory_object_stream[Any](100)

    def run() -> None:
        """Make the call with its chunks sent to a stream."""
        with dspy.context(send_stream=send):
            lm(messages=[{"role": "user", "content": "x"}])

    try:
        await to_thread.run_sync(run)
    finally:
        http.shutdown()
        http.server_close()
        send.close()
        receive.close()
    assert calls[0]["provider"] == "Anthropic"
    assert calls[0]["usage"]["prompt_tokens"] == 10


_TOOL_CALL_RULE = "Use the tools."
_PRIVATE_TEXTS = ("ann's repository", "ann wants haiku", "ann's skill", "ann_server")


def _turn(
    name: str = "claude-sonnet-5.5",
    *,
    note: str = "",
    memory: str = "",
    skill: str = "",
    connectors: tuple[str, ...] = (),
    shared: tuple[str, ...] = (),
    chat: str = "hello",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a turn whose prompt comes from known blocks, as the chat builds it.

    Args:
        name: The model's name.
        note: The user's repository text.
        memory: The user's instructions.
        skill: The user's skill listing.
        connectors: The connector tools.
        shared: Those of them that every account of the connector has.
        chat: The user's message.

    Returns:
        The call, with the total of the fake vendor, and the arguments of the report.
    """
    blocks = [
        PromptBlock("shared", "Be helpful.\n- One rule.\n    More of it."),
        *([PromptBlock("note", note)] if note else []),
        PromptBlock("shared", _TOOL_CALL_RULE),
        *([PromptBlock("skill", skill)] if skill else []),
        *([PromptBlock("memory", memory)] if memory else []),
    ]
    signature = make_signature("question -> answer", "\n\n".join(block.text for block in blocks))

    def run(q: str) -> str:
        """Do nothing.

        Args:
            q: Ignored.

        Returns:
            The argument.
        """
        return q

    program = AgentProgram(signature, [dspy.Tool(run, name=tool) for tool in ("read_file", *connectors)])
    history = dspy.History(messages=[])
    prompt = dspy.ChatAdapter().format(
        program.react.signature, demos=[], inputs={"question": "q", "history": history, "tools": []}
    )
    tools = [_tool(tool) for tool in ("read_file", *connectors, "submit")]
    # Two built-in tools list the connector tools in their own descriptions.
    tools[0]["function"]["description"] += "".join(connectors)
    call: dict[str, Any] = {**_call(name, [{"role": "user", "content": chat}]), "tools": tools}
    call["messages"][0] = {"role": "system", "content": prompt[0]["content"]}
    texts = [m["content"] for m in call["messages"]]
    functions = [tool["function"] for tool in tools]
    call["usage"]["prompt_tokens"] = {
        "x-ai": len("\n".join([texts[0], *map(json.dumps, functions), chat])),
        "google": _BASE + len(json.dumps([{"role": "user", "parts": [{"text": chat}]}])),
        "anthropic": _BASE + len(json.dumps([{"role": "user", "content": [{"type": "text", "text": chat}]}])),
    }.get(_VENDORS[name][0], _BASE + len(json.dumps([{"role": "user", "content": chat}])))
    if _VENDORS[name][0] != "x-ai":
        call["usage"]["prompt_tokens"] += len(texts[0]) + _TOOLS + sum(len(tool["name"]) for tool in functions)
    options = _options(
        name,
        connector_names=set(connectors),
        shared_connector_names=set(shared),
        blocks=blocks,
        skill_texts=[skill] if skill else [],
        memory_text=memory,
    )
    return call, options


async def _sent(server: _Server, call: dict[str, Any], options: dict[str, Any], **changes: Any) -> int:
    """Report a turn that must get the vendor's rows.

    Args:
        server: The fake endpoints.
        call: The turn's call.
        options: The arguments of the report.
        **changes: More arguments.

    Returns:
        The requests that the turn sent.
    """
    server.requests.clear()
    rows, state, used = await _report(call, **options, **changes)
    assert state["count_method"] == "vendor"
    assert sum(rows.values()) == used == call["usage"]["prompt_tokens"]
    return len(server.requests)


def _saved(server: _Server) -> dict[str, int]:
    """Read the saved counts.

    Args:
        server: Holds the database.

    Returns:
        The tokens of each key.
    """
    with server.engine.connect() as connection:
        return dict(connection.execute(select(VendorCountModel.key, VendorCountModel.tokens)).tuples().all())


def _limit(server: _Server) -> tuple[int, datetime | None] | None:
    """Read the limiter's row.

    Args:
        server: Holds the database.

    Returns:
        The requests of the minute and the end of the pause, or ``None`` with no row.
    """
    with server.engine.connect() as connection:
        row = connection.execute(select(VendorCountLimitModel.used, VendorCountLimitModel.paused_until)).one_or_none()
    return None if row is None else (row[0], row[1])


@pytest.mark.parametrize("name", list(_VENDORS))
async def test_the_next_user_sends_only_the_whole_request(server: _Server, name: str) -> None:
    """The first chat saves the counts that hold no user text, and another user's chat reads them.

    Args:
        server: The fake endpoints.
        name: The model's name.
    """
    assert await _sent(server, *_turn(name)) == 4
    call, options = _turn(name, chat="something else")
    assert await _sent(server, call, options, sole_author=lambda: "bob") == 1

    saved, _, _ = await _report(call, **options)
    # A count with no blocks saves nothing and reads nothing, so these are the vendor's own counts.
    fresh, _, _ = await _report(call, **{**options, "blocks": None})
    assert saved == fresh


@pytest.mark.parametrize(
    ("texts", "requests"),
    [
        ({"skill": "# Skills\n- ann's skill"}, 2),
        ({"memory": "ann wants haiku"}, 2),
        ({"skill": "# Skills\n- ann's skill", "memory": "ann wants haiku"}, 3),
        ({"note": "ann's repository"}, 2),
    ],
)
async def test_each_private_text_costs_one_more_request(server: _Server, texts: dict[str, Any], requests: int) -> None:
    """A private text gets its own exact row, and no other user pays for it.

    Args:
        server: The fake endpoints.
        texts: The private texts of the turn.
        requests: The requests of the turn, after another user's chat.
    """
    await _sent(server, *_turn())
    kept = _saved(server)
    call, options = _turn(**texts)
    assert await _sent(server, call, options) == requests
    assert _saved(server) == kept

    rows, _, _ = await _report(call, **options)
    assert rows.get("skills", 0) >= len(texts.get("skill", ""))
    assert rows.get("memory_files", 0) >= len(texts.get("memory", ""))
    plain, _, _ = await _report(_turn()[0], **_turn()[1])
    extra = rows["system_prompt"] - plain["system_prompt"]
    assert (extra >= len("ann's repository")) if "note" in texts else (extra == 0)


async def test_a_directory_connector_is_shared_and_the_users_own_server_is_not(server: _Server) -> None:
    """The next user of a directory connector sends one request; the user's own server is always counted again.

    Args:
        server: The fake endpoints.
    """
    await _sent(server, *_turn())
    turn = _turn(connectors=("linear_search",), shared=("linear_search",))
    assert await _sent(server, *turn) == 3
    assert await _sent(server, *turn) == 1
    kept = _saved(server)
    own = _turn(connectors=("linear_search", "ann_server"), shared=("linear_search",))
    assert await _sent(server, *own) == 3
    assert await _sent(server, *own) == 3
    assert _saved(server) == kept


async def test_no_key_comes_from_a_users_text(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """The requests whose counts are saved hold no text and no name of the user.

    Args:
        server: The fake endpoints.
        monkeypatch: Records what each key is made of.
    """
    made: list[str] = []
    make = vendor_token_count.count_key

    def record(*request: Any) -> str:
        """Record the request, then make its key.

        Args:
            *request: The maker, the model, the system text and the tools.

        Returns:
            The key.
        """
        made.append(json.dumps(request))
        return make(*request)

    monkeypatch.setattr(vendor_token_count, "count_key", record)
    texts: dict[str, Any] = {"note": "ann's repository", "memory": "ann wants haiku", "skill": "- ann's skill"}
    await _sent(server, *_turn(**texts, connectors=("ann_server",), chat="ann's chat"))
    assert len(made) == 2
    assert _TOOL_CALL_RULE in made[1]
    assert not [text for text in (*_PRIVATE_TEXTS, "ann's chat") for request in made if text in request]
    # The block repeats a shared text, so a search for each block alone would take out the wrong one.
    made.clear()
    await _sent(server, *_turn(note=_TOOL_CALL_RULE, memory="Be helpful."))
    assert made[1].count(_TOOL_CALL_RULE) == 1


async def test_a_prompt_that_the_blocks_do_not_make_saves_nothing(server: _Server) -> None:
    """A text that no block names could be a user's, so all counts stay private and the rows stay exact.

    Args:
        server: The fake endpoints.
    """
    call, options = _turn(memory="ann wants haiku")
    options["blocks"] = [PromptBlock("shared", "Be helpful."), *options["blocks"][1:]]
    assert await _sent(server, call, options) == 5
    assert _saved(server) == {}
    assert _limit(server) == (5, None)


@pytest.mark.parametrize("header", ["120", "date", None])
async def test_a_429_stops_the_counts_of_every_chat_for_the_time_it_names(
    server: _Server, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, header: str | None
) -> None:
    """The next chat sends nothing and shows the local split, and the counts start again after the time.

    Args:
        server: The fake endpoints.
        monkeypatch: Moves the clock of the limiter.
        caplog: The log.
        header: The ``Retry-After`` value.
    """
    start = datetime.now(UTC)
    wait = 60 if header is None else 120
    server.status = 429
    if header is not None:
        server.headers = {"Retry-After": format_datetime(start + timedelta(seconds=120)) if header == "date" else "120"}
    call, options = _turn()
    assert (await _report(call, **options))[0] == _local(call, **options)
    assert "Vendor count limit: anthropic answered 429" in caplog.text

    server.status = 200
    server.requests.clear()
    clock = [start + timedelta(seconds=wait - 5)]
    monkeypatch.setattr(vendor_count_store, "_now", lambda: clock[0])
    assert (await _report(call, **options))[0] == _local(call, **options)
    assert server.requests == []
    clock[0] = start + timedelta(seconds=wait + 30)
    assert await _sent(server, call, options) == 4


async def test_the_users_own_key_passes_the_limiter_and_changes_no_row(server: _Server) -> None:
    """The limit is that of Skynet's key: the user's key counts past it, reads the saved counts and writes nothing.

    Args:
        server: The fake endpoints.
    """
    await _sent(server, *_turn())
    with server.engine.begin() as connection:
        paused = datetime.now(UTC) + timedelta(hours=1)
        connection.execute(update(VendorCountLimitModel).values(used=9_999, paused_until=paused))
    before = (_saved(server), _limit(server))
    call, options = _turn(skill="- ann's skill")
    options["model"] = "anthropic/claude-sonnet-5-5"
    call["provider"] = None
    own = {**options, "own_key": _OWN_KEY}
    assert await _sent(server, call, own) == 2
    server.status = 429
    assert (await _report(call, **own))[1]["count_method"] != "vendor"
    assert (_saved(server), _limit(server)) == before


@pytest.mark.parametrize("own_key", [None, _OWN_KEY])
async def test_a_broken_database_never_stops_the_report(
    server: _Server, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, own_key: str | None
) -> None:
    """With no limiter Skynet's key sends nothing; the user's own key still counts.

    Args:
        server: The fake endpoints.
        monkeypatch: Sets a database with no tables.
        tmp_path: Holds that database.
        own_key: The user's own key, or ``None``.
    """
    monkeypatch.setattr(vendor_count_store, "_engine", create_engine(f"sqlite:///{tmp_path / 'empty.db'}"))
    call, options = _turn()
    if own_key is not None:
        options["model"] = "anthropic/claude-sonnet-5-5"
        call["provider"] = None
        assert await _sent(server, call, options, own_key=own_key) == 4
        return
    assert (await _report(call, **options))[0] == _local(call, **options)
    assert server.requests == []


async def test_an_old_count_is_counted_again_and_a_change_deletes_the_models_other_counts(server: _Server) -> None:
    """A row lives one day, and a new value of one request means that the vendor's tokenizer changed.

    Args:
        server: The fake endpoints.
    """
    turn = _turn()
    await _sent(server, *turn)
    old = datetime.now(UTC) - timedelta(hours=25)
    with server.engine.begin() as connection:
        connection.execute(update(VendorCountModel).values(counted_at=old))
    kept = _saved(server)
    assert await _sent(server, *turn) == 4
    assert _saved(server) == kept

    with server.engine.begin() as connection:
        first = connection.execute(select(VendorCountModel.key).limit(1)).scalar_one()
        connection.execute(
            update(VendorCountModel).where(VendorCountModel.key == first).values(counted_at=old, tokens=1)
        )
    assert await _sent(server, *turn) == 2
    assert _saved(server) == {first: kept[first]}


async def test_a_saved_count_that_makes_a_row_negative_is_deleted(server: _Server) -> None:
    """The turn shows the local split, and the next chat counts the model again.

    Args:
        server: The fake endpoints.
    """
    call, options = _turn()
    await _sent(server, call, options)
    with server.engine.begin() as connection:
        connection.execute(update(VendorCountModel).values(tokens=VendorCountModel.tokens * 1_000))
    assert (await _report(call, **options))[0] == _local(call, **options)
    assert _saved(server) == {}
    assert await _sent(server, call, options) == 4


async def test_a_failed_request_keeps_the_counts_of_the_others(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next chat needs only the requests that are still missing.

    Args:
        server: The fake endpoints.
        monkeypatch: Sends the request that fails after the others.
    """
    call, options = _turn(chat="refuse this one")
    server.refused = "refuse this one"
    # The refusal comes after the others, or it would stop them.
    count = vendor_token_count._VENDORS["anthropic"].count

    async def late(client: Any, key: str, model: str, system: str, tools: list[dict], messages: list[dict]) -> int:
        """Send the whole request a little later than the others.

        Args:
            client: As for the real count.
            key: As for the real count.
            model: As for the real count.
            system: As for the real count.
            tools: As for the real count.
            messages: As for the real count.

        Returns:
            The tokens.
        """
        if "refuse this one" in json.dumps(messages):
            await asyncio.sleep(0.5)
        return await count(client, key, model, system, tools, messages)

    vendor = vendor_token_count._VENDORS["anthropic"]._replace(count=late)
    monkeypatch.setitem(vendor_token_count._VENDORS, "anthropic", vendor)
    assert (await _report(call, **options))[0] == _local(call, **options)
    assert len(_saved(server)) == 3
    server.refused = None
    assert await _sent(server, call, options) == 1
