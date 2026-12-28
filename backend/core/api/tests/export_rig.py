"""Download an account export in a test, as the Settings page does (SKY-1756)."""

from __future__ import annotations

import time
from typing import Any

from fastapi.testclient import TestClient

from .. import account_export_job


def wait_for_builds() -> None:
    """Wait until no export builds on this server. A test database with one connection needs this before a read."""
    end = time.monotonic() + 30
    while account_export_job._running:
        assert time.monotonic() < end, "the export did not end"
        time.sleep(0.005)


def download_export(client: TestClient, export_format: str = "json", headers: dict[str, str] | None = None) -> Any:
    """Start an export, wait for it, make a link and open it.

    Args:
        client: The client of the owner.
        export_format: The format.
        headers: The proof of the owner. The download itself sends none.

    Returns:
        The answer of the download.
    """
    started = client.post("/account/export/start", params={"format": export_format}, headers=headers)
    assert (started.status_code, started.json()["state"]) == (202, "building"), started.text
    wait_for_builds()
    link = client.post("/account/export/link", headers=headers)
    assert link.status_code == 200, link.text
    return client.get(link.json()["url"])
