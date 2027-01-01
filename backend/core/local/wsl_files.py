"""Read files of the Linux system that runs the engine, without a way for a link to change which files these are.

An agent can work in the folders that Skynet reads there. It can put a link in the place of a file or of a folder above
it at any moment, so a check of the path before or after the read is not enough. The engine's own Node opens each file
and asks Linux where the open file is. What is open cannot change its place for another one, so only then it is read.
"""

from __future__ import annotations

import os
import shlex
import struct
import tempfile
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import IO, Literal, NamedTuple

from ..config import settings
from . import wsl_engine

Kind = Literal["file", "folder", "absent", "refused", "unreadable", "changed"]

_SECONDS = 20.0
_CHUNK = 1024 * 1024
# The size of a file, or one of the marks below, then the time of its last change.
_HEAD = struct.Struct(">qd")
# What can be at a path, by the mark in place of the size. A link and a file that is somewhere else are "refused".
_KINDS: dict[int, Kind] = {-1: "absent", -2: "folder", -3: "refused", -4: "unreadable"}
# It follows the last file. An answer that stopped early does not have it.
_END = b"\nskynet-files-0\n"
# The paths come on stdin, one on each line. A file that grows is cut at its first size. One that shrinks or fails gets
# zeros up to that size, and the byte after each path tells it.
_SCRIPT = r"""
const fs = require("fs"), { O_RDONLY, O_NOFOLLOW, O_NONBLOCK } = fs.constants;
const send = (bytes) => { for (let at = 0; at < bytes.length; ) at += fs.writeSync(1, bytes, at); };
for (const path of fs.readFileSync(0, "utf8").split("\n").slice(0, -1)) {
  let fd, left = -3, time = 0;
  try { fd = fs.openSync(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK); }
  catch (error) { left = { ENOENT: -1, ENOTDIR: -1, EACCES: -4 }[error.code] ?? -3; }
  if (fd !== undefined && fs.readlinkSync("/proc/self/fd/" + fd, "buffer").equals(Buffer.from(path))) {
    const stat = fs.fstatSync(fd);
    time = stat.mtimeMs / 1000;
    left = stat.isFile() ? stat.size : stat.isDirectory() ? -2 : -3;
  }
  const head = Buffer.alloc(16);
  head.writeBigInt64BE(BigInt(left));
  head.writeDoubleBE(time, 8);
  send(head);
  const chunk = Buffer.allocUnsafe(Math.min(Math.max(left, 0), 1048576));
  let whole = 1;
  while (left > 0) {
    let size = 0;
    if (whole) try { size = fs.readSync(fd, chunk, 0, Math.min(chunk.length, left), null); } catch {}
    if (!size) {
      whole = 0;
      size = Math.min(chunk.length, left);
      chunk.fill(0);
    }
    send(chunk.subarray(0, size));
    left -= size;
  }
  send(Buffer.from([whole]));
  if (fd !== undefined) fs.closeSync(fd);
}
send(Buffer.from("\nskynet-files-0\n"));
"""


class Found(NamedTuple):
    """What is at one path."""

    index: int
    kind: Kind
    changed: float
    # The bytes of a file, to read before the next one. A file that changed during the read has none.
    content: Iterator[bytes]


class SilentError(OSError):
    """The Linux system did not answer, or it has no Node of the engine."""


class TooLargeError(OSError):
    """The files are larger than the caller allows."""


class ChangedError(OSError):
    """The answer stopped early."""


def long_path(path: Path) -> Path:
    """Name a folder of this computer so that Windows takes paths over 260 characters below it.

    Args:
        path: The folder.

    Returns:
        Its real path, on Windows with the prefix for long paths.
    """
    real = str(path.resolve())
    return Path(real if os.name != "nt" or real.startswith("\\\\") else f"\\\\?\\{real}")


def read(
    paths: Sequence[str], most: int, seconds: float = _SECONDS, near: str | os.PathLike[str] | None = None
) -> Iterator[Found]:
    """Read files and the times of folders. Blocking.

    Args:
        paths: The real path of each, with no link in any part.
        most: The most bytes of all files together.
        seconds: How long it may take.
        near: The folder of this computer that gets the answer until the end of the read.

    Yields:
        What is at each path, in order. A path that is not plain is left out.

    Raises:
        SilentError: The Linux system did not answer.
        TooLargeError: The files have more bytes than ``most``.
        ChangedError: The answer stopped early.
    """
    # A path that is not plain would be another path on the way.
    plain = [index for index, path in enumerate(paths) if wsl_engine.is_plain(path)]
    if not plain:
        return
    node, end = shlex.quote(f"{settings.engine_wsl_root}/node"), f"END-{uuid.uuid4().hex}"
    limit = most + (_HEAD.size + 1) * len(plain) + len(_END)
    script = (
        f"[ -x {node} ] || exit 1\n{{ {node} -e {shlex.quote(_SCRIPT)} 2>/dev/null; }} <<'{end}' | head -c {limit + 1}\n"
        + "".join(f"{paths[index]}\n" for index in plain)
        + f"{end}\n"
    )
    with tempfile.TemporaryFile(dir=near) as answer:
        if wsl_engine._run(script, seconds, answer) is None:
            raise SilentError("The Linux system did not answer.")
        size = answer.seek(0, 2)
        # First, because the bytes of a file could look like the end at the place of the cut.
        if size > limit:
            raise TooLargeError("The files of the Linux system are too large.")
        last = size - len(_END)
        answer.seek(max(0, last))
        if answer.read() != _END:
            raise ChangedError("The files of the Linux system changed during the read.")
        at = 0
        for index in plain:
            answer.seek(at)
            head = answer.read(_HEAD.size)
            at += _HEAD.size
            mark, changed = _HEAD.unpack(head) if at <= last else (0, 0.0)
            length = max(mark, 0)
            if at + length + 1 > last:
                raise ChangedError("The files of the Linux system changed during the read.")
            answer.seek(at + length)
            whole = answer.read(1) == b"\x01"
            kind = _KINDS.get(mark, "file") if whole else "changed"
            yield Found(index, kind, changed, _content(answer, at, length if whole else 0))
            at += length + 1
        if at != last:
            raise ChangedError("The files of the Linux system changed during the read.")


def _content(answer: IO[bytes], at: int, length: int) -> Iterator[bytes]:
    """Read one file of the answer.

    Args:
        answer: The answer.
        at: Where the file starts.
        length: Its size.

    Yields:
        Its bytes, in parts.
    """
    answer.seek(at)
    while length > 0 and (chunk := answer.read(min(_CHUNK, length))):
        length -= len(chunk)
        yield chunk


def read_file(path: str, most: int) -> tuple[Kind, bytes]:
    """Read a small file.

    Args:
        path: Its path, with no link in any part.
        most: The most bytes that it may have.

    Returns:
        What is there, and the bytes of a file.

    Raises:
        OSError: See :func:`read`.
    """
    for found in read([path], most):
        return found.kind, b"".join(found.content)
    return "refused", b""
