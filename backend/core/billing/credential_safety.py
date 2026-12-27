"""Remove credential material from persisted, guest, and response values."""

from __future__ import annotations

import copy
import re
import unicodedata
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

REDACTED_CREDENTIAL = "[REDACTED]"
# Hosted desktop-link tokens (SKY-124). Their fixed prefix lets every boundary
# scrub them even when the caller does not know the exact token value.
DESKTOP_LINK_TOKEN_RE = re.compile(r"skyl_(?:at|rt)_[A-Za-z0-9_-]+")
_DESKTOP_LINK_TOKEN_BYTES_RE = re.compile(DESKTOP_LINK_TOKEN_RE.pattern.encode("ascii"))
# A server can quote the header it got, in full or changed, so the exact fragments are not enough.
_AUTH_HEADER_RE = re.compile(r"(?i)(\bauthorization[\"'\s:=]+(?:bearer|basic))[\s:]+[^\s\"',;]+")
# Without the header's name, "Basic" can be a plan, so an ordinary word after the scheme stays: at most 20
# letters, with no capital after the first one. Anything else that is long enough counts as a credential.
_AUTH_SCHEME_RE = re.compile(
    r"(?i)\b(bearer|basic)[\s:]+"
    r"(?![(\[{<]*(?-i:[^\W\d_][^\W\d_A-Z]{0,19})[.:!?)\]}>]*(?=$|[\s\"',;]))"
    r"[^\s\"',;]{6,}"
)
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})
MAX_SERVER_WORDS = 300
# The text comes from a program and not from a known server, so no exact value to remove is known. These are the
# forms of keys that well-known services give, a password inside a URL, a URL's query, and a named secret whose
# value is quoted or holds a digit. A name without such a value ("needs the secret JIRA_TOKEN") stays.
_SECRET_SHAPE_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:skyd|skyl|skym|github_pat|glpat|sk|rk|pk|gh[a-z]|xox[a-z]|hf|npm)[-_][A-Za-z0-9_-]{16,}"
    r"|\bAIza[A-Za-z0-9_-]{16,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?"
    r"|(?<=://)[^\s/@]+(?=@)"
    r"|(?<=[A-Za-z0-9/])\?[\w.~%-]+=[^\s\"']*"
    r"|(?i:(?<=password)|(?<=passwd)|(?<=passphrase)|(?<=secret)|(?<=token)|(?<=api_key)|(?<=api-key)|(?<=apikey)"
    r"|(?<=access_key))[\"']?\s*[:=]\s*(?:\"[^\"]+\"|'[^']+'|(?=[^\s\"',;]{0,200}\d)[^\s\"',;]+)",
    re.DOTALL,
)
_PRIVATE_ROOTS = r"(?:~|/(?:Users|home|private|root|tmp|var|opt|Volumes|Library|mnt|srv))/"
# A quoted path can hold spaces. A path without quotes ends at the first space.
_PRIVATE_PATH_RE = re.compile(
    rf"(?<=\")(?:file://)?{_PRIVATE_ROOTS}[^\"\n]*(?=\")"
    rf"|(?<=')(?:file://)?{_PRIVATE_ROOTS}[^'\n]*(?=')"
    rf"|(?:file://|(?<![\w./~-])){_PRIVATE_ROOTS}[^\s\"'`,;:()\[\]{{}}<>]*"
)
_HIDDEN_PATH = "[path]"
_TRACEBACK_HEAD = "Traceback (most recent call last):"
_ERROR_LINE_RE = re.compile(r"\b[A-Za-z_][\w.]*(?:Error|Exception)\b(?!.*\b[A-Za-z_][\w.]*(?:Error|Exception)\b: ).*\Z")
MAX_FAILURE_WORDS = 600
_SECRET_KEYS = frozenset(
    {
        "access_token",
        "api_key",
        "authorization",
        "authorization_header",
        "client_secret",
        "cookie",
        "credential",
        "credentials",
        "gateway_token",
        "password",
        "private_key",
        "proxy_authorization",
        "refresh_token",
        "secret",
        "set_cookie",
        "_skynet_budget_route",
        "token",
        "x_api_key",
    }
)
_SECRET_CONTAINERS = frozenset({"default_headers", "extra_headers", "headers"})
_ENDPOINT_KEYS = frozenset({"api_base", "base_url", "endpoint", "url"})


def _normalized_key(key: Any) -> str:
    """Normalize mapping keys for case-insensitive credential matching.

    Args:
        key: Arbitrary mapping key.

    Returns:
        Lowercase underscore-separated key text.
    """
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key).strip())
    return value.lower().replace("-", "_")


def _is_secret_key(key: Any) -> bool:
    """Recognize a model option or header that can carry a credential.

    Args:
        key: Arbitrary model-configuration key.

    Returns:
        Whether the key must be removed from untrusted boundaries.
    """
    normalized = _normalized_key(key)
    return normalized in _SECRET_KEYS or normalized.endswith(
        ("_api_key", "_access_token", "_client_secret", "_gateway_token", "_refresh_token")
    )


def public_endpoint(url: str) -> str:
    """Remove user information, query parameters, and fragments from an endpoint URL.

    Args:
        url: Potentially credential-bearing endpoint.

    Returns:
        Endpoint origin and path safe for persistence and display.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def endpoint_has_private_components(url: str) -> bool:
    """Check whether an endpoint contains material that must remain in the vault.

    Args:
        url: Owner-selected endpoint.

    Returns:
        Whether user information, a query, or a fragment is present.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        return True
    return "@" in parsed.netloc or bool(parsed.query) or bool(parsed.fragment)


def scrub_desktop_link_tokens(text: str) -> str:
    """Replace every hosted desktop-link token (``skyl_at_``/``skyl_rt_``) in text.

    Args:
        text: Text that may hold a token.

    Returns:
        The text with each token replaced by the redaction marker.
    """
    return DESKTOP_LINK_TOKEN_RE.sub(REDACTED_CREDENTIAL, text)


def _scrub_model_value(value: Any) -> Any:
    """Recursively strip credentials from one model configuration value.

    Args:
        value: Model configuration fragment.

    Returns:
        Secret-free deep copy.
    """
    if isinstance(value, str):
        return scrub_desktop_link_tokens(value)
    if isinstance(value, list):
        return [_scrub_model_value(item) for item in value]
    if not isinstance(value, dict):
        return copy.deepcopy(value)
    cleaned: dict[Any, Any] = {}
    for key, item in value.items():
        normalized = _normalized_key(key)
        if _is_secret_key(key) or normalized in _SECRET_CONTAINERS:
            continue
        if normalized in _ENDPOINT_KEYS and isinstance(item, str):
            cleaned[key] = public_endpoint(item)
        else:
            cleaned[key] = _scrub_model_value(item)
    return cleaned


def scrub_model_config(config: dict[str, Any]) -> dict[str, Any]:
    """Return a model configuration without inline or nested credentials.

    Args:
        config: Public, stored, or parent-resolved model configuration.

    Returns:
        Secret-free deep copy suitable for persistence or a guest.
    """
    return _scrub_model_value(config)


def credential_fragments(secret: str | None, *, endpoint: str | None = None) -> tuple[str, ...]:
    """Collect exact secret strings an untrusted remote response must not echo.

    Args:
        secret: Optional bearer or authorization value.
        endpoint: Optional URL whose private components must remain parent-owned.

    Returns:
        Unique nonempty fragments ordered longest first for safe replacement.
    """
    fragments: set[str] = set()
    if secret:
        value = secret.strip()
        if value:
            fragments.add(value)
            prefix, separator, token = value.partition(" ")
            if separator and prefix.lower() in {"bearer", "basic"} and token:
                fragments.add(token)
    if endpoint:
        try:
            parsed = urlsplit(endpoint)
        except ValueError:
            parsed = None
        if parsed is not None:
            if endpoint_has_private_components(endpoint):
                fragments.add(endpoint)
            if "@" in parsed.netloc:
                userinfo = parsed.netloc.rsplit("@", 1)[0]
                fragments.update(filter(None, (userinfo, unquote(userinfo))))
                fragments.update(filter(None, (parsed.username, parsed.password)))
            fragments.update(value for _key, value in parse_qsl(parsed.query, keep_blank_values=False) if value)
    return tuple(sorted(fragments, key=len, reverse=True))


def redact_secret_text(text: str, fragments: Iterable[str]) -> str:
    """Replace every exact credential fragment in response text.

    Args:
        text: Untrusted response text.
        fragments: Exact parent-owned values to remove.

    Returns:
        Redacted text.
    """
    for fragment in fragments:
        if fragment:
            text = text.replace(fragment, REDACTED_CREDENTIAL)
    return scrub_desktop_link_tokens(text)


def _one_safe_line(text: str, fragments: Iterable[str]) -> str:
    """Join text into one line without hidden characters, given values and authorization headers.

    Args:
        text: The untrusted text.
        fragments: Exact parent-owned values to remove.

    Returns:
        The line, at its full length.
    """
    # Hidden characters go first, because they can split a credential.
    seen = "".join(
        " " if char.isspace() else char
        for char in text
        if char.isspace() or unicodedata.category(char) not in _HIDDEN_CATEGORIES
    )
    line = redact_secret_text(" ".join(seen.split()), fragments)
    for pattern in (_AUTH_HEADER_RE, _AUTH_SCHEME_RE):
        line = pattern.sub(rf"\1 {REDACTED_CREDENTIAL}", line)
    return line


def safe_server_words(text: str, fragments: Iterable[str]) -> str:
    """Make a remote server's error message safe to quote to the agent.

    Args:
        text: The untrusted message.
        fragments: Exact parent-owned values to remove.

    Returns:
        One short line with no credential, hidden character or double quote.
    """
    line = _one_safe_line(text, fragments).replace('"', "'")
    return line if len(line) <= MAX_SERVER_WORDS else f"{line[:MAX_SERVER_WORDS].rstrip()}…"


def _without_traceback(text: str) -> str:
    """Keep only the error that a Python traceback ends with, and the text before the traceback.

    Args:
        text: Text that can hold one traceback, or a chain of them.

    Returns:
        The text without stack frames; empty when a traceback names no error.
    """
    before, found, _ = text.partition(_TRACEBACK_HEAD)
    if not found:
        return text
    after = text.rpartition(_TRACEBACK_HEAD)[2]
    error = "\n".join(line for line in after.splitlines()[1:] if line.strip() and not line[0].isspace())
    if not error:
        # The traceback lost its line breaks, so the frames have no indent that shows them.
        match = _ERROR_LINE_RE.search(after)
        error = match.group(0) if match else ""
    return f"{before}{error}"


def safe_failure_text(text: str) -> str:
    """Make the cause of a failed setup check safe to show to the user who started it.

    A cause can come from the user's setup command, a sandbox provider or this
    server, so it can hold a key, a path of a person's computer or a stack trace.

    Args:
        text: The recorded cause.

    Returns:
        One line that keeps the cause; empty when nothing is left to show.
    """

    def hide_path(match: re.Match[str]) -> str:
        """Keep a path's last part, which names the file, but not a name directly under a root.

        Args:
            match: One private path.

        Returns:
            The file name, or a marker.
        """
        parts = match.group(0).removeprefix("file://").rstrip("/.").split("/")
        return parts[-1] if len(parts) > (3 if parts[0] == "" else 1) else _HIDDEN_PATH

    # Secrets go before paths, because a cut path can leave a part of a secret.
    line = _SECRET_SHAPE_RE.sub(
        lambda match: (
            f"={REDACTED_CREDENTIAL}" if match.group(0).lstrip("\"' ")[:1] in ("=", ":") else REDACTED_CREDENTIAL
        ),
        _one_safe_line(_without_traceback(text), ()),
    )
    line = _PRIVATE_PATH_RE.sub(hide_path, line)
    if len(line) <= MAX_FAILURE_WORDS:
        return line
    # A failed command names its error in its last lines, so the end stays too.
    start = MAX_FAILURE_WORDS // 3
    return f"{line[:start].rstrip()} … {line[-(MAX_FAILURE_WORDS - start) :].lstrip()}"


def redact_secret_bytes(content: bytes, fragments: Iterable[str]) -> bytes:
    """Replace UTF-8 credential fragments without decoding arbitrary response bytes.

    Args:
        content: Untrusted response body.
        fragments: Exact parent-owned values to remove.

    Returns:
        Redacted response bytes.
    """
    for fragment in fragments:
        if fragment:
            content = content.replace(fragment.encode("utf-8"), REDACTED_CREDENTIAL.encode("utf-8"))
    return _DESKTOP_LINK_TOKEN_BYTES_RE.sub(REDACTED_CREDENTIAL.encode("utf-8"), content)


def redact_secret_value(value: Any, fragments: Iterable[str]) -> Any:
    """Recursively redact credentials from a JSON-compatible response value.

    Args:
        value: Untrusted remote response value.
        fragments: Exact parent-owned values to remove.

    Returns:
        Deep secret-free response copy.
    """
    if isinstance(value, str):
        return redact_secret_text(value, fragments)
    if isinstance(value, list):
        return [redact_secret_value(item, fragments) for item in value]
    if isinstance(value, dict):
        return {key: redact_secret_value(item, fragments) for key, item in value.items()}
    return copy.deepcopy(value)
