"""Tests for the Mac app update feed (SKY-1303)."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.api.routers.desktop_updates import create_desktop_updates_router
from core.config import settings

BUCKET = "skynet-staging-desktop-releases"
FEED = "/api/desktop/darwin/{arch}/squirrel/update"


class NoSuchKeyError(Exception):
    """Stand-in for botocore's ClientError with the NoSuchKey code."""

    response = {"Error": {"Code": "NoSuchKey"}}


class FakeS3:
    """In-memory S3 client with the two calls the feed makes."""

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        """Hold the objects of the releases bucket.

        Args:
            objects: Object bytes by key.
        """
        self.objects = objects or {}
        self.reads = 0

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803 - boto3 argument names
        """Return one object, or raise like S3 for a missing key.

        Args:
            Bucket: The bucket name.
            Key: The object key.

        Returns:
            The response with a readable ``Body``.
        """
        assert Bucket == BUCKET
        self.reads += 1
        if Key not in self.objects:
            raise NoSuchKeyError(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def generate_presigned_url(self, operation: str, Params: dict[str, str], ExpiresIn: int) -> str:  # noqa: N803
        """Return a fake signed link that names the object and its lifetime.

        Args:
            operation: The S3 operation.
            Params: The bucket and key.
            ExpiresIn: The link lifetime in seconds.

        Returns:
            The fake link.
        """
        assert operation == "get_object"
        return f"https://s3.example/{Params['Bucket']}/{Params['Key']}?expires={ExpiresIn}"


def _manifest(version: str = "1.2.0", **extra: Any) -> bytes:
    """Encode a release manifest.

    Args:
        version: The released version.
        **extra: Fields that replace the defaults.

    Returns:
        The manifest JSON bytes.
    """
    body = {
        "version": version,
        "key": f"darwin/arm64/Skynet-{version}-mac-arm64.zip",
        "notes": "Faster startup.",
        "pub_date": "2026-12-18T10:00:00Z",
        "sha512": "abc",
    }
    body.update(extra)
    return json.dumps(body).encode()


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the feed at the test releases bucket."""
    monkeypatch.setattr(settings, "desktop_releases_bucket", BUCKET)


def _client(s3: FakeS3) -> TestClient:
    """Build a test client for an app with only the feed router.

    Args:
        s3: The fake S3 client.

    Returns:
        The test client.
    """
    app = FastAPI()
    app.include_router(create_desktop_updates_router(client=s3))
    return TestClient(app)


def _get(s3: FakeS3, version: str, arch: str = "arm64") -> Any:
    """Ask the feed for an update.

    Args:
        s3: The fake S3 client.
        version: The version of the running app.
        arch: The architecture of the running app.

    Returns:
        The HTTP response.
    """
    return _client(s3).get(FEED.format(arch=arch), params={"version": version})


@pytest.mark.usefixtures("bucket")
def test_no_manifest_means_no_update() -> None:
    """Before the first release the feed answers 204."""
    assert _get(FakeS3(), "0.1.0").status_code == 204


@pytest.mark.usefixtures("bucket")
def test_older_app_gets_the_newer_build() -> None:
    """An app older than the manifest gets a signed link to the zip."""
    response = _get(FakeS3({"darwin/arm64/latest.json": _manifest("1.2.0")}), "1.1.9")
    assert response.status_code == 200
    assert response.json() == {
        "url": f"https://s3.example/{BUCKET}/darwin/arm64/Skynet-1.2.0-mac-arm64.zip?expires=900",
        "name": "1.2.0",
        "notes": "Faster startup.",
        "pub_date": "2026-12-18T10:00:00Z",
    }


@pytest.mark.usefixtures("bucket")
def test_versions_compare_as_numbers() -> None:
    """1.10.0 is newer than 1.9.0, though it sorts lower as text."""
    assert _get(FakeS3({"darwin/arm64/latest.json": _manifest("1.10.0")}), "1.9.0").status_code == 200


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize(("running", "status"), [("1.1.9", 200), ("1.2.0", 204)])
def test_feed_answers_are_not_cached(running: str, status: int) -> None:
    """Both answers say no-store, so Squirrel's URL cache never hides a new release."""
    response = _get(FakeS3({"darwin/arm64/latest.json": _manifest("1.2.0")}), running)
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize("running", ["1.2.0", "1.2.1", "2.0.0"])
def test_same_or_newer_app_gets_no_update(running: str) -> None:
    """An app on the released version or newer gets 204."""
    assert _get(FakeS3({"darwin/arm64/latest.json": _manifest("1.2.0")}), running).status_code == 204


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize("version", ["", "1.2", "1.2.3-beta.1", "1.2.3-preview.1", "v1.2.3", "1.2.3.4", "../1.2.3"])
def test_bad_version_is_refused(version: str) -> None:
    """A version that is not a stable or a preview version gets 422."""
    assert _get(FakeS3(), version).status_code == 422


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize("arch", ["universal", "ia32", "..", "ARM64"])
def test_bad_arch_is_refused(arch: str) -> None:
    """Only arm64 and x64 have a feed."""
    assert _get(FakeS3(), "1.0.0", arch=arch).status_code in (404, 422)


def test_unset_bucket_means_no_update(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a releases bucket the feed answers 204 and reads nothing."""
    monkeypatch.setattr(settings, "desktop_releases_bucket", "")
    s3 = FakeS3({"darwin/arm64/latest.json": _manifest("9.0.0")})
    assert _get(s3, "0.1.0").status_code == 204
    assert s3.reads == 0


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize(
    "body",
    [b"not json", b"[]", _manifest("1.2"), _manifest("9.0.0", key=""), _manifest("9.0.0", key=None)],
)
def test_malformed_manifest_means_no_update(body: bytes) -> None:
    """A broken manifest never sends the app a bad link."""
    assert _get(FakeS3({"darwin/arm64/latest.json": body}), "0.1.0").status_code == 204


@pytest.mark.usefixtures("bucket")
def test_manifest_is_cached() -> None:
    """Repeated checks within the cache time read the manifest once."""
    s3 = FakeS3({"darwin/arm64/latest.json": _manifest("1.2.0")})
    client = _client(s3)
    for _ in range(3):
        assert client.get(FEED.format(arch="arm64"), params={"version": "1.0.0"}).status_code == 200
    assert s3.reads == 1


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize(
    "path", ["win32/x64/squirrel/update", "win32/arm64/squirrel/update", "darwin/win32/squirrel/update"]
)
def test_windows_gets_no_mac_update(path: str) -> None:
    """The Squirrel feed is for Macs only: Windows gets an error, never a Mac build or "no update"."""
    s3 = FakeS3({"darwin/arm64/latest.json": _manifest(), "darwin/x64/latest.json": _manifest()})
    response = _client(s3).get(f"/api/desktop/{path}", params={"version": "0.1.0"})
    assert response.status_code in {404, 422}
    assert s3.reads == 0


PREVIEW_KEY = "darwin/arm64/preview/latest.json"


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize(
    ("running", "status"),
    [
        ("1.2.0", 200),
        ("1.3.0-preview.20270101.1", 200),
        ("1.3.0-preview.20270101.2", 204),
        ("1.3.0-preview.20270102.1", 204),
        ("1.3.0", 204),
    ],
)
def test_preview_channel_offers_newer_previews(running: str, status: int) -> None:
    """The preview channel compares the date and number, and a stable version beats its own previews."""
    s3 = FakeS3({PREVIEW_KEY: _manifest("1.3.0-preview.20270101.2"), "darwin/arm64/latest.json": _manifest("9.0.0")})
    response = _client(s3).get(FEED.format(arch="arm64"), params={"version": running, "channel": "preview"})
    assert response.status_code == status
    if status == 200:
        assert response.json()["name"] == "1.3.0-preview.20270101.2"


@pytest.mark.usefixtures("bucket")
def test_channels_do_not_mix() -> None:
    """Each channel reads only its own feed, also from the cache, and refuses a build of the other one."""
    s3 = FakeS3({"darwin/arm64/latest.json": _manifest("1.3.0")})
    client = _client(s3)
    ask = {"version": "1.3.0-preview.20270101.1"}
    url = FEED.format(arch="arm64")
    assert client.get(url, params=ask).json()["name"] == "1.3.0"
    assert client.get(url, params={**ask, "channel": "preview"}).status_code == 204
    assert client.get(url, params={**ask, "channel": "beta"}).status_code == 422
    for key, channel, version in [
        (PREVIEW_KEY, "preview", "9.0.0"),
        ("darwin/arm64/latest.json", "stable", "9.0.0-preview.20270101.1"),
    ]:
        wrong = _client(FakeS3({key: _manifest(version)}))
        assert wrong.get(url, params={**ask, "channel": channel}).status_code == 204


DIGEST = "A" * 86 + "=="
SIGNATURE = "B" * 86 + "=="
DATABASE = {"engine": 191, "revisions": ["3c4a41ece580"]}


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize("package", ["win32", "linux-appimage", "linux-deb"])
def test_installer_feed_reads_only_its_own_folder(package: str) -> None:
    """Each package gets its own file, with the digest and the database changes."""
    s3 = FakeS3({f"{package}/x64/latest.json": _manifest("1.2.0", key=f"{package}/app", sha512=DIGEST, signature=SIGNATURE, database=DATABASE)})
    client = _client(s3)
    response = client.get(f"/api/desktop/{package}/x64/update", params={"version": "1.1.0"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert (body["name"], body["sha512"], body["signature"], body["database"]) == ("1.2.0", DIGEST, SIGNATURE, DATABASE)
    assert f"/{package}/app?" in body["url"]
    assert client.get(f"/api/desktop/{package}/x64/update", params={"version": "1.2.0"}).status_code == 204
    others = {"win32", "linux-appimage", "linux-deb"} - {package}
    for other in others:
        assert client.get(f"/api/desktop/{other}/x64/update", params={"version": "1.1.0"}).status_code == 204


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize("field", ["sha512", "signature"])
@pytest.mark.parametrize("value", [None, "", "short", 7])
def test_installer_feed_offers_no_file_without_a_digest_and_a_signature(field: str, value: Any) -> None:
    """The app cannot check such a file, so it must not see it."""
    manifest = _manifest("1.2.0", **{"sha512": DIGEST, "signature": SIGNATURE, field: value})
    s3 = FakeS3({"win32/x64/latest.json": manifest})
    assert _client(s3).get("/api/desktop/win32/x64/update", params={"version": "1.1.0"}).status_code == 204


@pytest.mark.usefixtures("bucket")
def test_an_older_build_comes_only_when_the_app_asks_for_it() -> None:
    """A preview app that moves to stable gets the older stable build, and the same build is never an update."""
    s3 = FakeS3({"darwin/arm64/latest.json": _manifest("1.2.0", database=DATABASE)})
    client = _client(s3)

    def ask(version: str, **extra: str) -> Any:
        """Ask the Mac feed.

        Args:
            version: The running version.
            **extra: More query parameters.

        Returns:
            The response.
        """
        return client.get(FEED.format(arch="arm64"), params={"version": version, **extra})

    assert ask("1.3.0-preview.20270101.1").status_code == 204
    older = ask("1.3.0-preview.20270101.1", downgrade="1")
    assert older.status_code == 200
    assert older.json()["name"] == "1.2.0"
    assert older.json()["database"] == DATABASE
    assert ask("1.2.0", downgrade="1").status_code == 204


@pytest.mark.usefixtures("bucket")
def test_an_old_manifest_gives_the_same_answer_as_before() -> None:
    """A release without the database changes adds no field to the Squirrel answer."""
    s3 = FakeS3({"darwin/arm64/latest.json": _manifest("1.2.0")})
    body = _client(s3).get(FEED.format(arch="arm64"), params={"version": "1.0.0"}).json()
    assert set(body) == {"url", "name", "notes", "pub_date"}
