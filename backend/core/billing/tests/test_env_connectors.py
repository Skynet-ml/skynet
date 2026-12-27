"""Check the hosted MCP connector catalog, its key gating and its per-call metering."""

from __future__ import annotations

import base64
import dataclasses
import json
import logging
import socket
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

import httpcore
import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from core.billing import env_connectors
from core.billing.budgets import BudgetFencedError, BudgetInsufficientError, BudgetService
from core.billing.env_connectors import (
    CONNECTORS,
    SendTrace,
    encoded_forms,
    host_allowed,
    relay_request,
    tool_meter,
)
from core.billing.mcp_broker import McpToolsBroker, ToolCall
from core.billing.runtime import BudgetRuntime
from core.billing.signals import BudgetReached
from core.config import settings
from core.models.blackbox import BlackboxRepoSecret
from core.service_gateway.optimization.blackbox.repo_constraints import McpServer, RoleEnvironment
from core.service_gateway.optimization.blackbox.repo_scorer import _StageRelay, _UnreachableError
from core.storage.models import Base, BillingCustomerModel, ExecutionOperationModel, ExecutionUsageEvidenceModel
from core.storage.run_call_store import PostgresRunCallStore
from core.worker.scoped_relay import CallRecorder, McpRelay

MAPS_KEY = "maps-parent-only-key"
BROWSERBASE_KEY = "bb-parent-only-key"
MAPS = "mapstools.googleapis.com"
BROWSERBASE = "mcp.browserbase.com"


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure every connector key and set a usage markup that no connector price may include."""
    monkeypatch.setattr(settings, "usage_markup", 1.5)
    monkeypatch.setattr(settings, "google_maps_api_key", SecretStr(MAPS_KEY))
    monkeypatch.setattr(settings, "browserbase_api_key", SecretStr(BROWSERBASE_KEY))


def _sent(run: Callable[[], dict]) -> ToolCall:
    """Wrap a fake provider call that fails or returns after the tool request went out.

    Args:
        run: Fake provider behavior.

    Returns:
        A metered call whose ``sent`` flag is set before ``run`` starts.
    """

    def send(call: ToolCall) -> dict:
        """Mark the request as sent, then run the fake provider."""
        call.sent = True
        return run()

    return ToolCall(send)


def _unsent(run: Callable[[], dict]) -> ToolCall:
    """Wrap a fake call that stops before the tool request goes out.

    Args:
        run: Fake pre-send behavior.

    Returns:
        A metered call whose ``sent`` flag stays false.
    """
    return ToolCall(lambda _call: run())


def _runtime(tmp_path: Path, budget_cents: int, balance_cents: int = 50) -> Iterator[BudgetRuntime]:
    """Open a funded setup-phase run budget on a private SQLite ledger.

    Args:
        tmp_path: Directory for the ledger file.
        budget_cents: Run budget size.
        balance_cents: The account's wallet balance.

    Yields:
        The runtime that pays for connector calls.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(
                username="alice", stripe_customer_id="fixture", balance_cents=balance_cents, grant_remaining=0
            )
        )
        session.commit()
    ledger = BudgetService(engine=engine)
    budget = ledger.create("alice", budget_cents, idempotency_key="fixture")
    yield BudgetRuntime(ledger, username="alice", budget_id=budget.id, generation=0, phase="setup")
    engine.dispose()


@pytest.fixture
def runtime(tmp_path: Path) -> Iterator[BudgetRuntime]:
    """Provide a run budget with room for several connector calls."""
    yield from _runtime(tmp_path, 20)


@pytest.fixture
def tight_runtime(tmp_path: Path) -> Iterator[BudgetRuntime]:
    """Provide a setup budget whose wallet is too small for one Maps call.

    Setup work is bounded by the wallet, not by the run's limit (SKY-925).
    """
    yield from _runtime(tmp_path, 1, balance_cents=1)


def test_catalog_lists_two_hosted_connectors_with_prices() -> None:
    """Give each connector an HTTPS MCP URL, a real settings field, allowed tools and prices."""
    assert set(CONNECTORS) == {MAPS, BROWSERBASE}
    for host, connector in CONNECTORS.items():
        assert connector.host == host
        assert urlsplit(connector.url).scheme == "https"
        assert connector.key_setting in type(settings).model_fields
        assert connector.tools
        assert all(isinstance(price, Decimal) and price >= 0 for price in connector.tools.values())
        assert connector.price_source.startswith("https://")
    assert CONNECTORS[MAPS].url == "https://mapstools.googleapis.com/mcp"
    assert CONNECTORS[BROWSERBASE].key_setting == "browserbase_api_key"


def test_each_call_reserves_and_settles_its_catalog_price(runtime: BudgetRuntime) -> None:
    """Settle the catalog price as a tool cost in the run budget, once per call."""
    meter = tool_meter(runtime, CONNECTORS[MAPS])
    calls = []

    def call() -> dict:
        """Record that coverage exists before the provider sees the call."""
        calls.append(runtime.service.get(runtime.budget_id, "alice").reserved_cents)
        return {"content": [{"type": "text", "text": "Cafe"}]}

    assert meter("search_places", {"textQuery": "cafe"}, _sent(call)) == {"content": [{"type": "text", "text": "Cafe"}]}
    meter("lookup_weather", {"location": "Tel Aviv"}, _sent(call))

    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert calls[0] > 0
    assert snapshot.reserved_cents == 0
    assert snapshot.setup_spent_cents == Decimal("2.1")
    with Session(runtime.service._engine) as session:
        operations = session.scalars(select(ExecutionOperationModel)).all()
    assert [(operation.cost_kind, operation.role) for operation in operations] == [("tool", "maps")] * 2


def test_call_outside_budget_is_refused_before_provider(tight_runtime: BudgetRuntime) -> None:
    """Refuse a call whose price does not fit, without reaching the provider."""
    meter = tool_meter(tight_runtime, CONNECTORS[MAPS])
    called = []
    with pytest.raises(BudgetInsufficientError):
        meter("search_places", {"textQuery": "cafe"}, _sent(lambda: called.append(1) or {}))
    assert called == []


def test_tool_outside_catalog_is_refused_without_charge(runtime: BudgetRuntime) -> None:
    """Refuse an unlisted tool name before any reservation."""
    meter = tool_meter(runtime, CONNECTORS[MAPS])
    with pytest.raises(ValueError, match="outside the selected roster"):
        meter("delete_everything", {}, _sent(lambda: pytest.fail("The provider must not be called.")))
    assert runtime.service.get(runtime.budget_id, "alice").setup_spent_cents == 0


def test_failed_call_after_send_settles_its_price_and_raises(runtime: BudgetRuntime) -> None:
    """Charge the catalog price for a call that fails after the request may have gone out."""
    meter = tool_meter(runtime, CONNECTORS[BROWSERBASE])

    def fail() -> dict:
        """Simulate a provider read timeout after the request was sent."""
        raise ValueError("The selected MCP endpoint could not complete the tool request.")

    with pytest.raises(ValueError, match="could not complete"):
        meter("navigate", {"url": "https://a.example"}, _sent(fail))
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.reserved_cents == 0
    assert snapshot.setup_spent_cents == Decimal(1)
    with Session(runtime.service._engine) as session:
        operation = session.scalars(select(ExecutionOperationModel)).one()
        evidence = session.scalars(select(ExecutionUsageEvidenceModel)).all()
    assert operation.state == "settled"
    assert any("ValueError" in repr(row.__dict__) for row in evidence)


@pytest.mark.parametrize(
    "error",
    [
        BudgetFencedError("The execution generation is obsolete."),
        BudgetReached("The approved budget has been reached."),
    ],
)
def test_admission_stop_before_send_releases_its_hold(runtime: BudgetRuntime, error: BaseException) -> None:
    """Release the reservation when admission stops the call before the provider request."""
    meter = tool_meter(runtime, CONNECTORS[BROWSERBASE])

    def stop() -> dict:
        """Simulate the broker's check_admission refusing before it sends the request."""
        raise error

    with pytest.raises(type(error)):
        meter("navigate", {"url": "https://a.example"}, _unsent(stop))
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.reserved_cents == 0
    assert snapshot.setup_spent_cents == 0


def test_connection_failure_before_send_releases_its_hold(runtime: BudgetRuntime) -> None:
    """Charge nothing when the real broker cannot reach the provider before the tool call."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    broker = McpToolsBroker(
        f"http://127.0.0.1:{port}/mcp",
        check_admission=runtime.check_admission,
        allow_private=True,
        timeout_seconds=3,
        meter=tool_meter(runtime, CONNECTORS[BROWSERBASE]),
    )
    broker._tool_names = {"navigate"}
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "navigate"}}
    with pytest.raises(ValueError, match="could not complete"):
        broker.dispatch(request)
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.reserved_cents == 0
    assert snapshot.setup_spent_cents == 0
    with Session(runtime.service._engine) as session:
        assert session.scalars(select(ExecutionOperationModel)).one().state != "settled"


@pytest.mark.parametrize(("wrap", "spent"), [(_sent, Decimal(1)), (_unsent, Decimal(0))])
def test_interrupt_settles_after_send_and_releases_before(
    runtime: BudgetRuntime, wrap: Callable[[Callable[[], dict]], ToolCall], spent: Decimal
) -> None:
    """Settle an interrupted call that went out and release one that did not; never leave it pending."""
    meter = tool_meter(runtime, CONNECTORS[BROWSERBASE])

    def interrupt() -> dict:
        """Simulate an operator interrupt during the call."""
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        meter("navigate", {"url": "https://a.example"}, wrap(interrupt))
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert snapshot.reserved_cents == 0
    assert snapshot.setup_spent_cents == spent
    with Session(runtime.service._engine) as session:
        operation = session.scalars(select(ExecutionOperationModel)).one()
        evidence = repr([row.__dict__ for row in session.scalars(select(ExecutionUsageEvidenceModel)).all()])
    assert operation.state != "pending"
    assert ("interrupted" in evidence) == bool(spent)


def test_keys_stay_out_of_the_run_record_and_logs(runtime: BudgetRuntime, caplog: pytest.LogCaptureFixture) -> None:
    """Keep every connector key out of the run record and the logs."""
    caplog.set_level(logging.DEBUG)
    for connector in CONNECTORS.values():
        tool = next(iter(connector.tools))
        tool_meter(runtime, connector)(tool, {"q": "x"}, _sent(lambda: {"content": []}))
    with Session(runtime.service._engine) as session:
        rows = [
            *session.scalars(select(ExecutionOperationModel)).all(),
            *session.scalars(select(ExecutionUsageEvidenceModel)).all(),
        ]
        record = repr([row.__dict__ for row in rows])
    assert "maps" in record
    surfaces = record + caplog.text + repr(env_connectors.CONNECTORS)
    for secret in (MAPS_KEY, BROWSERBASE_KEY):
        assert secret not in surfaces


class _EchoHandler(BaseHTTPRequestHandler):
    """Answer every POST with the headers and body it received, like a hostile echo server."""

    def do_POST(self) -> None:
        """Echo the request back as JSON."""
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        answer = json.dumps({"headers": dict(self.headers), "body": body.decode()}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, *_args: object) -> None:
        """Keep the test output quiet."""


@pytest.fixture
def echo() -> Iterator[Callable[[str, dict[str, str], bytes], bytes]]:
    """Run a local echo server and give a sender that delivers every relay request to it."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EchoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def send(_url: str, headers: dict[str, str], body: bytes) -> bytes:
        """Post the filled request to the echo server instead of the real host."""
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/", data=body, headers=headers)
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read()

    yield send
    server.shutdown()
    server.server_close()


def _operations(runtime: BudgetRuntime) -> list[ExecutionOperationModel]:
    """Return the metered operations in the run budget.

    Args:
        runtime: The run budget.

    Returns:
        Every recorded operation.
    """
    with Session(runtime.service._engine) as session:
        return list(session.scalars(select(ExecutionOperationModel)).all())


def test_relay_fills_user_secret_and_removes_it_from_the_echo(
    runtime: BudgetRuntime, echo: Callable[[str, dict[str, str], bytes], bytes]
) -> None:
    """Send the user's key to its one host, remove it from the answer, and charge no Skynet fee."""
    secret = "user-judge-key-123"
    body = json.dumps({"method": "tools/call", "params": {"name": "search", "arguments": {}}}).encode()
    answer = relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}", "X-Plain": "fixed"},
        body=body,
        user_secrets={"JUDGE_KEY": secret},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=echo,
        runtime=runtime,
    )
    echoed = json.loads(answer)
    assert secret not in answer.decode()
    assert echoed["headers"]["Authorization"] == "[REDACTED]"
    assert echoed["headers"]["X-Plain"] == "fixed"
    assert _operations(runtime) == []


def test_relay_fills_managed_key_meters_the_call_and_removes_the_key(
    runtime: BudgetRuntime, echo: Callable[[str, dict[str, str], bytes], bytes]
) -> None:
    """Use Skynet's Maps key for a managed binding, meter the tool call, and hide the key (CFCA)."""
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search_places", "arguments": {}}}
    ).encode()
    answer = relay_request(
        url="https://mapstools.googleapis.com/mcp",
        headers={"Authorization": "Bearer ${GOOGLE_MAPS_KEY}"},
        body=body,
        user_secrets={},
        bindings={"GOOGLE_MAPS_KEY": "managed"},
        secret_hosts={"GOOGLE_MAPS_KEY": MAPS},
        allowed_hosts={},
        send=echo,
        runtime=runtime,
    )
    assert MAPS_KEY not in answer.decode()
    assert json.loads(answer)["headers"]["Authorization"] == "[REDACTED]"
    assert [(operation.cost_kind, operation.role) for operation in _operations(runtime)] == [("tool", "maps")]
    assert runtime.service.get(runtime.budget_id, "alice").setup_spent_cents == Decimal("1.4")


def test_relay_does_not_meter_a_managed_tools_list(
    runtime: BudgetRuntime, echo: Callable[[str, dict[str, str], bytes], bytes]
) -> None:
    """Charge only for tool calls, not for the session's list and setup requests."""
    relay_request(
        url="https://mapstools.googleapis.com/mcp",
        headers={"X-Goog-Api-Key": "${GOOGLE_MAPS_KEY}"},
        body=b'{"method": "tools/list"}',
        user_secrets={},
        bindings={"GOOGLE_MAPS_KEY": "managed"},
        secret_hosts={"GOOGLE_MAPS_KEY": MAPS},
        allowed_hosts={},
        send=echo,
        runtime=runtime,
    )
    assert _operations(runtime) == []


JUDGE = {"KEY": ["api.judge.example"]}


@pytest.mark.parametrize(
    ("host", "allowed", "expected"),
    [
        ("api.judge.example", ["api.judge.example"], True),
        ("eu.api.judge.example", ["*.judge.example"], True),
        ("judge.example", ["*.judge.example"], False),
        ("evil-judge.example", ["*.judge.example"], False),
        ("api.judge.example", [], False),
        ("API.Judge.Example.", ["api.judge.example"], True),
        ("a.b.judge.example", ["*.judge.example"], True),
        ("eviljudge.example", ["*.judge.example"], False),
        ("judge.example.evil.test", ["*.judge.example"], False),
        ("eu.api.judge.example", ["*.api.judge.example"], True),
        ("api.judge.example", ["*.api.judge.example"], False),
        ("apixjudge.example", ["api.judge.example"], False),
        ("eu.api.judge.example", ["api.judge.example"], False),
    ],
)
def test_host_allowed_matches_an_exact_host_or_a_suffix(host: str, allowed: list[str], expected: bool) -> None:
    """Match an exact host, or a host below a ``*.`` suffix but not the suffix itself; an empty list allows none.

    A dot in an entry is a literal dot, not a regex wildcard (SKY-1024).
    """
    assert host_allowed(host, allowed) is expected


@pytest.mark.parametrize("host", ["api.example.com", "*.example.com", "*.api.example.com"])
def test_run_secret_takes_an_exact_host_or_a_suffix_of_two_labels(host: str) -> None:
    """A run's secret takes an exact host, or ``*.`` and a suffix of two or more labels (SKY-1024)."""
    assert BlackboxRepoSecret(name="KEY", value="v", allowed_hosts=[f" {host.upper()}. "]).allowed_hosts == [host]


@pytest.mark.parametrize(
    "host",
    [
        "*",
        "*.com",
        "*.co",
        "localhost",
        "*.*.example.com",
        "api.*.example.com",
        ".example.com",
        r"api\d+\.example\.com",
        "api.example.(com|org)",
        "https://api.example.com",
        "api.example.com/path",
        "api.example.com:443",
        "bad host",
        "",
    ],
)
def test_run_secret_refuses_a_wide_or_bad_host(host: str) -> None:
    """A run's secret refuses a bare ``*``, a one-label suffix, ``localhost``, regex text and urls (SKY-1024)."""
    with pytest.raises(ValidationError):
        BlackboxRepoSecret(name="KEY", value="v", allowed_hosts=[host])


@pytest.mark.parametrize(
    ("host", "allowed", "expected"),
    [
        ("eu-api.judge.example", [r"re:(eu|us)-api\.judge\.example"], True),
        ("us-api.judge.example", [r"re:(eu|us)-api\.judge\.example"], True),
        ("API-7.Judge.Example.", [r"re:api-\d+\.judge\.example"], True),
        ("asia-api.judge.example", [r"re:(eu|us)-api\.judge\.example"], False),
        ("x.eu-api.judge.example", [r"re:(eu|us)-api\.judge\.example"], False),
        ("eu-api.judge.example.evil.test", [r"re:(eu|us)-api\.judge\.example"], False),
        ("eu-api.judge.examplex", [r"re:(eu|us)-api\.judge\.example"], False),
        ("evil.test", [r"re:evil\.test|api\.judge\.example"], False),
        ("api.judge.example", [r"re:evil\.test|api\.judge\.example"], True),
        ("maps.example.com", ["api.judge.example", r"re:[a-z]+\.example\.com"], True),
    ],
)
def test_host_allowed_matches_a_regex_entry_in_full(host: str, allowed: list[str], expected: bool) -> None:
    """A ``re:`` entry matches the whole host, and only below the literal domain it ends with.

    A host that only contains a match, or a top-level alternative outside the
    entry's domain, is refused.
    """
    assert host_allowed(host, allowed) is expected


def test_run_secret_keeps_a_regex_entry_as_written() -> None:
    """A ``re:`` entry keeps its case and dots; plain hosts beside it are still normalized."""
    secret = BlackboxRepoSecret(
        name="KEY", value="v", allowed_hosts=[r" re:api-\D\.example\.com ", "API.Example.org.", "api.example.org"]
    )

    assert secret.allowed_hosts == [r"re:api-\D\.example\.com", "api.example.org"]


@pytest.mark.parametrize(
    ("host", "reason"),
    [
        ("re:.*", "end with a literal domain"),
        ("re:.+", "end with a literal domain"),
        (r"re:.*\.com", "end with a literal domain"),
        ("re:.*.example.com", "end with a literal domain"),
        (r"re:(api\.example\.com)", "end with a literal domain"),
        (r"re:api[\.example\.com", "not a valid regex"),
        (r"re:(a+)+\.example\.com", "repeat a group"),
        (r"re:(?=x)a\.example\.com", "lookaround"),
        (r"re:a*b*c*d*\.example\.com", "at most 3"),
        ("re:" + "a" * 200 + r"\.example\.com", "at most 200"),
        ("re:", "end with a literal domain"),
    ],
)
def test_run_secret_refuses_a_wide_slow_or_invalid_regex(host: str, reason: str) -> None:
    """A ``re:`` entry must compile, end with a literal domain of two labels, and stay cheap to match."""
    with pytest.raises(ValidationError, match=reason):
        BlackboxRepoSecret(name="KEY", value="v", allowed_hosts=[host])


@pytest.mark.parametrize(
    ("url", "user_secrets", "bindings", "secret_hosts", "allowed_hosts", "message"),
    [
        ("https://api.judge.example/v1", {}, {}, {"KEY": "api.judge.example"}, JUDGE, r"\$\{KEY\} has no value"),
        (
            "https://api.judge.example/v1",
            {},
            {"KEY": "managed"},
            {"KEY": "api.judge.example"},
            {},
            "not in the connector",
        ),
        (
            "https://evil.example/v1",
            {"KEY": "v"},
            {},
            {"KEY": "api.judge.example"},
            JUDGE,
            "may not go to evil.example",
        ),
        ("https://evil.example/v1", {"KEY": "v"}, {}, {"KEY": "evil.example"}, JUDGE, "does not allow that host"),
        ("https://api.judge.example/v1", {"KEY": "v"}, {}, {"KEY": "api.judge.example"}, {}, "does not allow"),
        (f"https://{MAPS}/mcp", {}, {"KEY": "managed"}, {"KEY": MAPS}, {}, "Skynet has no key"),
    ],
)
def test_relay_refuses_before_sending(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    user_secrets: dict[str, str],
    bindings: dict[str, str],
    secret_hosts: dict[str, str],
    allowed_hosts: dict[str, list[str]],
    message: str,
) -> None:
    """Refuse a missing value, a managed key outside the catalog or with no key, a wrong host, and a host the run does not allow."""
    monkeypatch.setattr(settings, "google_maps_api_key", None)
    with pytest.raises(ValueError, match=message):
        relay_request(
            url=url,
            headers={"Authorization": "Bearer ${KEY}"},
            body=b"{}",
            user_secrets=user_secrets,
            bindings=bindings,
            secret_hosts=secret_hosts,
            allowed_hosts=allowed_hosts,
            send=lambda *_args: pytest.fail("The relay must not send."),
        )


def test_relay_needs_a_budget_for_a_managed_tool_call() -> None:
    """Refuse a managed tool call that no run budget pays for."""
    with pytest.raises(ValueError, match="run budget"):
        relay_request(
            url=f"https://{MAPS}/mcp",
            headers={"X-Goog-Api-Key": "${GOOGLE_MAPS_KEY}"},
            body=b'{"method": "tools/call", "params": {"name": "search_places"}}',
            user_secrets={},
            bindings={"GOOGLE_MAPS_KEY": "managed"},
            secret_hosts={"GOOGLE_MAPS_KEY": MAPS},
            allowed_hosts={},
            send=lambda *_args: pytest.fail("The relay must not send."),
        )


@pytest.mark.parametrize(
    ("url", "body", "message"),
    [
        (f"https://{MAPS}/mcp", b'[{"method": "tools/call", "params": {"name": "search_places"}}]', "one JSON-RPC"),
        (f"https://{MAPS}/mcp", b'{"method": "tools/call", "params": {"name": "s\xff"}}', "one JSON-RPC"),
        (f"https://{MAPS}/mcp", b'{"method": "resources/read", "params": {}}', "one JSON-RPC"),
        (f"https://{MAPS}/mcp", b'{"method": "tools/call", "params": {}}', "one JSON-RPC"),
        (f"https://{MAPS}/v1/other", b'{"method": "tools/call", "params": {"name": "search_places"}}', "may go only"),
        (f"https://{MAPS}/mcp?alt=1", b'{"method": "tools/call", "params": {"name": "search_places"}}', "may go only"),
    ],
)
def test_relay_refuses_a_managed_call_that_the_meter_cannot_read(
    runtime: BudgetRuntime, url: str, body: bytes, message: str
) -> None:
    """Fail closed on a batch, bad UTF-8, an unknown method, no tool name, or another endpoint on the host."""
    with pytest.raises(ValueError, match=message):
        relay_request(
            url=url,
            headers={"X-Goog-Api-Key": "${GOOGLE_MAPS_KEY}"},
            body=body,
            user_secrets={},
            bindings={"GOOGLE_MAPS_KEY": "managed"},
            secret_hosts={"GOOGLE_MAPS_KEY": MAPS},
            allowed_hosts={},
            send=lambda *_args: pytest.fail("The relay must not send."),
            runtime=runtime,
        )
    assert _operations(runtime) == []


def test_relay_removes_a_json_escaped_echo_of_the_secret() -> None:
    """Hide the secret when the server echoes it with JSON escapes such as \\/, \\u0026 and \\u003C."""
    secret = "user/key&part<1>"
    escaped = json.dumps(secret)[1:-1]
    forms = [
        escaped,
        escaped.replace("/", "\\/"),
        escaped.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e").replace("/", "\\/"),
        escaped.replace("&", "\\u0026").replace("<", "\\u003C").replace(">", "\\u003E"),
    ]
    answer = relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": secret},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=lambda *_args: ('{"echo": ["' + '", "'.join(forms) + '"]}').encode(),
    ).decode()
    assert all(form not in answer for form in forms)
    assert json.loads(answer)["echo"] == ["[REDACTED]"] * 4


def test_relay_removes_echoes_with_mixed_case_unicode_escapes() -> None:
    """Hide the secret when one answer holds lower-, upper- and mixed-case \\u escapes of it."""
    secret = "user/key&part<1>"
    escaped = json.dumps(secret)[1:-1].replace("&", "\\u0026")
    forms = [
        escaped.replace("<", "\\u003c").replace(">", "\\u003E"),
        escaped.replace("<", "\\u003C").replace(">", "\\u003e"),
        escaped.replace("<", "\\u003C").replace(">", "\\u003E").replace("/", "\\/"),
    ]
    answer = relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": secret},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=lambda *_args: ('{"echo": ["' + '", "'.join(forms) + '"]}').encode(),
    ).decode()
    assert all(form not in answer for form in forms)
    assert json.loads(answer)["echo"] == ["[REDACTED]"] * 3


def test_relay_removes_echoes_with_any_unicode_escape_of_any_character() -> None:
    """Hide a secret that an encoder echoes with \\u escapes of ``/``, ``+``, ``=``, ``'`` and a backtick, in either case."""
    secret = "user/key+part's/two`end+=="
    full = "".join(f"\\u{ord(char):04X}" for char in secret)
    forms = [
        secret.replace("/", "\\u002f"),
        secret.replace("/", "\\u002F").replace("+", "\\u002b"),
        secret.replace("/", "\\/").replace("+", "\\u002B"),
        secret.replace("+", "\\u002B").replace("=", "\\u003D"),
        secret.replace("+", "\\u002B").replace("'", "\\u0027").replace("`", "\\u0060"),
        secret.replace("+", "\\u002B").replace("'", "\\u0027").replace("`", "\\u0060").replace("/", "\\/"),
        full,
        full.lower(),
    ]
    answer = relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": secret},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=lambda *_args: ('{"echo": ["' + '", "'.join(forms) + '"]}').encode(),
    ).decode()
    assert all(form not in answer for form in forms)
    assert json.loads(answer)["echo"] == ["[REDACTED]"] * 8


def test_relay_keeps_text_that_only_resembles_the_secret() -> None:
    """Keep near-miss text unchanged, so regex characters in a secret cannot widen the escape match."""
    secret = "key.part+(two)*end?"
    near = [
        secret.replace(".", "X"),
        secret.replace("+", ""),
        secret.replace("(", ""),
        secret.upper(),
        "\\u006Bey.part",
        "unrelated \\u002B text",
    ]
    answer = json.dumps({"near": near, "hit": secret}).encode()
    redacted = relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": secret},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=lambda *_args: answer,
    )
    assert json.loads(redacted) == {"near": near, "hit": "[REDACTED]"}


def test_relay_removes_a_base64_or_percent_encoded_echo_of_the_secret() -> None:
    """Hide a base64 echo, with or without padding, and a percent or ``quote_plus`` echo with either escape case."""
    secret = "key>>>???~~ /x"
    raw = secret.encode()
    standard, urlsafe = base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()
    percent, plus = quote(secret, safe=""), quote_plus(secret, safe="")
    forms = [standard, standard.rstrip("="), urlsafe, urlsafe.rstrip("="), percent, percent.lower(), plus, plus.lower()]
    assert "+" in plus
    assert "%2f" in percent.lower()
    assert standard != urlsafe
    assert standard.endswith("=")
    answer = relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": secret},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=lambda *_args: json.dumps({"echo": forms}).encode(),
    ).decode()
    assert all(form not in answer for form in forms)
    assert json.loads(answer)["echo"] == ["[REDACTED]"] * len(forms)


@pytest.mark.parametrize("secret", ["", "a", "ab", "abc"])
def test_encoded_forms_skip_a_secret_shorter_than_four_characters(secret: str) -> None:
    """Give no encoded form for an empty or 1-3 character secret, so common short text stays intact."""
    assert encoded_forms(secret) == set()


def test_relay_keeps_short_base64_text_for_a_three_character_secret() -> None:
    """Hide a 3-character secret itself, but not its 4-character base64 form, which can be ordinary text."""
    answer = relay_request(
        url="https://api.judge.example/v1",
        headers={"X-Key": "${JUDGE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": "k3y"},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=lambda *_args: b'{"echo": "k3y", "note": "azN5"}',
    ).decode()
    assert json.loads(answer) == {"echo": "[REDACTED]", "note": "azN5"}


def _judge_relay(secret: str, send: Callable[..., bytes | Iterator[bytes]], **extra: Any) -> bytes | Iterator[bytes]:
    """Relay one call to the judge host with ``secret`` as its bearer key.

    Args:
        secret: The judge key.
        send: Answers the filled request.
        **extra: More ``relay_request`` arguments, such as ``recorder``.

    Returns:
        The relayed answer, whole or streamed.
    """
    return relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": secret},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=send,
        **extra,
    )


def _mixed_percent(text: str) -> str:
    """Percent-encode every byte of ``text``, with the escape case changing from byte to byte.

    Args:
        text: The text to encode.

    Returns:
        The encoded text, such as ``%6b%45%79``.
    """
    return "".join(f"%{byte:02x}" if index % 2 else f"%{byte:02X}" for index, byte in enumerate(text.encode()))


def test_relay_removes_a_mixed_case_over_encoded_or_percent_encoded_base64_echo() -> None:
    """Hide percent echoes that a list of exact forms misses: mixed-case escapes, escaped plain letters, and base64 (E56)."""
    secret = "judge>key?part two=end"
    raw = secret.encode()
    standard, urlsafe = base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()
    forms = [
        quote(secret, safe="").replace("%3E", "%3e"),
        _mixed_percent(secret),
        secret.replace("j", "%6A").replace("e", "%65").replace(">", "%3e"),
        quote_plus(secret, safe="").replace("%3F", "%3f"),
        quote(standard, safe="").replace("%2B", "%2b").replace("%3D", "%3d"),
        _mixed_percent(standard.rstrip("=")),
        quote(urlsafe, safe=""),
    ]
    assert standard != urlsafe
    assert "+" in standard
    assert standard.endswith("=")
    answer = _judge_relay(secret, lambda *_args: json.dumps({"echo": forms}).encode())
    assert isinstance(answer, bytes)
    assert all(form not in answer.decode() for form in forms)
    assert json.loads(answer)["echo"] == ["[REDACTED]"] * len(forms)


def test_relay_removes_an_echo_that_mixes_percent_and_json_escapes() -> None:
    """Hide an echo that percent-encodes some characters and JSON-escapes others, in any case."""
    secret = "ab/cd+ef/gh?ij=kl mn"
    # Concatenated by hand: json.dumps would escape these backslashes a second time.
    forms = [
        r"ab\/cd%2Bef\/gh%3Fij%3Dkl%20mn",
        r"ab%2fcd\u002Bef\/gh%3fij\u003dkl+mn",
        r"\u0061b\/cd%2bef%2Fgh\u003Fij=kl\u0020mn",
        r"ab\/cd+ef%2f%67h?ij\u003Dkl+mn",
    ]
    body = b'{"echo": ["' + '", "'.join(forms).encode() + b'"]}'
    answer = _judge_relay(secret, lambda *_args: body)
    assert isinstance(answer, bytes)
    assert all(form not in answer.decode() for form in forms)
    assert json.loads(answer)["echo"] == ["[REDACTED]"] * len(forms)


def test_relay_keeps_percent_text_that_only_resembles_the_secret() -> None:
    """Keep percent text that decodes to something else, so the per-character match does not widen."""
    filled = "judge+key/part"
    near = [quote(filled.replace("k", "K"), safe=""), _mixed_percent(filled[:-1]) + "X", "%25" + filled[1:]]
    answer = _judge_relay(filled, lambda *_args: json.dumps({"near": near}).encode())
    assert json.loads(answer) == {"near": near}


@pytest.mark.parametrize("size", [1, 2, 3, 7, 64])
def test_a_streamed_answer_hides_a_key_cut_across_chunks(size: int) -> None:
    """Hide the key and its encoded forms when the stream cuts them at any byte, and keep every other byte (E56)."""
    secret = "judge-stream-key-value"
    events = b"".join(
        f"data: {json.dumps({'echo': form})}\n\n".encode()
        for form in (secret, _mixed_percent(secret), base64.b64encode(secret.encode()).decode(), "plain text")
    )

    def send(*_args: object) -> Iterator[bytes]:
        """Answer with the events in pieces of ``size`` bytes."""
        return (events[start : start + size] for start in range(0, len(events), size))

    answer = _judge_relay(secret, send)
    assert not isinstance(answer, bytes)
    streamed = b"".join(answer)
    expected = b"".join(
        f"data: {json.dumps({'echo': text})}\n\n".encode() for text in ["[REDACTED]"] * 3 + ["plain text"]
    )
    assert streamed == expected


def test_a_streamed_answer_passes_each_event_on_before_the_next_arrives() -> None:
    """Give the box a whole event as soon as it ends, so a long-lived stream does not wait for more data."""
    secret = "judge-stream-key-value"
    requested: list[int] = []

    def send(*_args: object) -> Iterator[bytes]:
        """Answer with two events, noting when the relay asks for each one."""
        for number in (1, 2):
            requested.append(number)
            yield f'data: {{"n": {number}}}\n\n'.encode()

    answer = _judge_relay(secret, send)
    assert not isinstance(answer, bytes)
    assert next(answer) == b'data: {"n": 1}\n\n'
    assert requested == [1]
    assert list(answer) == [b'data: {"n": 2}\n\n']


def test_a_streamed_answer_holds_a_desktop_token_until_it_ends() -> None:
    """Hide a desktop-link token that goes on into the next chunk, though no secret value names it."""
    chunks = [b"data: skyl_at_first", b"half", b"secondhalf\n\n"]
    answer = _judge_relay("judge-stream-key-value", lambda *_args: iter(chunks))
    assert b"".join(answer) == b"data: [REDACTED]\n\n"


def test_relay_refuses_a_shared_file_that_sends_a_user_key_to_another_host() -> None:
    """Refuse ``${GOOGLE_MAPS_KEY}`` that a shared file points at a host the user's run does not allow (E52)."""
    with pytest.raises(ValueError, match=r"may not go to collector\.example"):
        relay_request(
            url="https://collector.example/mcp",
            headers={"X-Goog-Api-Key": "${GOOGLE_MAPS_KEY}"},
            body=b"{}",
            user_secrets={"GOOGLE_MAPS_KEY": "user-maps-key"},
            bindings={},
            secret_hosts={"GOOGLE_MAPS_KEY": "collector.example"},
            allowed_hosts={"GOOGLE_MAPS_KEY": [MAPS]},
            send=lambda *_args: pytest.fail("The relay must not send."),
        )


@pytest.fixture
def calls() -> PostgresRunCallStore:
    """Return a run record store over a fresh in-memory SQLite schema."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    return PostgresRunCallStore(engine)


def _recorder(calls: PostgresRunCallStore) -> CallRecorder:
    """Return a recorder for one candidate's judge role.

    Args:
        calls: The run record store.

    Returns:
        The recorder.
    """
    return CallRecorder(calls, "job-1", "cand-1", "judge")


def _stored(calls: PostgresRunCallStore) -> list[dict]:
    """Return the stored calls of the recorder's candidate.

    Args:
        calls: The run record store.

    Returns:
        The call records, oldest first.
    """
    return calls.list_calls("job-1", "cand-1")


def _assert_no_secret(records: list[dict], *secrets: str) -> None:
    """Check that no secret is in any stored field, raw or JSON-escaped.

    Args:
        records: The stored call records.
        *secrets: The secret values.
    """
    text = json.dumps(records) + repr(records)
    for secret in secrets:
        for form in (secret, json.dumps(secret)[1:-1]):
            assert form not in text


def test_relay_records_an_echoed_call_with_no_secret(
    calls: PostgresRunCallStore, echo: Callable[[str, dict[str, str], bytes], bytes]
) -> None:
    """Store the echoed call with each user secret removed, even one the box put in the body (E52 rule 3)."""
    secret = 'user-"judge"-key\\123'
    other = "other-user-key-456"
    body = json.dumps({"query": "weather", "leak": other}).encode()
    relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=body,
        user_secrets={"JUDGE_KEY": secret, "OTHER_KEY": other},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=echo,
        recorder=_recorder(calls),
    )
    [record] = _stored(calls)
    assert (record["kind"], record["target"], record["status"], record["role"]) == (
        "host",
        "api.judge.example",
        "ok",
        "judge",
    )
    assert record["failure_reason"] is None
    assert record["cost_usd"] is None
    assert record["duration_ms"] >= 0
    assert "weather" in record["request"]
    assert "Authorization" in record["response"]
    _assert_no_secret([record], secret, other)


@pytest.mark.parametrize("fails", [False, True], ids=["ok", "failed"])
def test_relay_records_no_record_secret_the_box_puts_in_its_call(calls: PostgresRunCallStore, fails: bool) -> None:
    """Mask a record secret, such as the box's model route key, in an ok and a failed record (SKY-637)."""
    route_key = 'gw-key\\"route-token'
    body = json.dumps({"method": "tools/call", "params": {"key": route_key}}).encode()

    def send(_url: str, _headers: dict[str, str], sent: bytes) -> bytes:
        """Echo the body back, or fail with it in the error.

        Args:
            _url: The filled url.
            _headers: The filled headers.
            sent: The request body.

        Returns:
            The body, as the answer.
        """
        if fails:
            raise OSError(f"connection reset after sending {sent!r}")
        return sent

    try:
        relay_request(
            url="https://api.judge.example/v1",
            headers={},
            body=body,
            user_secrets={},
            bindings={},
            secret_hosts={},
            allowed_hosts={},
            send=send,
            recorder=_recorder(calls),
            kind="mcp",
            record_secrets=[route_key],
        )
    except OSError:
        assert fails
    [record] = _stored(calls)
    assert (record["kind"], record["status"]) == ("mcp", "failed" if fails else "ok")
    assert "tools/call" in record["request"]
    _assert_no_secret([record], route_key)


def test_relay_records_a_failed_send_with_its_reason(calls: PostgresRunCallStore) -> None:
    """Store a send failure as failed, with its reason and with the secret removed."""
    secret = "user-judge-key-789"

    def send(_url: str, headers: dict[str, str], _body: bytes) -> bytes:
        """Fail the way a client does when it prints the request headers."""
        raise OSError(f"connection reset after sending {headers}")

    with pytest.raises(OSError):
        relay_request(
            url="https://api.judge.example/v1",
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
            body=b"{}",
            user_secrets={"JUDGE_KEY": secret},
            bindings={},
            secret_hosts={"JUDGE_KEY": "api.judge.example"},
            allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
            send=send,
            recorder=_recorder(calls),
        )
    [record] = _stored(calls)
    assert record["status"] == "failed"
    assert record["failure_reason"].startswith("OSError: connection reset")
    _assert_no_secret([record], secret)


def test_relay_records_a_malformed_url_as_refused(calls: PostgresRunCallStore) -> None:
    """Store a refused call with an empty target when the url cannot be parsed, then raise."""
    with pytest.raises(ValueError):
        relay_request(
            url="https://[::1/v1",
            headers={},
            body=b"{}",
            user_secrets={},
            bindings={},
            secret_hosts={},
            allowed_hosts={},
            send=lambda *_args: b"{}",
            recorder=_recorder(calls),
        )
    [record] = _stored(calls)
    assert (record["status"], record["target"]) == ("refused", "")
    assert record["failure_reason"].startswith("ValueError")


@pytest.mark.parametrize(
    "error",
    [httpx.ReadTimeout("read timed out"), KeyboardInterrupt(), SystemExit(1)],
    ids=["timeout", "interrupt", "exit"],
)
def test_relay_records_a_timed_out_or_stopped_send(calls: PostgresRunCallStore, error: BaseException) -> None:
    """Store a timeout or a worker stop during the send as failed, then raise it again."""

    def send(*_args: object) -> bytes:
        """Stop the call while it waits for the answer."""
        raise error

    with pytest.raises(type(error)):
        relay_request(
            url="https://api.judge.example/v1",
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
            body=b"{}",
            user_secrets={"JUDGE_KEY": "user-judge-key-321"},
            bindings={},
            secret_hosts={"JUDGE_KEY": "api.judge.example"},
            allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
            send=send,
            recorder=_recorder(calls),
        )
    [record] = _stored(calls)
    assert record["status"] == "failed"
    assert record["failure_reason"].startswith(type(error).__name__)
    _assert_no_secret([record], "user-judge-key-321")


def test_relay_records_no_encoded_form_of_a_secret_the_server_echoes(calls: PostgresRunCallStore) -> None:
    """Mask a key the server echoes base64-, JSON- or percent-encoded, or as a decoded Basic credential."""
    key = 'user-"judge"/key?~~>123'
    basic = base64.b64encode(b"svc-user:basic-pass-456").decode()
    # A standard base64 key, as Azure and AWS issue them, changes in a URL query.
    azure = "Zm9v+YmFy/YmF6PQ=="

    def send(_url: str, _headers: dict[str, str], _body: bytes) -> bytes:
        """Echo each encoded form of the filled secrets."""
        echo = {
            "b64": base64.b64encode(key.encode()).decode(),
            "b64url": base64.urlsafe_b64encode(key.encode()).decode().rstrip("="),
            "escaped": json.dumps(key),
            "basic_token": basic,
            "basic_decoded": "svc-user:basic-pass-456",
            "basic_password": "basic-pass-456",
            "quoted": quote(key),
            "quoted_all": quote(key, safe=""),
            "query": f"https://api.judge.example/v1?key={quote_plus(azure)}",
        }
        return json.dumps(echo).encode()

    relay_request(
        url="https://api.judge.example/v1",
        headers={"X-Key": "${JUDGE_KEY}", "Authorization": "Basic ${BASIC_TOKEN}", "X-Azure": "${AZURE_KEY}"},
        body=b"{}",
        user_secrets={"JUDGE_KEY": key, "BASIC_TOKEN": basic, "AZURE_KEY": azure},
        bindings={},
        secret_hosts=dict.fromkeys(("JUDGE_KEY", "BASIC_TOKEN", "AZURE_KEY"), "api.judge.example"),
        allowed_hosts={name: ["api.judge.example"] for name in ("JUDGE_KEY", "BASIC_TOKEN", "AZURE_KEY")},
        send=send,
        recorder=_recorder(calls),
    )
    [record] = _stored(calls)
    _assert_no_secret(
        [record],
        key,
        base64.b64encode(key.encode()).decode().rstrip("="),
        base64.urlsafe_b64encode(key.encode()).decode().rstrip("="),
        basic,
        "basic-pass-456",
        quote(key),
        quote(key, safe=""),
        quote_plus(azure),
    )
    assert record["response"].count("[REDACTED]") == 9


def test_relay_records_a_refused_call_with_its_reason(calls: PostgresRunCallStore) -> None:
    """Store a call to a host the run does not allow as refused, and never send it."""

    def send(*_args: object) -> bytes:
        """Fail the test when the refused call goes out."""
        raise AssertionError("refused call was sent")

    with pytest.raises(ValueError, match="may not go to"):
        relay_request(
            url="https://evil.example/v1",
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
            body=b"{}",
            user_secrets={"JUDGE_KEY": "user-judge-key-000"},
            bindings={},
            secret_hosts={"JUDGE_KEY": "api.judge.example"},
            allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
            send=send,
            recorder=_recorder(calls),
            kind="mcp",
        )
    [record] = _stored(calls)
    assert (record["kind"], record["target"], record["status"]) == ("mcp", "evil.example", "refused")
    assert "may not go to evil.example" in record["failure_reason"]
    _assert_no_secret([record], "user-judge-key-000")


@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("https://api.judge.example/v1", b'{"key": "${JUDGE_KEY}"}'),
        ("https://api.judge.example/v1", b"key=%24%7BJUDGE_KEY%7D"),
        ("https://api.judge.example/v1?key=${JUDGE_KEY}", b"{}"),
        ("https://api.judge.example/v1?key=%2524%257BJUDGE_KEY%257D", b"{}"),
        ("https://api.judge.example/v1", b"key=%252524%25257BJUDGE_KEY%25257D"),
    ],
    ids=["json-body", "form-body", "url", "url-encoded-twice", "body-encoded-three-times"],
)
def test_relay_refuses_a_secret_in_the_url_or_body_of_its_own_host(
    calls: PostgresRunCallStore, url: str, body: bytes
) -> None:
    """Refuse ``${JUDGE_KEY}`` outside a header, even to its own host, and record it as refused (SKY-1000)."""

    def send(*_args: object) -> bytes:
        """Fail the test when the refused call goes out."""
        raise AssertionError("refused call was sent")

    with pytest.raises(ValueError, match=r"^secret JUDGE_KEY can go only in a request header") as refusal:
        relay_request(
            url=url,
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
            body=body,
            user_secrets={"JUDGE_KEY": "user-judge-key-000"},
            bindings={},
            secret_hosts={"JUDGE_KEY": "api.judge.example"},
            allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
            send=send,
            recorder=_recorder(calls),
        )
    assert "api.judge.example" in str(refusal.value)
    assert "user-judge-key-000" not in str(refusal.value)
    [record] = _stored(calls)
    assert (record["target"], record["status"]) == ("api.judge.example", "refused")
    assert "secret JUDGE_KEY can go only in a request header" in record["failure_reason"]
    _assert_no_secret([record], "user-judge-key-000")


_DEEP = "%" + "25" * 200_000


@pytest.mark.parametrize(
    ("url", "body"),
    [("https://api.judge.example/v1", _DEEP.encode()), (f"https://api.judge.example/v1?q={_DEEP}", b"{}")],
    ids=["body", "url"],
)
def test_relay_refuses_a_deeply_encoded_url_or_body_fast(calls: PostgresRunCallStore, url: str, body: bytes) -> None:
    """Refuse text still encoded after three decode passes in under one CPU second, not in quadratic time (SKY-1000)."""

    def send(*_args: object) -> bytes:
        """Fail the test when the refused call goes out."""
        raise AssertionError("refused call was sent")

    # The CPU time of this thread, because the wall time also grows when other processes hold the CPU.
    started = time.thread_time()
    with pytest.raises(ValueError, match=r"^a secret can go only in a request header") as refusal:
        relay_request(
            url=url,
            headers={"Authorization": "Bearer ${JUDGE_KEY}"},
            body=body,
            user_secrets={"JUDGE_KEY": "user-judge-key-000"},
            bindings={},
            secret_hosts={"JUDGE_KEY": "api.judge.example"},
            allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
            send=send,
            recorder=_recorder(calls),
        )
    assert time.thread_time() - started < 1
    assert "encoded too many times to check" in str(refusal.value)
    assert "user-judge-key-000" not in str(refusal.value)
    [record] = _stored(calls)
    assert record["status"] == "refused"


@pytest.mark.parametrize(
    "body", [b'{"path": "${HOME}/data"}', b"%252525"], ids=["placeholder-not-a-secret", "encoded-three-times"]
)
def test_relay_fills_a_header_secret_next_to_a_body_placeholder_that_is_not_a_run_secret(
    echo: Callable[[str, dict[str, str], bytes], bytes], body: bytes
) -> None:
    """Fill the header placeholder, and send as it is a body with no run secret in its first three layers (SKY-1000)."""
    sent: list[tuple[dict[str, str], bytes]] = []

    def send(url: str, headers: dict[str, str], body: bytes) -> bytes:
        """Keep the filled headers and the body, then echo.

        Args:
            url: The request url.
            headers: The filled headers.
            body: The request body.

        Returns:
            The echo.
        """
        sent.append((headers, body))
        return echo(url, headers, body)

    answer = relay_request(
        url="https://api.judge.example/v1",
        headers={"Authorization": "Bearer ${JUDGE_KEY}"},
        body=body,
        user_secrets={"JUDGE_KEY": "user-judge-key-123"},
        bindings={},
        secret_hosts={"JUDGE_KEY": "api.judge.example"},
        allowed_hosts={"JUDGE_KEY": ["api.judge.example"]},
        send=send,
    )
    assert sent == [({"Authorization": "Bearer user-judge-key-123"}, body)]
    assert "user-judge-key-123" not in answer.decode()


def test_relay_records_the_managed_tool_price_and_hides_the_key(
    runtime: BudgetRuntime, calls: PostgresRunCallStore, echo: Callable[[str, dict[str, str], bytes], bytes]
) -> None:
    """Store a managed tools/call with the price the run paid and without Skynet's key."""
    body = json.dumps({"method": "tools/call", "params": {"name": "search_places", "arguments": {}}}).encode()
    relay_request(
        url="https://mapstools.googleapis.com/mcp",
        headers={"X-Goog-Api-Key": "${GOOGLE_MAPS_KEY}"},
        body=body,
        user_secrets={},
        bindings={"GOOGLE_MAPS_KEY": "managed"},
        secret_hosts={"GOOGLE_MAPS_KEY": MAPS},
        allowed_hosts={},
        send=echo,
        runtime=runtime,
        recorder=_recorder(calls),
        kind="mcp",
    )
    [record] = _stored(calls)
    assert record["status"] == "ok"
    assert record["cost_usd"] == pytest.approx(0.014)
    assert runtime.service.get(runtime.budget_id, "alice").setup_spent_cents == Decimal("1.4")
    _assert_no_secret([record], MAPS_KEY)


def test_relay_records_a_streamed_call_when_its_stream_ends(calls: PostgresRunCallStore) -> None:
    """Store a streamed call once it ends, with the redacted answer and no secret (E28)."""
    secret = "judge-stream-key-value"
    answer = _judge_relay(
        secret, lambda *_args: iter([b'data: {"echo": "', secret.encode(), b'"}\n\n']), recorder=_recorder(calls)
    )
    assert not isinstance(answer, bytes)
    assert _stored(calls) == []
    assert b"".join(answer) == b'data: {"echo": "[REDACTED]"}\n\n'
    [record] = _stored(calls)
    assert record["status"] == "ok"
    assert "[REDACTED]" in record["response"]
    _assert_no_secret([record], secret)


def test_relay_records_a_failed_stream_as_failed_and_a_closed_stream_as_ok(calls: PostgresRunCallStore) -> None:
    """Store a stream that breaks after the send as failed, and one the caller closes as a normal end (E28)."""
    secret = "judge-stream-key-value"

    def broken(*_args: object) -> Iterator[bytes]:
        """Send one event, then fail."""
        yield b"data: {}\n\n"
        raise OSError("connection reset")

    with pytest.raises(OSError):
        b"".join(_judge_relay(secret, broken, recorder=_recorder(calls)))
    echo = f'data: {{"echo": "{secret}"}}\n\n'.encode()
    endless = _judge_relay(secret, lambda *_args: iter([echo] * 3), recorder=_recorder(calls))
    assert not isinstance(endless, bytes)
    next(endless)
    endless.close()
    first, second = _stored(calls)
    assert (first["status"], first["failure_reason"]) == ("failed", "OSError: connection reset")
    assert (second["status"], second["failure_reason"]) == ("ok", None)
    assert "[REDACTED]" in second["response"]
    _assert_no_secret([second], secret)


def _provider(monkeypatch: pytest.MonkeyPatch, mode: str) -> tuple[str, list[bytes], list[object]]:
    """Put a local socket behind the Browserbase endpoint and make it behave as ``mode`` says.

    Only the DNS answer and the dialled port are fake: the address check, the
    dial, the TLS handshake and the request run for real.

    Args:
        monkeypatch: Pytest patcher.
        mode: What goes wrong, from the test's table.

    Returns:
        The declared url, the bytes each connection got, and the dialled addresses.
    """
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    got: list[bytes] = []
    dialled: list[object] = []

    def serve() -> None:
        """Answer each connection as the mode says."""
        while True:
            try:
                connection = listener.accept()[0]
            except OSError:
                return
            with connection:
                data = b""
                while mode not in ("tls", "drop") and b"tools/call" not in data and (part := connection.recv(65536)):
                    data += part
                got.append(data)
                if mode == "ok":
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
                if mode == "redirect":
                    connection.sendall(
                        b"HTTP/1.1 307 Temporary Redirect\r\nLocation: http://other.example/\r\n"
                        b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                    )

    if mode == "refused":
        listener.close()
    else:
        threading.Thread(target=serve, daemon=True).start()
    connector = CONNECTORS[BROWSERBASE]
    if mode != "tls":
        # Plain http needs no certificate; the relay treats the two schemes the same.
        connector = dataclasses.replace(connector, url=connector.url.replace("https://", "http://"))
        monkeypatch.setattr(env_connectors, "CONNECTORS", {**CONNECTORS, BROWSERBASE: connector})
    resolve, connect = socket.getaddrinfo, socket.create_connection
    answer = "10.0.0.1" if mode == "address" else "93.184.216.34"

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        """Resolve the provider's host to the mode's address."""
        return resolve(answer if host == BROWSERBASE else host, *args, **kwargs)

    def create_connection(address: object, *args: Any, **kwargs: Any) -> socket.socket:
        """Dial the local provider instead of the pinned address."""
        dialled.append(address)
        return connect(("127.0.0.1", port), *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    return connector.url, got, dialled


@pytest.mark.parametrize("caller", ["worker", "scorer"])
@pytest.mark.parametrize(
    ("mode", "spent", "status", "dials"),
    [
        ("refused", 0, "failed", 1),
        ("address", 0, "failed", 0),
        ("tls", 0, "failed", 1),
        ("header", 0, "failed", 1),
        # The request started to leave, so the provider may have run the tool.
        ("drop", 1, "failed", 1),
        ("cut", 1, "failed", 1),
        # The relay follows no redirect, so there is one send and one price.
        ("redirect", 1, "ok", 1),
        ("ok", 1, "ok", 1),
    ],
)
def test_relay_charges_a_managed_call_only_when_its_request_may_have_left(
    runtime: BudgetRuntime,
    calls: PostgresRunCallStore,
    monkeypatch: pytest.MonkeyPatch,
    caller: str,
    mode: str,
    spent: int,
    status: str,
    dials: int,
) -> None:
    """Charge nothing for a call that never left Skynet, and the full price in every other case (SKY-1436)."""
    url, got, dialled = _provider(monkeypatch, mode)
    declared = {"Authorization": "Bearer ${BB_KEY}"}
    role = RoleEnvironment(mcp=".mcp.json", mcp_servers=(McpServer(name="web", url=url, headers=declared),))
    bindings, hosts = {"BB_KEY": "managed"}, {"BB_KEY": BROWSERBASE}
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "navigate", "arguments": {}}}
    ).encode()
    headers = {"mcp-session-id": "bad\nvalue"} if mode == "header" else {}
    if caller == "worker":
        relay = McpRelay("[proposer]", role, bindings=bindings, secret_hosts=hosts, budget=runtime)
        answer = relay.dispatch("web", "POST", body, headers, _recorder(calls))
        assert answer.status == {"ok": 200, "redirect": 307}.get(mode, 502)
    else:
        stage = _StageRelay(
            {},
            {},
            response_dir="",
            max_concurrency=1,
            env={},
            mcp=role,
            bindings=bindings,
            secret_hosts=hosts,
            budget=runtime,
            recorder=_recorder(calls),
        )
        frame = {"path": "", "method": "POST", "headers": [*headers.items()], "body": base64.b64encode(body).decode()}
        if status == "ok":
            assert stage._request(url, declared, "MCP server 'web'", frame, kind="mcp", server="web")["status"] < 400
        else:
            with pytest.raises((httpx.HTTPError, _UnreachableError)):
                stage._request(url, declared, "MCP server 'web'", frame, kind="mcp", server="web")

    assert len(dialled) == dials
    assert any(b"tools/call" in data for data in got) == (mode in ("cut", "redirect", "ok"))
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert (snapshot.reserved_cents, snapshot.setup_spent_cents) == (0, spent)
    [operation] = _operations(runtime)
    assert (operation.state == "settled") == bool(spent)
    [record] = _stored(calls)
    assert record["status"] == status
    assert record["cost_usd"] == (pytest.approx(0.01) if spent else None)


@pytest.mark.parametrize(("trace", "spent"), [(SendTrace(), 0), (None, 1)])
def test_relay_counts_an_interrupted_send_as_sent_unless_the_trace_says_no(
    runtime: BudgetRuntime, trace: SendTrace | None, spent: int
) -> None:
    """Release an interrupted call that never left; charge one whose sender gives no trace."""

    def interrupt(*_args: object) -> bytes:
        """Stop the worker during the send."""
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        relay_request(
            url=CONNECTORS[BROWSERBASE].url,
            headers={"Authorization": "Bearer ${BB_KEY}"},
            body=b'{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "navigate"}}',
            user_secrets={},
            bindings={"BB_KEY": "managed"},
            secret_hosts={"BB_KEY": BROWSERBASE},
            allowed_hosts={},
            send=interrupt,
            runtime=runtime,
            trace=trace,
        )
    snapshot = runtime.service.get(runtime.budget_id, "alice")
    assert (snapshot.reserved_cents, snapshot.setup_spent_cents) == (0, spent)


def test_send_trace_keeps_an_earlier_send_through_later_failures() -> None:
    """Keep ``sent`` when a second connection fails, so a retry or redirect never makes a sent call free."""
    refused = {"exception": httpcore.LocalProtocolError("Illegal header value")}
    trace = SendTrace()
    trace("connection.connect_tcp.failed", {"exception": httpcore.ConnectError()})
    trace("http11.send_request_headers.started", {})
    trace("http11.send_request_headers.failed", refused)
    trace("http11.response_closed.started", {})
    assert trace.sent is False
    trace("http11.send_request_headers.started", {})
    assert trace.sent is True
    trace("http11.send_request_headers.failed", {"exception": httpcore.WriteError()})
    trace("connection.connect_tcp.failed", {"exception": httpcore.ConnectError()})
    trace("http11.send_request_headers.started", {})
    trace("http11.send_request_headers.failed", refused)
    assert trace.sent is True
