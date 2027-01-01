"""The values of the CLI variables that are in the user's password manager, for a CLI that Skynet starts itself.

The chat engine reads them, as T3 Code does. Here they stay only in memory, and only the environment of the CLI that
they are for gets them. They never go into a log or an error.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable, Mapping, Sequence

Reference = Mapping[str, str]
# The engine sets this when it starts: the references and whether to ask the password manager again, then the values.
# It blocks, so only a worker thread may call it. ``None`` for a value that cannot be read, ``OSError`` for no answer.
Reader = Callable[[Sequence[Reference], bool], list[str | None]]

_reader: Reader | None = None
_lock = threading.Lock()
# The last values, for a caller on an event loop, which cannot wait for the engine.
_values: dict[tuple[str, str], str] = {}
# The references that had no value at the last read.
_failed: set[tuple[str, str]] = set()


class UnreadableSecretError(OSError):
    """A CLI that must not start: without the variable, it could use another sign-in."""

    def __init__(self, name: str) -> None:
        """Keep the variable.

        Args:
            name: The variable's name, never its value or its place.
        """
        super().__init__(f"The value of {name} cannot be read from the password manager.")
        self.name = name


def connect(reader: Reader | None) -> None:
    """Set how the values are read, and forget the values of an earlier engine.

    Args:
        reader: The read of the engine, or ``None`` without an engine.
    """
    global _reader
    with _lock:
        _reader = reader
        _values.clear()
        _failed.clear()


def _on_loop() -> bool:
    """Tell whether this thread runs an event loop, which a read would stop.

    Returns:
        Whether it does.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _key(reference: Reference) -> tuple[str, str]:
    """Return the key of a reference.

    Args:
        reference: The source and the address.

    Returns:
        Both, as a tuple.
    """
    return reference["provider"], reference["reference"]


def _read(reader: Reader, references: Sequence[Reference], fresh: bool) -> None:
    """Read some values and keep them.

    Args:
        reader: The read of the engine.
        references: The references.
        fresh: Whether the password manager must answer again.
    """
    values: list[str | None] = [None] * len(references)
    answered = False
    with contextlib.suppress(OSError):
        values = reader(references, fresh)
        answered = True
    with _lock:
        if reader is not _reader:
            return
        for reference, value in zip(references, values, strict=True):
            key = _key(reference)
            if value:
                _values[key] = value
                _failed.discard(key)
            else:
                # Also without an answer of the engine: an old value does not count then.
                _values.pop(key, None)
                if answered:
                    _failed.add(key)


def known(references: Mapping[str, Reference]) -> dict[str, str]:
    """Return the values from the last read, and ask nobody.

    Args:
        references: The reference of each variable.

    Returns:
        The value of each variable that has one.
    """
    with _lock:
        return {name: _values[_key(one)] for name, one in references.items() if _key(one) in _values}


def read(references: Mapping[str, Reference], retry: bool = False) -> dict[str, str]:
    """Return the values for the start of a CLI.

    In a worker thread, this asks the engine, which answers from its memory after the first read. On an event loop,
    the values are those of the last read, so an async caller first reads them in a thread.

    Args:
        references: The reference of each variable.
        retry: Whether a value that failed before is read again. This can show the password manager's own prompt.

    Returns:
        The value of each variable.

    Raises:
        UnreadableSecretError: A value cannot be read.
    """
    with _lock:
        reader = _reader
        failed = [one for one in references.values() if _key(one) in _failed]
    if reader is not None and references and not _on_loop():
        if retry and failed:
            _read(reader, failed, True)
        _read(reader, list(references.values()), False)
    values = known(references)
    for name in references:
        if name not in values:
            raise UnreadableSecretError(name)
    return values
