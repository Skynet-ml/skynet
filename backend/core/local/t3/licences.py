"""Read the licence texts that the engine bundle ships with its third-party code."""

from __future__ import annotations

import re
from pathlib import Path

# Written by ``writeLicences`` in ``desktop/scripts/engine-bundle.mjs``.
_RULER = f"\n\n{'-' * 72}\n\n"
_NOTICE = re.compile(r"(?P<name>\S+)@(?P<version>\S+)\nLicence: (?P<licence>[^\n]*)\n\n(?P<text>.*)", re.DOTALL)
_WHOLE_FILES = (("T3 Code", "T3-LICENSE.txt"), ("Node.js", "node-LICENSE.txt"))


def read_licences(entry: str) -> list[dict[str, str]] | None:
    """Read the third-party notices of the bundle.

    Args:
        entry: The entry file of the engine.

    Returns:
        One notice for each package, or ``None`` for a development folder, which has no licence files.
    """
    folder = Path(entry).with_name("licenses")
    try:
        parts = (folder / "packages.txt").read_text(encoding="utf-8").strip().split(_RULER)
        notices = [
            {"name": name, "version": "", "licence": "MIT", "text": (folder / file).read_text(encoding="utf-8").strip()}
            for name, file in _WHOLE_FILES
        ]
    except FileNotFoundError:
        return None
    for part in parts:
        if found := _NOTICE.fullmatch(part):
            notices.append(found.groupdict())
        else:
            # A licence text can hold the same ruler.
            notices[-1]["text"] += _RULER + part
    return notices
