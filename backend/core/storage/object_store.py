"""Object stores for the agent step log packs (SKY-710).

:class:`LocalObjectStore` keeps each object as a file under one folder. Tests
and local development use it. :class:`S3ObjectStore` keeps them in the S3
bucket that ``SKYNET_TREE_BUCKET`` names. It gets its credentials from the
default boto3 chain; the code holds none. :func:`pack_store` picks the store of
this process: the bucket, or in local mode (the Mac app) a folder (SKY-977).

:mod:`account_files` keeps the skills and the exports of an account in the same stores (SKY-1756).
"""

from __future__ import annotations

import io
import logging
import os
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..config import settings

try:
    import boto3
    from boto3.s3.transfer import TransferConfig
    from botocore.config import Config as BotoConfig
except ImportError:
    boto3 = None
    TransferConfig = None
    BotoConfig = None

logger = logging.getLogger(__name__)

# S3 takes at most 10,000 parts, so a streamed object can have up to 78 GiB.
_PART_BYTES = 8 * 1024 * 1024


class _ChunkReader(io.RawIOBase):
    """A file that reads the chunks of an iterator, one at a time."""

    def __init__(self, chunks: Iterable[bytes]) -> None:
        """Bind the reader to its chunks.

        Args:
            chunks: The bytes.
        """
        self._chunks = iter(chunks)
        self._rest = memoryview(b"")
        self.byte_size = 0

    def readable(self) -> bool:
        """Tell that the file can be read.

        Returns:
            True.
        """
        return True

    def readinto(self, buffer: Any) -> int:
        """Copy the next bytes into a buffer.

        Args:
            buffer: The buffer.

        Returns:
            The number of bytes; 0 at the end.
        """
        while not self._rest:
            chunk = next(self._chunks, None)
            if chunk is None:
                return 0
            self._rest = memoryview(chunk)
        count = min(len(buffer), len(self._rest))
        buffer[:count] = self._rest[:count]
        self._rest = self._rest[count:]
        self.byte_size += count
        return count


class LocalObjectStore:
    """Objects as files under one root folder; the key is the relative path."""

    def __init__(self, root: str | Path) -> None:
        """Bind the store to a root folder, and create the folder when it is missing.

        Args:
            root: The folder that holds the objects.
        """
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        """Return the file path of a key.

        Args:
            key: The object key.

        Returns:
            The path under the root.

        Raises:
            ValueError: When the key points outside the root.
        """
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root.resolve()):
            raise ValueError(f"object key leaves the store root: {key!r}")
        return path

    def put(self, key: str, data: bytes) -> None:
        """Write one whole object; a reader sees the old file or the full new one.

        Args:
            key: The object key.
            data: The object bytes.
        """
        self.put_stream(key, [data])

    def put_stream(self, key: str, chunks: Iterable[bytes]) -> int:
        """Write one whole object from its chunks, and hold one chunk at a time.

        Args:
            key: The object key.
            chunks: The object bytes.

        Returns:
            The size of the object.
        """
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".put-")
        try:
            with os.fdopen(handle, "wb") as file:
                for chunk in chunks:
                    file.write(chunk)
                file.flush()
                os.fsync(file.fileno())
                byte_size = file.tell()
            Path(temporary).replace(path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        return byte_size

    def path(self, key: str) -> Path:
        """Return the file of one object, for a server that sends it.

        Args:
            key: The object key.

        Returns:
            The path; the file may be missing.
        """
        return self._path(key)

    def get(self, key: str, offset: int = 0, length: int | None = None) -> bytes:
        """Read a byte range of one object.

        Args:
            key: The object key.
            offset: The first byte to read.
            length: The number of bytes to read; ``None`` reads to the end.

        Returns:
            The bytes of the range.

        Raises:
            KeyError: When no object is filed under ``key``.
        """
        try:
            with self._path(key).open("rb") as file:
                file.seek(offset)
                return file.read() if length is None else file.read(length)
        except FileNotFoundError as exc:
            raise KeyError(key) from exc

    def list(self, prefix: str) -> list[str]:
        """Return the keys that start with ``prefix``, in key order.

        Args:
            prefix: The key prefix.

        Returns:
            The matching keys; half-written temporary files are not keys.
        """
        keys = (
            path.relative_to(self._root).as_posix()
            for path in (self._root / prefix.rpartition("/")[0]).rglob("*")
            if path.is_file() and not path.name.startswith(".put-")
        )
        return sorted(key for key in keys if key.startswith(prefix))

    def delete(self, key: str) -> None:
        """Delete one object; a missing key is not an error, as in S3.

        Args:
            key: The object key.
        """
        self._path(key).unlink(missing_ok=True)

    def delete_partial(self, prefix: str, older_than: float) -> None:
        """Delete the half-written files that a crash left in one folder.

        Args:
            prefix: The folder, with its last slash.
            older_than: The age in seconds; a younger file can still be in use.
        """
        for path in self._path(prefix).glob(".put-*"):
            try:
                if path.stat().st_mtime < time.time() - older_than:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
            except OSError:
                logger.warning(
                    "Could not delete the half-written file %s; the next sweep tries again", path, exc_info=True
                )


class S3ObjectStore:
    """Objects in one S3 bucket, S3 Standard class."""

    def __init__(self, bucket: str | None = None, client: Any = None) -> None:
        """Bind the store to a bucket.

        Args:
            bucket: The bucket name; ``None`` reads ``SKYNET_TREE_BUCKET``.
            client: A boto3 S3 client; ``None`` builds one from the default
                credential chain.

        Raises:
            ValueError: When no bucket is set.
            RuntimeError: When ``client`` is ``None`` and boto3 is not installed.
        """
        self._bucket = bucket or settings.tree_bucket
        if not self._bucket:
            raise ValueError("SKYNET_TREE_BUCKET is not set")
        if client is None:
            if boto3 is None:
                raise RuntimeError("boto3 is not installed")
            client = boto3.client("s3")
        self._client = client
        self._link_client: Any = None

    def put(self, key: str, data: bytes) -> None:
        """Write one whole object.

        Args:
            key: The object key.
            data: The object bytes.
        """
        self._client.put_object(Bucket=self._bucket, Key=key, Body=data, StorageClass="STANDARD")

    def put_stream(self, key: str, chunks: Iterable[bytes]) -> int:
        """Write one whole object from its chunks, and hold only a few parts at a time.

        S3 shows the object only when every part is there. An error in
        ``chunks`` stops the upload and leaves no object.

        Args:
            key: The object key.
            chunks: The object bytes.

        Returns:
            The size of the object.
        """
        config = TransferConfig(  # ty: ignore[not-callable]
            multipart_threshold=_PART_BYTES,
            multipart_chunksize=_PART_BYTES,
            max_concurrency=2,
            preferred_transfer_client="classic",
        )
        # The default keeps ten parts in memory. boto3 has no argument for it.
        config.max_in_memory_upload_chunks = 2
        reader = _ChunkReader(chunks)
        self._client.upload_fileobj(
            io.BufferedReader(reader), self._bucket, key, ExtraArgs={"StorageClass": "STANDARD"}, Config=config
        )
        return reader.byte_size

    def link(self, key: str, seconds: int, *, filename: str, media_type: str) -> str:
        """Sign a link that downloads one object without an account.

        Args:
            key: The object key.
            seconds: How long the link works. It ends earlier when the credentials of this process end.
            filename: The name of the saved file.
            media_type: The type of the file.

        Returns:
            The link.
        """
        if self._link_client is None:
            # Without this address S3 can redirect to the region of the bucket, which breaks the signature.
            signing = BotoConfig(signature_version="s3v4", s3={"addressing_style": "virtual"})  # ty: ignore[not-callable]
            self._link_client = boto3.client("s3", config=signing)  # ty: ignore[missing-union-attribute]
        return self._link_client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self._bucket,
                "Key": key,
                "ResponseContentDisposition": f'attachment; filename="{filename}"',
                "ResponseContentType": media_type,
            },
            ExpiresIn=seconds,
        )

    def get(self, key: str, offset: int = 0, length: int | None = None) -> bytes:
        """Read a byte range of one object with an HTTP range request.

        Args:
            key: The object key.
            offset: The first byte to read.
            length: The number of bytes to read; ``None`` reads to the end.

        Returns:
            The bytes of the range.

        Raises:
            KeyError: When no object is filed under ``key``.
        """
        if length == 0:
            return b""
        end = "" if length is None else str(offset + length - 1)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key, Range=f"bytes={offset}-{end}")
        except self._client.exceptions.NoSuchKey as exc:
            raise KeyError(key) from exc
        return response["Body"].read()

    def list(self, prefix: str) -> list[str]:
        """Return the keys that start with ``prefix``, in key order.

        Args:
            prefix: The key prefix.

        Returns:
            The matching keys.
        """
        pages = self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=prefix)
        return sorted(item["Key"] for page in pages for item in page.get("Contents", []))

    def delete(self, key: str) -> None:
        """Delete one object; a missing key is not an error.

        Args:
            key: The object key.
        """
        self._client.delete_object(Bucket=self._bucket, Key=key)


def pack_store() -> LocalObjectStore | S3ObjectStore | None:
    """Return the store of the step log packs and tree objects for this process.

    Returns:
        The S3 store when ``SKYNET_TREE_BUCKET`` is set; else, in local mode, a folder under
        ``local_state_dir``, because the Mac app has no bucket; else ``None``.
    """
    if settings.tree_bucket:
        return S3ObjectStore()
    if settings.local_mode and settings.local_state_dir:
        return LocalObjectStore(Path(settings.local_state_dir).expanduser() / "objects")
    return None
