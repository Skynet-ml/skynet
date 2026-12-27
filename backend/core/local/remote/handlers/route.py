"""The addresses of the direct connection (SKY-1706). A later issue fills this file. Until then, each command gets ``not_supported``."""

from __future__ import annotations

from .base import GroupHandler


class Handler(GroupHandler):
    """The handler of the group ``route``."""

    group = "route"
