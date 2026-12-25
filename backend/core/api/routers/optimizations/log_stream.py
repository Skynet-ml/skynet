"""Live tail of one optimization's run log, served as server-sent events.

The stream resumes from the last row id the client holds, so a reconnect
backfills exactly what it missed. Row ids come from one sequence shared by
concurrent writers, so a lower id can commit after a higher one was already
sent; each poll therefore looks again at a window behind the cursor, instead of
trusting ``id > cursor`` alone. The query leaves out the ids already sent, so an
idle poll reads no row back.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from functools import partial
from typing import Any

from ..constants import TERMINAL_STATUSES

LOG_STREAM_POLL_SECONDS = 0.5
LOG_STREAM_BATCH = 500
# How far behind the cursor each poll looks to catch late-committed rows.
LOG_STREAM_LOOKBACK_IDS = 300
_SENT_IDS_KEPT = 10_000


async def stream_job_logs(job_store, optimization_id: str, after_id: int | None) -> AsyncIterator[dict[str, Any]]:
    """Yield a run's new log rows as they are written, ending once the run is over and drained.

    Args:
        job_store: Job-store the rows are read from.
        optimization_id: The run to tail.
        after_id: Last row id the client already holds; ``None`` streams from the start.

    Yields:
        ``{"event": "logs", "id": <last id>, "data": {"entries": [...]}}`` per
        batch, then ``{"event": "done", ...}``, or ``error`` if the run vanishes.
    """
    loop = asyncio.get_running_loop()
    # -1, not 0: a stream from the start must read in id order too. In timestamp order, the first batch can
    # hold ids far past rows that it leaves out, and the lookback misses those.
    cursor = after_id or -1
    sent: set[int] = set()
    sent_order: deque[int] = deque()
    while True:
        statuses = await loop.run_in_executor(None, job_store.get_jobs_status_by_ids, [optimization_id])
        if optimization_id not in statuses:
            yield {"event": "error", "data": {"error": "Optimization not found"}}
            return
        status = statuses[optimization_id]
        # Read the status before the rows: a run seen as finished here has
        # written its last row already, so the drain below cannot miss one.
        finished = status in TERMINAL_STATUSES
        while True:
            # No cursor yet means the first read, which orders by timestamp.
            since = max(after_id or 0, cursor - LOG_STREAM_LOOKBACK_IDS) if cursor else None
            sent_in_window = [] if since is None else [i for i in range(since + 1, cursor + 1) if i in sent]
            rows = await loop.run_in_executor(
                None,
                partial(
                    job_store.get_logs,
                    optimization_id,
                    after_id=since,
                    exclude_ids=sent_in_window,
                    limit=LOG_STREAM_BATCH,
                ),
            )
            fresh = [row for row in rows if row["id"] not in sent]
            if not fresh:
                break
            for row in fresh:
                sent.add(row["id"])
                sent_order.append(row["id"])
            while len(sent_order) > _SENT_IDS_KEPT:
                sent.discard(sent_order.popleft())
            cursor = max(cursor, *(row["id"] for row in fresh))
            yield {"event": "logs", "id": cursor, "data": {"entries": fresh}}
            if len(fresh) < LOG_STREAM_BATCH:
                break
        if finished:
            yield {"event": "done", "data": {"status": status}}
            return
        await asyncio.sleep(LOG_STREAM_POLL_SECONDS)
