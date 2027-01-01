"""Which versions of each host CLI are known to work with Skynet.

The version ranges come from the model manifest of T3 Code (MIT License, Copyright (c) 2026 T3 Tools Inc.).
A version that no range covers is unknown and gets no warning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

BROKEN = "broken"
UNSUPPORTED = "unsupported"
LIMITED = "limited"

_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(.*)")
_Release = tuple[int, int, int]


@dataclass(frozen=True)
class _Known:
    """The ranges of one CLI.

    ``ranges`` holds the first release of each range and its status, newest first. A range ends where the one
    before it starts, and the newest one ends before ``ceiling``.
    """

    ranges: tuple[tuple[_Release, str | None], ...]
    recommended: str
    ceiling: _Release | None = None
    # A version such as ``1.2.3-beta`` is unknown for the other CLIs.
    suffix: bool = False


_KNOWN: dict[str, _Known] = {
    "codex-cli": _Known((((0, 156, 0), None), ((0, 149, 0), UNSUPPORTED), ((0, 0, 0), BROKEN)), "0.159.0"),
    "claude-code": _Known((((2, 1, 280), None), ((2, 1, 111), LIMITED), ((0, 0, 0), UNSUPPORTED)), "2.1.301"),
    "opencode": _Known(
        (((2, 0, 18), None), ((2, 0, 0), UNSUPPORTED), ((1, 14, 19), LIMITED), ((0, 0, 0), BROKEN)),
        "2.0.18",
        suffix=True,
    ),
    "antigravity": _Known((((1, 5, 1), None), ((0, 0, 0), BROKEN)), "1.5.22", ceiling=(2, 0, 0), suffix=True),
    "pi": _Known((((0, 84, 3), None), ((0, 0, 0), BROKEN)), "1.0.0"),
    "fx": _Known((((0, 0, 13), None), ((0, 0, 0), UNSUPPORTED)), "0.0.13"),
}


def problem(provider_id: str, version: str | None) -> dict[str, str] | None:
    """Tell what is known to be wrong with a version of a CLI.

    Args:
        provider_id: The built-in provider.
        version: The version, or ``None`` when it could not be read.

    Returns:
        ``{status, recommended}``, or ``None`` for a good or an unknown version. ``status`` is :data:`BROKEN`,
        :data:`UNSUPPORTED` or :data:`LIMITED`, and ``recommended`` is the oldest version to use instead.
    """
    known = _KNOWN.get(provider_id)
    match = _VERSION.fullmatch(version or "")
    if known is None or match is None or (match[4] and not known.suffix):
        return None
    release = (int(match[1]), int(match[2]), int(match[3]))
    if known.ceiling is not None and release >= known.ceiling:
        return None
    status = next(status for floor, status in known.ranges if release >= floor)
    return {"status": status, "recommended": known.recommended} if status else None


def blocks_update(provider_id: str, version: str | None) -> bool:
    """Tell whether an update to a version must not be offered.

    Args:
        provider_id: The built-in provider.
        version: The newest version.

    Returns:
        Whether the version is known to be broken or unsupported.
    """
    found = problem(provider_id, version)
    return found is not None and found["status"] in (BROKEN, UNSUPPORTED)
