"""Split a CLI chat's context into the rows and items that the Skynet agent's chat shows (SKY-1456).

A CLI's own split comes first. For a CLI that reports only totals, the parts
that it is known to load are counted on this computer, and the messages get
the rest. No text leaves the process: the usage event holds names and counts.
"""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path

from core.local.chat_providers.base import ContextItem, UsageUpdated
from core.service_gateway.agents.token_count import token_counter

MAX_ITEMS = 50
_COUNT_SECONDS = 2.0
_ROW_ORDER = ("system_prompt", "builtin_tools", "connector_tools", "skills", "memory_files")

Counter = Callable[[Iterable[str]], int]
Parts = dict[str, list[ContextItem]]


def shown_path(path: str, cwd: Path) -> str:
    """Shorten a file path so that it never holds the user's home folder name.

    Args:
        path: The path that the CLI reports.
        cwd: The chat's folder.

    Returns:
        The path in the chat's folder, else from ``~/``, else only the file name.
    """
    target, home = Path(path), Path.home()
    roots = [(home, "~/"), (home.resolve(), "~/")]
    # A chat folder above the home folder, such as /Users, would put the home folder name in the path.
    if cwd.resolve() not in home.resolve().parents:
        roots = [(cwd, ""), (cwd.resolve(), ""), *roots]
    for root, prefix in roots:
        if target.is_relative_to(root):
            # Claude Code names a project's memory folder after the project's full path, with dashes.
            encoded = re.sub(r"[^A-Za-z0-9]", "-", str(root if prefix else home))
            return prefix + target.relative_to(root).as_posix().replace(encoded, "")
    return target.name


def limit_items(items: Iterable[ContextItem], tokens: int) -> tuple[ContextItem, ...]:
    """Fit a row's items to the event: largest first, at most 50, and never more than the row.

    Args:
        items: The items in any order.
        tokens: The row's tokens.

    Returns:
        The items. Past the limit, the last one has no name and holds the rest.
    """
    kept = sorted((item for item in items if item.tokens > 0), key=lambda item: item.tokens, reverse=True)
    total = sum(item.tokens for item in kept)
    if total > tokens:
        # A CLI can count its items another way than its rows.
        kept = [item._replace(tokens=item.tokens * tokens // total) for item in kept]
        kept = [item for item in kept if item.tokens > 0]
    if len(kept) > MAX_ITEMS:
        rest = sum(item.tokens for item in kept[MAX_ITEMS - 1 :])
        kept = [*kept[: MAX_ITEMS - 1], ContextItem("", rest)]
    return tuple(kept)


def row_items(
    rows: Iterable[tuple[str, int]], items: Mapping[str, list[ContextItem]]
) -> tuple[tuple[str, tuple[ContextItem, ...]], ...]:
    """Give each row its items.

    Args:
        rows: The ``(row id, tokens)`` pairs.
        items: The items by row id.

    Returns:
        ``(row id, items)`` pairs for the rows that have items.
    """
    fitted = ((row_id, limit_items(items.get(row_id, []), tokens)) for row_id, tokens in rows)
    return tuple((row_id, found) for row_id, found in fitted if found)


async def count_parts(build: Callable[[Counter], Parts], model: str) -> Parts:
    """Count a prompt's known parts in a worker thread, for a limited time.

    Args:
        build: Builds the parts with the counter it gets. It can read files.
        model: The chat's model.

    Returns:
        The parts, or none when a file is not readable or the count takes too long.
    """
    result: Future[Parts] = Future()
    # A started future cannot be cancelled, so a thread that ends after the limit can still set its result.
    result.set_running_or_notify_cancel()

    def run() -> None:
        """Build the parts and hand over the result or the error."""
        try:
            result.set_result(build(token_counter(model, _COUNT_SECONDS)))
        except Exception as exc:
            result.set_exception(exc)

    # A file read on a stalled disk cannot be stopped. In the shared thread pool it would hold a place
    # that other work needs, and the app could not exit.
    threading.Thread(target=run, name="context-split", daemon=True).start()
    try:
        # Python 3.11's ``wait_for`` loses a cancel that comes together with the answer.
        async with asyncio.timeout(_COUNT_SECONDS):
            return await asyncio.wrap_future(result)
    except (OSError, TimeoutError):
        return {}


def estimated_split(usage: UsageUpdated, parts: Parts) -> UsageUpdated:
    """Add the locally counted parts to a usage total; the messages get the rest.

    Args:
        usage: The total that the CLI reports.
        parts: The counted items by row id.

    Returns:
        The usage with rows, or the same usage when no part is known.
    """
    counted = {row_id: sum(item.tokens for item in parts.get(row_id, [])) for row_id in _ROW_ORDER}
    total = sum(counted.values())
    if not total or usage.used_tokens <= 0:
        return usage
    if total > usage.used_tokens:
        counted = {row_id: tokens * usage.used_tokens // total for row_id, tokens in counted.items()}
    rows = [(row_id, tokens) for row_id, tokens in counted.items() if tokens]
    rows.append(("messages", usage.used_tokens - sum(tokens for _, tokens in rows)))
    # The system prompt is one text, so it has no items.
    items = {row_id: found for row_id, found in parts.items() if row_id != "system_prompt"}
    return replace(usage, rows=tuple(rows), row_items=row_items(rows, items), count_method="estimate")
