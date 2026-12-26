"""Save the vendors' token counts, and limit the count requests of all servers together (SKY-1456).

Two small PostgreSQL tables hold the state, so each server sees the same
counts and the same limit. A saved count belongs to a request with no user
text, and its key is a hash of that request. The limiter holds one row for
each vendor and counts the requests of the current minute. Neither table
holds a user, a chat, a text or an API key.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import CursorResult, Engine, case, delete, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ...storage.models import VendorCountLimitModel, VendorCountModel

logger = logging.getLogger(__name__)

# Increase it when a ``_count_*`` function of ``vendor_token_count`` changes the request that it sends.
_COUNT_VERSION = 1
# A vendor can change its tokenizer under the same model name, so no count lives longer.
_FRESH = timedelta(hours=24)
_KEPT = timedelta(days=7)
_WARN_SHARE = 0.8

_engine: Engine | None = None


def configure_vendor_counts(engine: Engine | None) -> None:
    """Set the database engine of the saved counts and the limiter.

    Args:
        engine: Shared application engine, or ``None`` in isolated tests.
    """
    global _engine
    _engine = engine


def _now() -> datetime:
    """Read the clock.

    Returns:
        The current UTC time.
    """
    return datetime.now(UTC)


def _insert(engine: Engine, model: Any) -> Any:
    """Build an insert that can also update, in the dialect of the engine.

    Args:
        engine: The database engine.
        model: The table's model.

    Returns:
        The insert statement.
    """
    insert = postgres_insert if engine.dialect.name == "postgresql" else sqlite_insert
    return insert(model)


def _column_model(model: str) -> str:
    """Write a model id in the one form of the key and the table.

    Args:
        model: The vendor's model id; Anthropic's can have a dot or a dash in the version.

    Returns:
        The id with dashes only.
    """
    return model.replace(".", "-")


def count_key(vendor: str, model: str, system: str, tools: list[dict]) -> str:
    """Name a count request that holds no user text.

    Args:
        vendor: The maker's name in the model id.
        model: The vendor's model id.
        system: The system text.
        tools: The tool functions; the order of their keys can change the count, so it stays.

    Returns:
        The SHA-256 of the request.
    """
    request = json.dumps([_COUNT_VERSION, vendor, _column_model(model), system, tools], ensure_ascii=False)
    return hashlib.sha256(request.encode("utf-8", "surrogatepass")).hexdigest()


def _fresh_counts(keys: Collection[str]) -> Any:
    """Select the counts that are still good.

    Args:
        keys: The keys to read.

    Returns:
        The statement.
    """
    return select(VendorCountModel.key, VendorCountModel.tokens).where(
        VendorCountModel.key.in_(keys), VendorCountModel.counted_at > _now() - _FRESH
    )


def saved_counts(keys: Collection[str]) -> dict[str, int]:
    """Read the saved counts that are still good.

    Args:
        keys: The keys to read.

    Returns:
        The tokens of each key that has a count of the last 24 hours.
    """
    if _engine is None or not keys:
        return {}
    with _engine.connect() as connection:
        return dict(connection.execute(_fresh_counts(keys)).tuples().all())


def reserve(vendor: str, limit: int, keys: Collection[str], others: int) -> dict[str, int] | None:
    """Read the saved counts, and reserve the requests for all the others in the current minute.

    One statement checks and adds, so two servers cannot both take the last
    requests. A failed count does not give its requests back.

    Args:
        vendor: The maker's name in the model id.
        limit: The requests that all servers together may send in one minute.
        keys: The distinct keys of the requests that can have a saved count.
        others: The requests that never have one.

    Returns:
        The saved counts, or ``None`` when the limiter refuses the requests.
    """
    if _engine is None:
        return None
    with _engine.begin() as connection:
        saved = dict(connection.execute(_fresh_counts(keys)).tuples().all()) if keys else {}
        needed = len(keys) - len(saved) + others
        # The first insert has no condition, so the statement cannot refuse this.
        if needed > limit:
            return None
        now = _now()
        row = VendorCountLimitModel
        insert = _insert(_engine, row).values(
            vendor=vendor, window_start=now.replace(second=0, microsecond=0), used=needed
        )
        # ``>=``: a server with a slow clock must not start an older window again.
        same_window = row.window_start >= insert.excluded.window_start
        used = case((same_window, row.used + needed), else_=needed)
        taken = connection.execute(
            insert.on_conflict_do_update(
                index_elements=[row.vendor],
                set_={
                    "used": used,
                    "window_start": case((same_window, row.window_start), else_=insert.excluded.window_start),
                },
                where=or_(row.paused_until.is_(None), row.paused_until <= now) & (used <= limit),
            ).returning(row.used)
        ).scalar_one_or_none()
    if taken is None:
        return None
    if taken >= _WARN_SHARE * limit > taken - needed:
        logger.warning("Vendor count limit: %s used %d of %d requests this minute", vendor, taken, limit)
    return saved


def save_counts(vendor: str, model: str, counts: Mapping[str, int]) -> None:
    """Save new counts of requests with no user text. An error is only logged.

    A count that differs from the older one of the same request means that the
    vendor changed the tokenizer, so all other counts of the model go too.

    Args:
        vendor: The maker's name in the model id.
        model: The vendor's model id.
        counts: The tokens of each key.
    """
    if _engine is None or not counts:
        return
    name = _column_model(model)
    # One order for all servers, so two upserts cannot deadlock. The delete below has no such order:
    # PostgreSQL can end a save that deadlocks with it, and the next chat counts and saves again.
    rows = [
        {"key": key, "vendor": vendor, "model": name, "tokens": counts[key], "counted_at": _now()}
        for key in sorted(counts)
    ]
    try:
        with _engine.begin() as connection:
            older = connection.execute(
                select(VendorCountModel.key, VendorCountModel.tokens).where(VendorCountModel.key.in_(counts))
            )
            if any(tokens != counts[key] for key, tokens in older):
                logger.warning("Vendor token counts changed for %s %s", vendor, name)
                connection.execute(_model_rows(vendor, name))
            insert = _insert(_engine, VendorCountModel).values(rows)
            connection.execute(
                insert.on_conflict_do_update(
                    index_elements=[VendorCountModel.key],
                    set_={"tokens": insert.excluded.tokens, "counted_at": insert.excluded.counted_at},
                )
            )
    except Exception as error:
        logger.warning("Could not save the vendor token counts: %s", type(error).__name__)


def pause(vendor: str, seconds: int) -> None:
    """Stop the count requests of all servers to a vendor for a time. An error is only logged.

    Args:
        vendor: The maker's name in the model id.
        seconds: The time from now; a later end that is already there stays.
    """
    if _engine is None:
        return
    now = _now()
    row = VendorCountLimitModel
    insert = _insert(_engine, row).values(
        vendor=vendor,
        window_start=now.replace(second=0, microsecond=0),
        used=0,
        paused_until=now + timedelta(seconds=seconds),
    )
    until = insert.excluded.paused_until
    try:
        with _engine.begin() as connection:
            connection.execute(
                insert.on_conflict_do_update(
                    index_elements=[row.vendor],
                    set_={"paused_until": case((row.paused_until > until, row.paused_until), else_=until)},
                )
            )
    except Exception as error:
        logger.warning("Could not pause the vendor token counts: %s", type(error).__name__)


def _model_rows(vendor: str, model: str) -> Any:
    """Build the delete of all saved counts of a model.

    Args:
        vendor: The maker's name in the model id.
        model: The model in the form of the table.

    Returns:
        The statement.
    """
    return delete(VendorCountModel).where(VendorCountModel.vendor == vendor, VendorCountModel.model == model)


def forget_model(vendor: str, model: str) -> None:
    """Delete the saved counts of a model that gave a wrong split. An error is only logged.

    Args:
        vendor: The maker's name in the model id.
        model: The vendor's model id.
    """
    if _engine is None:
        return
    try:
        with _engine.begin() as connection:
            connection.execute(_model_rows(vendor, _column_model(model)))
    except Exception as error:
        logger.warning("Could not delete the vendor token counts: %s", type(error).__name__)


def purge_old_counts(engine: Engine) -> int:
    """Delete the saved counts that nobody counted again for 7 days.

    Args:
        engine: The database engine.

    Returns:
        The number of deleted rows.
    """
    with engine.begin() as connection:
        result: CursorResult[Any] = connection.execute(
            delete(VendorCountModel).where(VendorCountModel.counted_at < _now() - _KEPT)
        )
        return result.rowcount
