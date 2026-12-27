"""Tests for the choice of the step log pack store (SKY-977)."""

from __future__ import annotations

import hashlib
import io
import os
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.config import Config

from core.storage import object_store
from core.storage.object_store import LocalObjectStore, S3ObjectStore, pack_store


def test_a_local_build_with_no_bucket_keeps_packs_under_its_state_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Mac app has no bucket, so its packs go to a folder under the local state.

    Args:
        monkeypatch: The test's patcher.
        tmp_path: The local state folder.
    """
    monkeypatch.setattr(object_store.settings, "tree_bucket", None)
    monkeypatch.setattr(object_store.settings, "local_mode", True)
    monkeypatch.setattr(object_store.settings, "local_state_dir", str(tmp_path))

    store = pack_store()

    assert isinstance(store, LocalObjectStore)
    store.put("packs/a", b"x")
    assert (tmp_path / "objects" / "packs" / "a").read_bytes() == b"x"


def test_a_bucket_wins_over_the_local_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A build with a bucket keeps its packs in S3, also in local mode.

    Args:
        monkeypatch: The test's patcher.
        tmp_path: The local state folder.
    """
    monkeypatch.setattr(object_store.settings, "tree_bucket", "packs-bucket")
    monkeypatch.setattr(object_store.settings, "local_mode", True)
    monkeypatch.setattr(object_store.settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(object_store, "boto3", type("Boto", (), {"client": staticmethod(lambda name: object())}))

    assert isinstance(pack_store(), S3ObjectStore)


@pytest.mark.parametrize(("local_mode", "state_dir"), [(False, "state"), (True, "")], ids=["hosted", "no-state-dir"])
def test_a_build_with_no_bucket_and_no_local_folder_has_no_store(
    monkeypatch: pytest.MonkeyPatch, local_mode: bool, state_dir: str
) -> None:
    """A hosted build with no bucket has no store, so the engine loop refuses to start.

    Args:
        monkeypatch: The test's patcher.
        local_mode: Whether the build is the Mac app.
        state_dir: The local state folder setting.
    """
    monkeypatch.setattr(object_store.settings, "tree_bucket", None)
    monkeypatch.setattr(object_store.settings, "local_mode", local_mode)
    monkeypatch.setattr(object_store.settings, "local_state_dir", state_dir)

    assert pack_store() is None


def test_the_local_store_deletes_a_file_and_ignores_a_missing_one(tmp_path: Path) -> None:
    """Delete a local pack file; a second delete of the same key is not an error, as in S3.

    Args:
        tmp_path: The store root.
    """
    store = LocalObjectStore(tmp_path)
    store.put("packs/a", b"x")

    store.delete("packs/a")
    store.delete("packs/a")

    assert store.list("packs/") == []
    with pytest.raises(ValueError):
        store.delete("../outside")


def test_a_local_stream_that_breaks_leaves_nothing(tmp_path: Path) -> None:
    """A stream becomes an object only when it is whole, and a later pass deletes the rest of a crash.

    Args:
        tmp_path: The store root.
    """
    store = LocalObjectStore(tmp_path)

    def parts() -> Iterator[bytes]:
        """Break after the first part."""
        yield b"one"
        raise OSError("broken")

    with pytest.raises(OSError, match="broken"):
        store.put_stream("exports/a", parts())
    assert list((tmp_path / "exports").iterdir()) == []

    assert store.put_stream("exports/a", iter([b"one", b"", b"two"])) == 6
    assert store.get("exports/a") == b"onetwo"
    crashed = tmp_path / "exports" / ".put-crashed"
    crashed.write_bytes(b"half")
    store.delete_partial("exports/", 3600)
    assert crashed.exists()
    os.utime(crashed, (0, 0))
    store.delete_partial("exports/", 3600)
    assert not crashed.exists()
    assert store.list("exports/") == ["exports/a"]


class _FakeS3:
    """A bucket behind the real boto3 client. No request leaves this process."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Answer the requests of a new client.

        Args:
            monkeypatch: The test's patcher.
        """
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
        monkeypatch.delenv("AWS_SESSION_TOKEN", raising=False)
        monkeypatch.delenv("AWS_PROFILE", raising=False)
        # Without checksums in the body, the fake reads the same bytes that the store sends.
        self.client = boto3.client("s3", config=Config(request_checksum_calculation="when_required"))
        self.client.meta.events.register("before-send.s3", self._answer)
        self.calls: list[str] = []
        self.parts: dict[int, tuple[int, str]] = {}

    def _answer(self, request: Any, **_kwargs: Any) -> AWSResponse:
        """Answer one request as S3 does.

        Args:
            request: The signed request.
            **_kwargs: The rest of the event.

        Returns:
            The answer.
        """
        query = parse_qs(urlsplit(request.url).query, keep_blank_values=True)
        body, headers = b"", {"ETag": '"tag"'}
        if "uploads" in query:
            self.calls.append("create")
            body = b"<InitiateMultipartUploadResult><UploadId>up</UploadId></InitiateMultipartUploadResult>"
        elif "partNumber" in query:
            size, digest = 0, hashlib.sha256()
            while data := request.body.read(64 * 1024):
                size += len(data)
                digest.update(data)
            self.parts[int(query["partNumber"][0])] = (size, digest.hexdigest())
        elif request.method == "DELETE":
            self.calls.append("abort")
        else:
            self.calls.append("complete" if "uploadId" in query else request.method)
            body = b"<CompleteMultipartUploadResult><ETag>x</ETag></CompleteMultipartUploadResult>"
        return AWSResponse(request.url, 200, headers, _Raw(body))


class _Raw(io.BytesIO):
    """The body of an answer, in the form that botocore reads."""

    def stream(self) -> Iterator[bytes]:
        """Give the body.

        Yields:
            The bytes.
        """
        yield self.read()


def test_an_s3_stream_holds_only_some_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream of 160 MB goes up in order in parts of 8 MiB, and a small part of it is in memory.

    Args:
        monkeypatch: The test's patcher.
    """
    s3 = _FakeS3(monkeypatch)
    chunk, count, part = b"x" * 100_000, 1600, 8 * 1024 * 1024
    tracemalloc.start()
    try:
        size = S3ObjectStore("bucket", s3.client).put_stream("exports/a", (chunk for _ in range(count)))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert size == len(chunk) * count
    assert s3.calls == ["create", "complete"]
    sizes = [min(part, size - start) for start in range(0, size, part)]
    assert [s3.parts[number + 1] for number in range(len(s3.parts))] == [
        (length, hashlib.sha256(b"x" * length).hexdigest()) for length in sizes
    ]
    assert peak < 7 * part


def test_an_s3_stream_that_breaks_is_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    """S3 never gets the end of a broken stream, so it shows no object.

    Args:
        monkeypatch: The test's patcher.
    """
    s3 = _FakeS3(monkeypatch)

    def parts() -> Iterator[bytes]:
        """Break after two parts."""
        for _ in range(17):
            yield b"x" * 1024 * 1024
        raise OSError("broken")

    with pytest.raises(OSError, match="broken"):
        S3ObjectStore("bucket", s3.client).put_stream("exports/a", parts())
    assert s3.calls == ["create", "abort"]


def test_an_s3_link_names_the_file_and_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """The link goes to the bucket's own address in its region, for one object and a short time.

    Args:
        monkeypatch: The test's patcher.
    """
    s3 = _FakeS3(monkeypatch)
    link = S3ObjectStore("bucket", s3.client).link("exports/a", 60, filename="my.zip", media_type="application/zip")

    url = urlsplit(link)
    query = {name: values[0] for name, values in parse_qs(url.query).items()}
    assert (url.scheme, url.path) == ("https", "/exports/a")
    assert url.netloc == "bucket.s3.us-east-2.amazonaws.com"
    assert query["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256"
    assert query["X-Amz-Expires"] == "60"
    assert query["response-content-disposition"] == 'attachment; filename="my.zip"'
    assert query["response-content-type"] == "application/zip"


def test_a_locked_partial_file_does_not_stop_the_cleanup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The other half-written files go, and the log names the file that stays."""
    store = LocalObjectStore(tmp_path)
    crashed = [tmp_path / "exports" / f".put-{name}" for name in "abc"]
    crashed[0].parent.mkdir()
    for path in crashed:
        path.write_bytes(b"half")
        os.utime(path, (0, 0))
    unlink = Path.unlink
    calls: list[Path] = []

    def locked_once(path: Path, missing_ok: bool = False) -> None:
        """Fail for the first file, in the order of the folder.

        Args:
            path: The file.
            missing_ok: As in ``Path.unlink``.

        Raises:
            PermissionError: For the first file.
        """
        calls.append(path)
        if len(calls) == 1:
            raise PermissionError("locked")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", locked_once)
    store.delete_partial("exports/", 3600)
    assert [path for path in crashed if path.exists()] == [calls[0]]
