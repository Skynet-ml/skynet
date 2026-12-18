"""Update feed of the Mac app (SKY-1303).

The Mac app asks this feed for a newer build with Electron's ``autoUpdater``
(Squirrel.Mac, default server type). Squirrel reads 204 as "no update" and
200 as an update whose ``url`` it downloads. Both answers carry
``Cache-Control: no-store``, because Squirrel's default mode may use the URL
cache and would then miss a new release. The feed is public, like Claude for
Mac's: it names only a build that anyone can download.

The release command writes ``darwin/<arch>/latest.json`` and the zip into
the private bucket that ``DESKTOP_RELEASES_BUCKET`` names. The feed answers
with a short-lived signed link to the zip, so the bucket stays private.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel

from ...config import settings

try:
    import boto3
except ImportError:
    boto3 = None

logger = logging.getLogger(__name__)

# Plain MAJOR.MINOR.PATCH: the app has no beta channel, so pre-release tags are refused.
_VERSION_PATTERN = r"^\d{1,6}\.\d{1,6}\.\d{1,6}$"
_MANIFEST_TTL_SECONDS = 60.0
# Squirrel starts the download at once; S3 checks the signature only when the download starts.
_LINK_TTL_SECONDS = 900
_NO_STORE = {"Cache-Control": "no-store"}


class DesktopUpdate(BaseModel):
    """A newer Mac app build, in the Squirrel.Mac JSON feed format."""

    url: str
    name: str
    notes: str
    pub_date: str


def _parse_version(version: str) -> tuple[int, int, int]:
    """Split a ``MAJOR.MINOR.PATCH`` version into numbers for comparison.

    Args:
        version: A version that matches ``_VERSION_PATTERN``.

    Returns:
        The three version numbers.
    """
    major, minor, patch = (int(part) for part in version.split("."))
    return major, minor, patch


def _valid_manifest(raw: Any) -> dict[str, str] | None:
    """Return the manifest fields when ``raw`` is a usable manifest.

    Args:
        raw: The decoded ``latest.json``.

    Returns:
        The version, key, notes and publish date as strings, or ``None`` when
        the version or the zip key is missing or malformed.
    """
    if not isinstance(raw, dict):
        return None
    version, key = raw.get("version"), raw.get("key")
    if not isinstance(version, str) or not re.match(_VERSION_PATTERN, version):
        return None
    if not isinstance(key, str) or not key:
        return None
    return {
        "version": version,
        "key": key,
        "notes": str(raw.get("notes") or ""),
        "pub_date": str(raw.get("pub_date") or ""),
    }


def create_desktop_updates_router(client: Any = None) -> APIRouter:
    """Build the router of the Mac app update feed.

    Args:
        client: A boto3 S3 client; ``None`` builds one from the default
            credential chain at the first request that needs it.

    Returns:
        The router with the Squirrel feed endpoint.
    """
    router = APIRouter()
    lock = threading.Lock()
    cache: dict[str, tuple[float, dict[str, str] | None]] = {}
    s3: dict[str, Any] = {"client": client}

    def s3_client() -> Any:
        """Return the S3 client, and build it on first use.

        Returns:
            The boto3 S3 client.

        Raises:
            RuntimeError: When boto3 is not installed.
        """
        if s3["client"] is None:
            if boto3 is None:
                raise RuntimeError("boto3 is not installed")
            s3["client"] = boto3.client("s3")
        return s3["client"]

    def read_manifest(bucket: str, arch: str) -> dict[str, str] | None:
        """Read the release manifest of one architecture, with a short cache.

        Args:
            bucket: The releases bucket.
            arch: The CPU architecture.

        Returns:
            The manifest fields, or ``None`` when there is no usable manifest.
        """
        cache_key = f"{bucket}/{arch}"
        now = time.monotonic()
        with lock:
            hit = cache.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]
        manifest: dict[str, str] | None = None
        try:
            body = s3_client().get_object(Bucket=bucket, Key=f"darwin/{arch}/latest.json")["Body"].read()
            manifest = _valid_manifest(json.loads(body))
            if manifest is None:
                logger.warning("desktop update manifest for %s is malformed", arch)
        except Exception as exc:
            # A missing manifest is the normal state before the first release.
            response = getattr(exc, "response", None)
            code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
            if code not in ("NoSuchKey", "404"):
                logger.warning("desktop update manifest for %s could not be read: %s", arch, exc)
        with lock:
            cache[cache_key] = (now + _MANIFEST_TTL_SECONDS, manifest)
        return manifest

    @router.get(
        "/api/desktop/darwin/{arch}/squirrel/update",
        response_model=DesktopUpdate,
        responses={204: {"description": "No newer build"}},
        summary="Mac app update feed (Squirrel)",
    )
    def squirrel_update(
        arch: Literal["arm64", "x64"],
        version: Annotated[str, Query(pattern=_VERSION_PATTERN, description="Version of the running app")],
        response: Response,
    ) -> DesktopUpdate | Response:
        """Answer the update check of a Mac app.

        Args:
            arch: The CPU architecture of the running app.
            version: The version of the running app.
            response: The response that FastAPI sends with a 200 answer.

        Returns:
            The newer build with a short-lived download link, or 204 when the
            app runs the newest build or no release exists.
        """
        bucket = settings.desktop_releases_bucket
        manifest = read_manifest(bucket, arch) if bucket else None
        if manifest is None or _parse_version(manifest["version"]) <= _parse_version(version):
            return Response(status_code=204, headers=_NO_STORE)
        url = s3_client().generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": manifest["key"]},
            ExpiresIn=_LINK_TTL_SECONDS,
        )
        response.headers.update(_NO_STORE)
        return DesktopUpdate(url=url, name=manifest["version"], notes=manifest["notes"], pub_date=manifest["pub_date"])

    return router
