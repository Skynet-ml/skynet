"""Build OpenRouter's ``provider`` routing field from a model's ``provider_routing`` (SKY-961).

A user's routing only sets preferences. Skynet's own constraints (fast mode,
the price quote, the data policy) can narrow it, never widen it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..models.common import ProviderRouting


class ProviderRoutingError(ValueError):
    """Report that a model's provider routing leaves no provider to call."""


def provider_body(routing: ProviderRouting | None) -> dict[str, Any]:
    """Return OpenRouter's ``provider`` field for a model's routing.

    Args:
        routing: The model's routing, or ``None``.

    Returns:
        Only the fields that differ from OpenRouter's defaults; empty for no routing.
    """
    if routing is None:
        return {}
    return routing.model_dump(exclude_defaults=True)


def routed_extra(extra: Mapping[str, Any], routing: ProviderRouting | None) -> dict[str, Any]:
    """Set ``extra_body.provider`` from the routing alone, dropping any other value.

    Args:
        extra: The model config's ``extra`` kwargs.
        routing: The model's routing, or ``None``.

    Returns:
        A copy of ``extra``. Its ``extra_body`` holds ``provider`` only when
        ``routing`` sets one, and is absent when nothing else is left in it.
    """
    result = dict(extra)
    body = result.get("extra_body")
    body = {key: value for key, value in body.items() if key != "provider"} if isinstance(body, Mapping) else {}
    provider = provider_body(routing)
    if provider:
        body["provider"] = provider
    if body:
        result["extra_body"] = body
    else:
        result.pop("extra_body", None)
    return result


def _names(value: str) -> set[str]:
    """Return an endpoint tag and its provider slug, the two names routing can match."""
    return {value, value.split("/")[0]}


def narrow_provider(routing: Mapping[str, Any], only: Sequence[str], *, label: str) -> dict[str, Any]:
    """Pin routing to ``only`` within what the user's routing allows, with no fallbacks.

    Args:
        routing: The request's current ``provider`` field.
        only: The endpoint tags Skynet's own constraint allows.
        label: What the constraint is, for the error message.

    Returns:
        A copy of ``routing`` whose ``only`` is the intersection and whose
        ``allow_fallbacks`` is false.

    Raises:
        ProviderRoutingError: When no tag in ``only`` passes the user's
            ``only`` and ``ignore`` lists.
    """
    selected = set(routing.get("only") or [])
    ignored = set(routing.get("ignore") or [])
    kept = [
        tag
        for tag in only
        if (not selected or selected.intersection(_names(tag))) and not ignored.intersection(_names(tag))
    ]
    if not kept:
        raise ProviderRoutingError(
            f"The model's provider routing allows none of the {label} providers ({', '.join(only)})."
            " Change provider_routing only or ignore, or turn the option off."
        )
    return {**routing, "only": kept, "allow_fallbacks": False}
