"""Catalog the Skynet-keyed hosted MCP connectors and meter each of their tool calls.

Each connector is a hosted MCP server, keyed by its host. The parent gateway holds
Skynet's provider key and reaches the server through ``McpToolsBroker``; the box
gets only a scoped route token. Every tool call reserves and settles a fixed
per-call price in the run budget before and after the provider sees it.

:func:`relay_request` is the one parent path for a repository's ``[services]`` and
role ``.mcp.json`` http calls: it fills each ``${NAME}`` placeholder with the
user's secret or, for a managed binding, Skynet's key for that host, and removes
every filled value from the answer. With a recorder it also writes the call into
the run record (E28), with every secret it could carry removed (E52 rule 3).
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from collections.abc import Callable, Collection, Generator, Iterable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, quote_plus, unquote_plus, urlsplit

import httpcore

from ..config import settings
from ..models.blackbox import secret_host_matches
from .credential_safety import DESKTOP_LINK_TOKEN_RE, REDACTED_CREDENTIAL, credential_fragments
from .mcp_broker import ToolCall
from .operation_pricing import ChargePolicy, operation_quote
from .runtime import BudgetRuntime, PaidResult

if TYPE_CHECKING:
    # scoped_relay imports this module, so the recorder type is for type checks only.
    from ..worker.scoped_relay import CallRecorder

CONNECTOR_PRICE_VERSION = "env-connectors-2026-11-06"
# The base64 form of a 1-3 character secret is 2-4 common characters; hiding it would mangle unrelated answer text.
_MIN_ENCODED_FRAGMENT = 4
_PERCENT_ESCAPE = re.compile(r"%[0-9A-F]{2}")
_REDACTED = REDACTED_CREDENTIAL.encode()
_DESKTOP_LINK_TOKEN = re.compile(DESKTOP_LINK_TOKEN_RE.pattern.encode())
CONNECTOR_COST_KIND = "tool"
# The usage markup covers OpenRouter's credit fee. Skynet pays these vendors directly, so a call costs its list price.
_CONNECTOR_POLICY = ChargePolicy("managed_model", model_markup=Decimal(1))
# Payload key listing the owner's OAuth MCP connections, by name, that a run asks for.
CONNECTORS_KEY = "env_connectors"
# Payload key carrying each connector's scoped route; only the parent gateway writes it.
CONNECTOR_ROUTES_KEY = "_skynet_connector_routes"
# A secret binding: the user's own value (BYOK), or Skynet's key for the host.
USER_BINDING = "user"
MANAGED_BINDING = "managed"
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# Each pass decodes one layer; an unbounded loop let a box stall the worker with "%2525..." (SKY-1000).
_DECODE_PASSES = 3


@dataclass(frozen=True)
class Connector:
    """Describe one hosted MCP connector, its parent-held key and its per-call prices."""

    name: str
    url: str
    key_setting: str
    # Allowed tool names and the provider USD charged for one call; a call settles at this ceiling.
    tools: Mapping[str, Decimal]
    price_source: str

    @property
    def host(self) -> str:
        """Return the connector's host, the catalog key."""
        return urlsplit(self.url).hostname or ""


CONNECTORS: Mapping[str, Connector] = {
    connector.host: connector
    for connector in (
        Connector(
            name="maps",
            url="https://mapstools.googleapis.com/mcp",
            key_setting="google_maps_api_key",
            # Pro SKU ($14 per 1000) bounds search and routes; weather is always Essentials ($7 per 1000).
            tools={
                "search_places": Decimal("0.014"),
                "compute_routes": Decimal("0.014"),
                "lookup_weather": Decimal("0.007"),
            },
            price_source="https://developers.google.com/maps/ai/grounding-lite",
        ),
        Connector(
            name="browser",
            url="https://mcp.browserbase.com/mcp",
            key_setting="browserbase_api_key",
            # Browser hours cost $0.12; each step bounds about five minutes of session time.
            tools={
                "start": Decimal("0.02"),
                "navigate": Decimal("0.01"),
                "act": Decimal("0.01"),
                "observe": Decimal("0.01"),
                "extract": Decimal("0.01"),
                "end": Decimal(0),
            },
            price_source="https://www.browserbase.com/pricing",
        ),
    )
}


def _connector_key(connector: Connector) -> str | None:
    """Read Skynet's provider key for a connector from config.

    Args:
        connector: Catalog entry naming its settings field.

    Returns:
        The key, or None when config does not hold one.
    """
    secret = getattr(settings, connector.key_setting, None)
    value = secret.get_secret_value() if secret is not None else ""
    return value.strip() or None


def tool_meter(
    runtime: BudgetRuntime, connector: Connector
) -> Callable[[str, Mapping[str, Any], ToolCall], dict[str, Any]]:
    """Bind per-call budget metering for one connector's broker.

    Args:
        runtime: The run budget that pays for each call.
        connector: Catalog entry whose per-call prices apply.

    Returns:
        A hook that reserves a call's price, runs the call and settles the price.
    """

    def meter(tool: str, arguments: Mapping[str, Any], call: ToolCall) -> dict[str, Any]:
        """Reserve, dispatch and settle one tool call in the run budget.

        Args:
            tool: Allowed tool name.
            arguments: The guest's tool arguments, bound into the quote fingerprint.
            call: The physical provider call; its `sent` flag marks the remote request.

        Returns:
            The provider's tool result.

        Raises:
            ValueError: When the tool has no catalog price.
        """
        if tool not in connector.tools:
            raise ValueError("The requested MCP tool is outside the selected roster.")
        price = connector.tools[tool]
        evidence = {
            "provider": connector.name,
            "tool": tool,
            "provider_usd": str(price),
            "source": connector.price_source,
            "price_version": CONNECTOR_PRICE_VERSION,
        }
        policy = _CONNECTOR_POLICY
        quote = operation_quote(
            {"connector": connector.name, "tool": tool, "arguments": dict(arguments)}, price, policy, evidence
        )
        failures: list[BaseException] = []

        def dispatch() -> PaidResult[dict[str, Any] | None]:
            """Run the call once and settle its price unless it failed before the send.

            Returns:
                The settled price with the tool result or failure, or a refusal when the
                call failed before the broker sent the tool request.
            """
            try:
                return PaidResult(call(), price, evidence)
            except BaseException as error:
                failures.append(error)
                if not call.sent:
                    return PaidResult(None, None, {**evidence, "failure": type(error).__name__}, refused=True)
                # The provider may have run the tool (for example a read timeout or an
                # interrupt), and connectors have no usage reconciler, so the ceiling settles.
                failure = type(error).__name__ if isinstance(error, Exception) else "interrupted"
                return PaidResult(None, price, {**evidence, "failure": failure})

        result = runtime.execute(
            quote,
            policy,
            dispatch,
            operation_key=f"tool:{connector.name}:{uuid.uuid4().hex}",
            cost_kind=CONNECTOR_COST_KIND,
            role=connector.name,
        )
        if failures:
            raise failures[0]
        return result

    return meter


def managed_key_host(host: str) -> bool:
    """Tell whether Skynet holds a configured key for a host (E50).

    Args:
        host: A url host, any case, with or without a trailing dot.

    Returns:
        True when the host is in the catalog and config holds its key.
    """
    connector = CONNECTORS.get(host.rstrip(".").lower())
    return connector is not None and _connector_key(connector) is not None


def resolve_secrets(
    names: tuple[str, ...] | list[str],
    host: str,
    user_secrets: Mapping[str, str],
    bindings: Mapping[str, str],
) -> dict[str, str]:
    """Pick the value for each secret one request to ``host`` uses (E50).

    A missing binding means ``user``. A managed binding takes Skynet's key for
    the host, and only a catalog host has one.

    Args:
        names: The secret names the request's headers use.
        host: The request's host.
        user_secrets: The run's own secret values, by name.
        bindings: ``user`` or ``managed`` for each secret name.

    Returns:
        The value for each name.

    Raises:
        ValueError: When a user secret has no value, or a managed secret's host
            is not in the catalog or has no key in config. The message names the
            secret, never a value.
    """
    connector = CONNECTORS.get(host.rstrip(".").lower())
    values: dict[str, str] = {}
    for name in names:
        if bindings.get(name, USER_BINDING) == MANAGED_BINDING:
            if connector is None:
                raise ValueError(
                    f"${{{name}}} uses a Skynet key, but {host} is not in the connector catalog."
                    " Bind it to your own key instead."
                )
            key = _connector_key(connector)
            if key is None:
                raise ValueError(f"${{{name}}} uses a Skynet key, but Skynet has no key for {host}.")
            values[name] = key
        elif user_secrets.get(name):
            values[name] = user_secrets[name]
        else:
            raise ValueError(f"${{{name}}} has no value. Add the secret {name} to the run.")
    return values


def _fill(text: str, values: Mapping[str, str]) -> str:
    """Replace each ``${NAME}`` in a header value with its resolved value.

    Args:
        text: A header value from the repository.
        values: The resolved value for each name.

    Returns:
        The filled value.
    """
    return _PLACEHOLDER.sub(lambda match: values[match.group(1)], text)


_FREE_METHODS = frozenset({"initialize", "ping", "tools/list"})


def _managed_call(body: bytes) -> tuple[str, dict[str, Any]] | None:
    """Return the tool and arguments of a managed ``tools/call``, or None for a free request.

    A managed request carries Skynet's key, so it fails closed: anything the
    meter cannot read (a batch, bad UTF-8, an unknown method) is refused, not
    sent unmetered.

    Args:
        body: The request body the box sent.

    Returns:
        The tool and its arguments for a ``tools/call``, or None for
        ``initialize``, ``ping``, ``tools/list`` and notifications.

    Raises:
        ValueError: When the body is not one JSON-RPC request of those kinds.
    """
    refusal = "A call with a Skynet key must be one JSON-RPC tools/call, tools/list, initialize, ping or notification."
    try:
        message = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise ValueError(refusal) from error
    method = message.get("method") if isinstance(message, dict) else None
    if not isinstance(method, str):
        # The relay's callers turn ValueError into the refusal the box sees.
        raise ValueError(refusal)  # noqa: TRY004
    if method in _FREE_METHODS or method.startswith("notifications/"):
        return None
    params = message.get("params")
    if method != "tools/call" or not isinstance(params, dict) or not isinstance(params.get("name"), str):
        raise ValueError(refusal)
    arguments = params.get("arguments")
    return params["name"], arguments if isinstance(arguments, dict) else {}


def _same_endpoint(url: str, connector: Connector) -> bool:
    """Return whether a url is the connector's own endpoint, so a managed key reaches no other path.

    Args:
        url: The declared url.
        connector: The catalog entry for the url's host.

    Returns:
        True when the scheme, host and path match, with no query.
    """
    given, own = urlsplit(url), urlsplit(connector.url)
    return (
        given.scheme == own.scheme
        and (given.hostname or "").rstrip(".").lower() == connector.host
        and given.port in (None, 443)
        and given.path.rstrip("/") == own.path.rstrip("/")
        and not given.query
    )


def escaped_forms(fragment: str) -> set[str]:
    """Return the JSON-escaped forms in which a server may echo a secret fragment.

    Args:
        fragment: One secret fragment.

    Returns:
        The JSON-escaped, ``\\/``-escaped and HTML-safe JSON forms, with
        lower- and upper-case hex in the ``\\u`` escapes.
    """
    escaped = json.dumps(fragment)[1:-1]
    # .NET System.Text.Json writes upper-case hex (\u003C), Python and Go write lower-case;
    # each case pair for < and > is listed, so an echo that mixes them is also hidden.
    forms = {escaped} | {
        escaped.replace("&", "\\u0026").replace("<", lt).replace(">", gt)
        for lt in ("\\u003c", "\\u003C")
        for gt in ("\\u003e", "\\u003E")
    }
    return forms | {form.replace("/", "\\/") for form in forms}


def _either_case(hex_digits: str) -> bytes:
    """Return a regex that matches hex digits in lower or upper case.

    Args:
        hex_digits: Lower-case hex digits.

    Returns:
        The regex bytes.
    """
    return "".join(f"[{d}{d.upper()}]" if d.isalpha() else d for d in hex_digits).encode()


def echo_pattern(fragment: str) -> tuple[bytes, int, int] | None:
    """Return a regex for every JSON-escaped and percent-encoded form in which a server may echo a fragment.

    A JSON encoder may write any character as ``\\uXXXX`` with lower- or
    upper-case hex (.NET writes ``+`` as ``\\u002B``) and ``/`` as ``\\/``.
    A URL encoder may escape any byte, also an unreserved one such as ``a``
    (``%61``), in lower- or upper-case hex, and may write a space as ``+``.
    One echo may mix all of these forms, such as ``ab\\/cd%2B``, and a list
    of literal forms cannot hold every mix, so each character gets one set
    of choices that holds every form.

    Args:
        fragment: One secret fragment, or one of its base64 forms.

    Returns:
        The regex source and the lengths of its shortest and longest match,
        or None for a fragment shorter than ``_MIN_ENCODED_FRAGMENT``.
    """
    if len(fragment) < _MIN_ENCODED_FRAGMENT:
        return None
    parts: list[bytes] = []
    longest = 0
    for char in fragment:
        literal, escaped = char.encode(), json.dumps(char)[1:-1].encode()
        units = char.encode("utf-16-be")
        choices = {
            re.escape(literal),
            re.escape(escaped),
            b"".join(re.escape(b"\\u") + _either_case(units[i : i + 2].hex()) for i in range(0, len(units), 2)),
            b"".join(b"%" + _either_case(f"{byte:02x}") for byte in literal),
        }
        if char == "/":
            choices.add(re.escape(b"\\/"))
        if char == " ":
            choices.add(re.escape(b"+"))
        parts.append(b"(?:" + b"|".join(sorted(choices)) + b")")
        longest += max(len(escaped), 3 * len(units), 3 * len(literal))
    return b"".join(parts), len(fragment.encode()), longest


class AnswerMask:
    """Replace every form of the filled secrets in an answer, whole or chunk by chunk.

    One regex holds every form, so a stream chunk is safe to pass on once no
    form can still start in it: the mask holds back the last ``reach`` bytes,
    or, when no form can hold a newline, only the bytes after the last one.
    """

    def __init__(self, literals: Collection[str], patterns: Collection[tuple[bytes, int, int]]) -> None:
        """Build the one regex.

        Args:
            literals: Exact forms to replace.
            patterns: Regex sources with the lengths of their shortest and longest match.
        """
        alternatives = [(re.escape(form.encode()), len(form.encode()), len(form.encode())) for form in literals if form]
        alternatives += patterns
        # The regex takes the first alternative that matches, not the longest. A longer value
        # goes first, so a padded base64 form is not cut short by its unpadded form; at equal
        # length a pattern goes first. The desktop-link token has no fixed length, so it leads.
        alternatives.sort(key=lambda item: (item[1], item[2]), reverse=True)
        sources = [_DESKTOP_LINK_TOKEN.pattern, *(source for source, _, _ in alternatives)]
        self._pattern = re.compile(b"|".join(sources))
        # A desktop-link token needs 9 bytes before the regex can tell that it starts one.
        self._reach = max([9, *(longest for _, _, longest in alternatives)])
        self._lines = not any("\n" in form for form in literals)

    def redact(self, answer: bytes) -> bytes:
        """Return a whole answer with every form replaced.

        Args:
            answer: The untrusted answer.

        Returns:
            The redacted answer.
        """
        return self._pattern.sub(_REDACTED, answer)

    def stream(self, chunks: Iterable[bytes]) -> Generator[bytes, None, None]:
        """Yield a streamed answer with every form replaced, also one cut across two chunks.

        Args:
            chunks: The untrusted answer, in the order it arrives.

        Yields:
            The redacted bytes that no later chunk can change.
        """
        tail = b""
        for chunk in chunks:
            data = tail + chunk
            cut = max(len(data) - self._reach, data.rfind(b"\n") + 1 if self._lines else 0, 0)
            out, done = bytearray(), 0
            for match in self._pattern.finditer(data):
                if match.start() >= cut:
                    break
                if match.end() >= len(data):
                    # A desktop-link token can go on in the next chunk.
                    cut = match.start()
                    break
                out += data[done : match.start()] + _REDACTED
                done = match.end()
            cut = max(cut, done)
            out += data[done:cut]
            tail = data[cut:]
            if out:
                yield bytes(out)
        if tail:
            yield self.redact(tail)


def encoded_forms(fragment: str) -> set[str]:
    """Return the re-encoded forms in which a server may echo a secret fragment.

    Args:
        fragment: One secret fragment.

    Returns:
        The standard and URL-safe base64 forms, each with and without ``=``
        padding, and the ``quote`` and ``quote_plus`` forms with upper- and
        lower-case escapes; no forms for a fragment shorter than
        ``_MIN_ENCODED_FRAGMENT``.
    """
    if len(fragment) < _MIN_ENCODED_FRAGMENT:
        return set()
    raw = fragment.encode()
    forms: set[str] = set()
    for encoded in (quote(fragment, safe=""), quote_plus(fragment, safe="")):
        forms |= {encoded, _PERCENT_ESCAPE.sub(lambda match: match.group().lower(), encoded)}
    for encoded in (base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()):
        forms |= {encoded, encoded.rstrip("=")}
    return forms


def host_allowed(host: str, allowed: Collection[str]) -> bool:
    """Tell whether a run lets a secret go to ``host`` (E52).

    Args:
        host: The lower-case host of the url that receives the secret.
        allowed: The secret's ``allowed_hosts``: exact hosts, ``*.suffix``,
            which matches each host below the suffix but not the suffix
            itself, or ``re:`` regexes, which must match the whole host.

    Returns:
        Whether one entry matches; ``False`` for an empty list.
    """
    host = host.rstrip(".").lower()
    return any(secret_host_matches(host, entry) for entry in allowed)


def _misplaced_secret(url: str, body: bytes, names: Collection[str]) -> str | None:
    """Return why the url or the body holds a run secret's ``${NAME}`` (SKY-1000).

    The relay fills secrets in headers only. A url reaches logs that Skynet
    cannot mask, so a placeholder there or in a body is refused with a reason,
    not sent on as literal text. A box may percent-encode the url or a form
    body, so each decoded form counts too, up to ``_DECODE_PASSES`` layers.
    Text that still decodes after that is refused, because it cannot be checked.

    Args:
        url: The request url, with the guest's path and query.
        body: The request body from the box.
        names: The run's secret names.

    Returns:
        The refusal reason without the host, or None.
    """
    if not names:
        return None
    for text in (url, body.decode("latin-1")):
        for _ in range(_DECODE_PASSES + 1):
            for name in _PLACEHOLDER.findall(text):
                if name in names:
                    return f"secret {name} can go only in a request header, not in the url or body"
            decoded = unquote_plus(text)
            if decoded == text:
                break
            text = decoded
        else:
            return "a secret can go only in a request header, and the url or body is encoded too many times to check"
    return None


class SendTrace:
    """Tell whether any byte of a relay request may have left; used as the httpx ``trace`` extension."""

    def __init__(self) -> None:
        """Start with nothing sent."""
        self.sent = False
        self._sent_before = False

    def __call__(self, event: str, info: Mapping[str, Any]) -> None:
        """Follow one httpcore event.

        Args:
            event: httpcore trace event name.
            info: Event details; ``exception`` holds the error of a failed step.
        """
        if event.startswith("connection.") or ".response_closed." in event:
            # Dial, TLS handshake and cleanup carry no request byte. A later connection never clears an earlier send.
            return
        if event.endswith(".send_request_headers.started"):
            self._sent_before = self.sent
        if event.endswith(".send_request_headers.failed") and isinstance(
            info.get("exception"), httpcore.LocalProtocolError
        ):
            # h11 refuses an illegal header before it writes the first byte.
            self.sent = self._sent_before
            return
        self.sent = True


def relay_request(
    *,
    url: str,
    headers: Mapping[str, str],
    body: bytes,
    user_secrets: Mapping[str, str],
    bindings: Mapping[str, str],
    secret_hosts: Mapping[str, str],
    allowed_hosts: Mapping[str, Collection[str]],
    send: Callable[[str, dict[str, str], bytes], bytes | Iterator[bytes]],
    runtime: BudgetRuntime | None = None,
    recorder: CallRecorder | None = None,
    kind: str = "host",
    target: str = "",
    record_secrets: Collection[str] = (),
    trace: SendTrace | None = None,
) -> bytes | Generator[bytes, None, None]:
    """Send one ``[services]`` or MCP http request with its secrets filled in (E49-E53).

    The box holds only ``${NAME}`` placeholders. This parent-side step fills
    them, refuses a secret outside the one host it may go to, meters a managed
    ``tools/call`` with :func:`tool_meter` (a BYOK call has no Skynet fee), and
    removes every filled value from the answer, so a server that echoes its
    headers cannot hand a key back to the box.

    Args:
        url: The declared https url.
        headers: The declared headers, with ``${NAME}`` placeholders.
        body: The request body from the box.
        user_secrets: The run's own secret values, by name.
        bindings: ``user`` or ``managed`` for each secret name.
        secret_hosts: The one host each secret may go to, from
            :attr:`RepoConstraints.secret_hosts`.
        allowed_hosts: Each user secret's ``allowed_hosts`` from the run. The
            repository's files cannot widen them; a managed secret goes only
            to its catalog endpoint.
        send: Sends the filled request and returns the answer body, whole or
            as an iterator of chunks for a streamed answer.
        runtime: The run budget; required when a managed secret is used.
        recorder: Writes this call into the run record: ``ok``, ``failed``
            or ``refused`` with its reason. Every user secret value and every
            filled header value goes to the store as a secret.
        kind: The record kind: ``host`` for a ``[services]`` call, ``mcp``
            for a role ``.mcp.json`` call.
        target: The record target, such as ``server@host/tool``; the url's
            host when empty.
        record_secrets: More values the record must mask, such as the box's
            model route key. The relay does not fill them or mask them in the
            answer.
        trace: The trace that ``send`` gives to its http client. A managed
            call that fails before any request byte left is then free.
            Without it, every failed send counts as sent and is charged.

    Returns:
        The answer body without any filled secret value: whole, or, when
        ``send`` streams, an iterator that the caller must read to its end or
        close. The record is written when the stream ends.

    Raises:
        ValueError: When a secret has no value, goes to a host it is not bound
            to, is in the url or body, or a managed call is not to the
            connector's own endpoint, is a request the meter cannot read, has
            no budget, or names a tool with no price.
    """
    state = _RelayState(set(user_secrets.values()))
    started = recorder.start() if recorder is not None else None
    if not target:
        try:
            target = (urlsplit(url).hostname or "").rstrip(".").lower()
        except ValueError:  # a malformed url such as "http://[::1/x" is refused by _relay, and still recorded
            target = ""

    def record(error: BaseException | None, answer: bytes = b"") -> None:
        """Write the call into the run record, if the relay has a recorder.

        Args:
            error: Why the call failed, or None for a call that succeeded.
            answer: The redacted answer of a call that succeeded.
        """
        if recorder is None or started is None:
            return
        if error is None:
            recorder.record(
                started,
                kind=kind,
                target=target,
                status="ok",
                request=body,
                response=answer,
                cost_usd=state.cost_usd,
                secrets=state.secrets | set(record_secrets),
            )
            return
        recorder.record(
            started,
            kind=kind,
            target=target,
            # Only a refusal raised by the relay's own checks is "refused".
            status="failed" if state.sent or not isinstance(error, Exception) else "refused",
            request=body,
            failure_reason=f"{type(error).__name__}: {error}",
            # A tool that failed after the send still settles its price.
            cost_usd=state.cost_usd if state.sent else None,
            secrets=state.secrets | set(record_secrets),
        )

    try:
        answer = _relay(
            url, headers, body, user_secrets, bindings, secret_hosts, allowed_hosts, send, runtime, state, trace
        )
    except BaseException as error:  # a worker stop or cancel must still leave the call in the record
        record(error)
        raise
    if isinstance(answer, bytes):
        record(None, answer)
        return answer
    return _recorded(answer, record)


def _recorded(chunks: Iterator[bytes], record: Callable[..., None]) -> Generator[bytes, None, None]:
    """Pass a streamed answer on, and record the call when the stream ends.

    Args:
        chunks: The redacted stream.
        record: Writes the call into the run record.

    Yields:
        Each redacted chunk.
    """
    seen: list[bytes] = []
    try:
        for chunk in chunks:
            seen.append(chunk)
            yield chunk
    except GeneratorExit:
        # The consumer closed the stream, such as an MCP client that ends its event stream: a normal end.
        record(None, b"".join(seen))
        raise
    except BaseException as error:  # a worker stop or cancel must still leave the call in the record
        record(error)
        raise
    record(None, b"".join(seen))


@dataclass
class _RelayState:
    """Collect what the run record needs from one relay call, even when it fails."""

    secrets: set[str]
    sent: bool = False
    cost_usd: float | None = None


def _relay(
    url: str,
    headers: Mapping[str, str],
    body: bytes,
    user_secrets: Mapping[str, str],
    bindings: Mapping[str, str],
    secret_hosts: Mapping[str, str],
    allowed_hosts: Mapping[str, Collection[str]],
    send: Callable[[str, dict[str, str], bytes], bytes | Iterator[bytes]],
    runtime: BudgetRuntime | None,
    state: _RelayState,
    trace: SendTrace | None,
) -> bytes | Generator[bytes, None, None]:
    """Fill, check, meter and send one relay call; see :func:`relay_request`.

    Args:
        url: The declared https url.
        headers: The declared headers, with ``${NAME}`` placeholders.
        body: The request body from the box.
        user_secrets: The run's own secret values, by name.
        bindings: ``user`` or ``managed`` for each secret name.
        secret_hosts: The one host each secret may go to.
        allowed_hosts: Each user secret's ``allowed_hosts`` from the run.
        send: Sends the filled request and returns the answer body, whole or streamed.
        runtime: The run budget; required when a managed secret is used.
        state: Gets the filled secrets, whether the call was sent, and its cost.
        trace: Tells whether a failed send left; None counts it as sent.

    Returns:
        The answer body without any filled secret value, whole or streamed.
    """
    host = (urlsplit(url).hostname or "").rstrip(".").lower()
    misplaced = _misplaced_secret(url, body, {*user_secrets, *bindings, *secret_hosts})
    if misplaced is not None:
        raise ValueError(f"{misplaced} of a request to {host}.")
    names = tuple(dict.fromkeys(name for value in headers.values() for name in _PLACEHOLDER.findall(value)))
    for name in names:
        if secret_hosts.get(name) != host:
            raise ValueError(f"${{{name}}} may not go to {host}.")
        if bindings.get(name) != MANAGED_BINDING and not host_allowed(host, allowed_hosts.get(name, ())):
            raise ValueError(f"${{{name}}} may not go to {host}: the run does not allow that host.")
    values = resolve_secrets(names, host, user_secrets, bindings)
    filled = {key: _fill(value, values) for key, value in headers.items()}
    fragments = {fragment for value in values.values() for fragment in credential_fragments(value)}
    fragments |= {
        fragment for key, value in filled.items() if value != headers[key] for fragment in credential_fragments(value)
    }
    # A server can echo a value base64- or percent-encoded, so hide those forms too. Only a value
    # encoded on its own is caught: inside a longer base64 text its form depends on the byte offset.
    fragments |= {form for fragment in fragments for form in encoded_forms(fragment)}
    # A server can echo a value JSON-escaped (Go writes & as \u0026, PHP writes / as \/), so hide those forms too.
    base = set(fragments)
    fragments |= {form for fragment in fragments for form in escaped_forms(fragment)}
    state.secrets |= set(values.values()) | fragments
    # An encoder may also percent-encode a value or its base64 form, with any escape case, and may
    # mix percent and JSON escapes in one echo, so one pattern for each fragment holds every mix.
    patterns = [found for fragment in base if (found := echo_pattern(fragment))]
    mask = AnswerMask(fragments, patterns)
    managed = any(bindings.get(name) == MANAGED_BINDING for name in names)
    if managed and not _same_endpoint(url, CONNECTORS[host]):
        raise ValueError(f"A Skynet key for {host} may go only to {CONNECTORS[host].url}.")
    call = _managed_call(body) if managed else None
    if call is None:
        state.sent = True
        answer = send(url, filled, body)
    else:
        if runtime is None:
            raise ValueError("A call with a Skynet key needs the run budget.")

        def run(progress: ToolCall) -> dict[str, Any]:
            """Mark the call sent, then send it.

            Args:
                progress: The metered call's progress record.

            Returns:
                The raw answer, wrapped for the meter.
            """
            progress.sent = state.sent = True
            try:
                answer = send(url, filled, body)
            except BaseException:
                if trace is not None and not trace.sent:
                    # The meter releases an unsent call's hold. The record still says "failed", because no check refused it.
                    progress.sent = False
                    state.cost_usd = None
                raise
            # The meter settles one whole answer, so a managed call is never streamed.
            return {"body": answer if isinstance(answer, bytes) else b"".join(answer)}

        tool, arguments = call
        if tool in CONNECTORS[host].tools:
            policy = _CONNECTOR_POLICY
            state.cost_usd = float(policy.convert(CONNECTORS[host].tools[tool]).total * policy.cent_usd)
        answer = tool_meter(runtime, CONNECTORS[host])(tool, arguments, ToolCall(run))["body"]
    return mask.redact(answer) if isinstance(answer, bytes) else mask.stream(answer)
