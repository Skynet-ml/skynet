"""Update feeds of the desktop app (SKY-1303).

The Mac app asks this feed for a newer build with Electron's ``autoUpdater``
(Squirrel.Mac, default server type). Squirrel reads 204 as "no update" and
200 as an update whose ``url`` it downloads. Both answers carry
``Cache-Control: no-store``, because Squirrel's default mode may use the URL
cache and would then miss a new release. The feed is public, like Claude for
Mac's: it names only a build that anyone can download.

The app chooses a channel. The stable feed is ``darwin/<arch>/latest.json``, and
the preview feed is ``darwin/<arch>/preview/latest.json``. The release command
writes the manifest and the zip into the private bucket that ``DESKTOP_RELEASES_BUCKET`` names. The feed answers
with a short-lived signed link to the zip, so the bucket stays private.

Windows and Linux have feeds of their own, because their apps install the file
themselves: ``win32/x64``, ``linux-appimage/x64`` and ``linux-deb/x64``, each
with the same two channels. Their answer must carry the SHA-512 of the file.

A manifest can name the database changes that its build knows (``database``).
The app compares them with its own before it changes the channel, because an
older build cannot open a database that a newer one changed.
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

# A preview build is MAJOR.MINOR.PATCH-preview.YYYYMMDD.N. Every other pre-release tag is refused.
_VERSION_PATTERN = r"^\d{1,6}\.\d{1,6}\.\d{1,6}(-preview\.\d{8}\.\d{1,6})?$"
_MANIFEST_TTL_SECONDS = 60.0
# Squirrel starts the download at once; S3 checks the signature only when the download starts.
_LINK_TTL_SECONDS = 900
_NO_STORE = {"Cache-Control": "no-store"}
# A SHA-512 and an Ed25519 signature both have 64 bytes.
_BASE64_64_BYTES = re.compile(r"[A-Za-z0-9+/]{86}==")


class DesktopUpdate(BaseModel):
    """A newer Mac app build, in the Squirrel.Mac JSON feed format."""

    url: str
    name: str
    notes: str
    pub_date: str
    database: dict[str, Any] | None = None


# The same answer for the apps that install the file themselves. They check the signature with their own key.
class DesktopInstallerUpdate(BaseModel):
    url: str
    name: str
    notes: str
    pub_date: str
    sha512: str
    signature: str
    database: dict[str, Any] | None = None


def _parse_version(version: str) -> tuple[int, ...]:
    """Split a version into numbers for comparison.

    Args:
        version: A version that matches ``_VERSION_PATTERN``.

    Returns:
        The three version numbers, then the preview date and number. A stable
        version sorts after all previews of the same version.
    """
    release, _, preview = version.partition("-preview.")
    numbers = tuple(int(part) for part in release.split("."))
    return (*numbers, 0, *(int(part) for part in preview.split("."))) if preview else (*numbers, 1)


def _valid_manifest(raw: Any, channel: str) -> dict[str, Any] | None:
    """Return the manifest fields when ``raw`` is a usable manifest.

    Args:
        raw: The decoded ``latest.json``.
        channel: The channel of the feed.

    Returns:
        The version, key, notes and publish date as strings, with the digest, the
        signature and the database changes when they are usable, or ``None`` when the version
        or the file key is missing or malformed, or the version is of another
        channel.
    """
    if not isinstance(raw, dict):
        return None
    version, key = raw.get("version"), raw.get("key")
    if not isinstance(version, str) or not re.match(_VERSION_PATTERN, version):
        return None
    if ("-preview." in version) != (channel == "preview"):
        return None
    if not isinstance(key, str) or not key:
        return None
    digest, signature, database = raw.get("sha512"), raw.get("signature"), raw.get("database")
    return {
        "version": version,
        "key": key,
        "notes": str(raw.get("notes") or ""),
        "pub_date": str(raw.get("pub_date") or ""),
        "sha512": digest if isinstance(digest, str) and _BASE64_64_BYTES.fullmatch(digest) else None,
        "signature": signature if isinstance(signature, str) and _BASE64_64_BYTES.fullmatch(signature) else None,
        "database": database if isinstance(database, dict) else None,
    }


def create_desktop_updates_router(client: Any = None) -> APIRouter:
    """Build the router of the desktop app update feeds.

    Args:
        client: A boto3 S3 client; ``None`` builds one from the default
            credential chain at the first request that needs it.

    Returns:
        The router with the Squirrel feed and the installer feed.
    """
    router = APIRouter()
    lock = threading.Lock()
    cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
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

    def read_manifest(bucket: str, build: str, channel: str) -> dict[str, Any] | None:
        """Read the release manifest of one channel, with a short cache.

        Args:
            bucket: The releases bucket.
            build: The folder of the system and CPU architecture.
            channel: The update channel.

        Returns:
            The manifest fields, or ``None`` when there is no usable manifest.
        """
        folder = f"{build}/preview" if channel == "preview" else build
        cache_key = f"{bucket}/{folder}"
        now = time.monotonic()
        with lock:
            hit = cache.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]
        manifest: dict[str, Any] | None = None
        try:
            body = s3_client().get_object(Bucket=bucket, Key=f"{folder}/latest.json")["Body"].read()
            manifest = _valid_manifest(json.loads(body), channel)
            if manifest is None:
                logger.warning("desktop update manifest in %s is malformed", folder)
        except Exception as exc:
            # A missing manifest is the normal state before the first release.
            response = getattr(exc, "response", None)
            code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
            if code not in ("NoSuchKey", "404"):
                logger.warning("desktop update manifest in %s could not be read: %s", folder, exc)
        with lock:
            cache[cache_key] = (now + _MANIFEST_TTL_SECONDS, manifest)
        return manifest

    def offered(build: str, channel: str, version: str, downgrade: bool) -> dict[str, Any] | None:
        """Return the build that the app can take, with a short-lived link.

        Args:
            build: The folder of the system and CPU architecture.
            channel: The channel that the user chose.
            version: The version of the running app.
            downgrade: Also offer a build that is older than the running one.

        Returns:
            The fields of the answer, or ``None`` when there is no such build.
        """
        bucket = settings.desktop_releases_bucket
        manifest = read_manifest(bucket, build, channel) if bucket else None
        if manifest is None or manifest["version"] == version:
            return None
        if not downgrade and _parse_version(manifest["version"]) < _parse_version(version):
            return None
        url = s3_client().generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": manifest["key"]},
            ExpiresIn=_LINK_TTL_SECONDS,
        )
        return {**manifest, "url": url, "name": manifest["version"]}

    @router.get(
        "/api/desktop/darwin/{arch}/squirrel/update",
        response_model=DesktopUpdate,
        response_model_exclude_none=True,
        responses={204: {"description": "No newer build"}},
        summary="Mac app update feed (Squirrel)",
    )
    def squirrel_update(
        arch: Literal["arm64", "x64"],
        version: Annotated[str, Query(pattern=_VERSION_PATTERN, description="Version of the running app")],
        response: Response,
        channel: Annotated[Literal["stable", "preview"], Query(description="Channel that the user chose")] = "stable",
        downgrade: Annotated[bool, Query(description="Also offer an older build, after a change of the channel")] = False,
    ) -> DesktopUpdate | Response:
        """Answer the update check of a Mac app.

        Args:
            arch: The CPU architecture of the running app.
            version: The version of the running app.
            response: The response that FastAPI sends with a 200 answer.
            channel: The channel that the user chose in the app.
            downgrade: True when the chosen channel is not that of the running app.

        Returns:
            The newer build with a short-lived download link, or 204 when the
            app runs the newest build or the channel has no release.
        """
        update = offered(f"darwin/{arch}", channel, version, downgrade)
        if update is None:
            return Response(status_code=204, headers=_NO_STORE)
        response.headers.update(_NO_STORE)
        return DesktopUpdate(**{name: update[name] for name in DesktopUpdate.model_fields})

    @router.get(
        "/api/desktop/{package}/{arch}/update",
        response_model=DesktopInstallerUpdate,
        response_model_exclude_none=True,
        responses={204: {"description": "No newer build"}},
        summary="Windows and Linux app update feed",
    )
    def installer_update(
        package: Literal["win32", "linux-appimage", "linux-deb"],
        arch: Literal["x64"],
        version: Annotated[str, Query(pattern=_VERSION_PATTERN, description="Version of the running app")],
        response: Response,
        channel: Annotated[Literal["stable", "preview"], Query(description="Channel that the user chose")] = "stable",
        downgrade: Annotated[bool, Query(description="Also offer an older build, after a change of the channel")] = False,
    ) -> DesktopInstallerUpdate | Response:
        """Answer the update check of a Windows or Linux app.

        Args:
            package: The system and the kind of file that installed the app.
            arch: The CPU architecture of the running app.
            version: The version of the running app.
            response: The response that FastAPI sends with a 200 answer.
            channel: The channel that the user chose in the app.
            downgrade: True when the chosen channel is not that of the running app.

        Returns:
            The newer build with a short-lived download link and its digest, or
            204 when there is none. A build without a digest or a signature is not offered.
        """
        update = offered(f"{package}/{arch}", channel, version, downgrade)
        if update is None or update["sha512"] is None or update["signature"] is None:
            return Response(status_code=204, headers=_NO_STORE)
        response.headers.update(_NO_STORE)
        return DesktopInstallerUpdate(**{name: update[name] for name in DesktopInstallerUpdate.model_fields})

    return router
