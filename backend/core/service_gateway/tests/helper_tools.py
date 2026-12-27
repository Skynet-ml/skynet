"""The ``subagent`` tool for tests that read the report from the call."""

from __future__ import annotations

from functools import partial
from typing import Any

import dspy

from ..agents.subagents import subagent_tool


def waiting_subagent_tool(**kwargs: Any) -> dspy.Tool:
    """Build the ``subagent`` tool with ``wait`` on, so a call returns the report.

    Args:
        **kwargs: The arguments of :func:`subagent_tool`.

    Returns:
        The tool. A call can still pass ``wait`` itself.
    """
    tool = subagent_tool(**kwargs)
    tool.func = partial(tool.func, wait=True)
    return tool
