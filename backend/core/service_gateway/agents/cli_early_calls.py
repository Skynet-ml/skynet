"""Start Skynet's own safe reads while a host CLI still writes the call.

The CLI keeps its own loop, tools and prompts: this only reads the events that
its provider already reports. A CLI that reports no partial arguments never
sends a :class:`~...local.chat_providers.base.ToolInputDelta` for a Skynet
tool, so nothing starts early for it.
"""

from __future__ import annotations

from ...local.chat_providers.base import ProviderEvent, ToolFinished, ToolInputDelta, ToolKind, ToolStarted
from .deferred_tools import CALL_TOOL, SEARCH_TOOL, proxied_call
from .read_only_tools import READ_ONLY_TOOLS
from .speculative_calls import EarlyCalls, complete_arguments

CLI_SCOPE = "cli"
_READ_KINDS: frozenset[ToolKind] = frozenset({"file_read", "web_search"})


class HostCallWatcher:
    """Reads the events of one CLI session and starts the safe calls early."""

    def __init__(self, calls: EarlyCalls, server: str, tools: set[str]) -> None:
        """Bind the watcher to the turn's early calls.

        Args:
            calls: The turn's early calls.
            server: The name of Skynet's MCP server.
            tools: The names that this server serves.
        """
        self._calls = calls
        self._server = server
        self._tools = tools
        self._texts: dict[str, str] = {}
        self._seen: set[str] = set()
        # Calls that can change something, from their first sign to their end.
        self._changing: set[str] = set()
        self._writing: set[str] = set()

    def see(self, event: ProviderEvent) -> None:
        """Take one event of the CLI.

        Args:
            event: The event.
        """
        if isinstance(event, ToolInputDelta):
            self._input(event)
        elif isinstance(event, ToolStarted):
            if event.call_id in self._writing or self._reads(event, event.mcp_tool, event.input):
                return
            self._changing.add(event.call_id)
            # Skynet's own server marks the writes of its tools. It cannot see the CLI's own tools.
            if not self._ours(event):
                self._writing.add(event.call_id)
                self._calls.begin_write()
        elif isinstance(event, ToolFinished) and not (event.background or event.still_runs):
            # A call with work in the background can still change something, so it stays open.
            self._changing.discard(event.call_id)
            if event.call_id in self._writing:
                self._writing.remove(event.call_id)
                self._calls.end_write()

    def close(self) -> None:
        """Forget the session: its unused early calls end, and its open calls end with it."""
        self._calls.clear(CLI_SCOPE)
        for _ in self._writing:
            self._calls.end_write()
        self._writing.clear()
        self._changing.clear()

    def _input(self, event: ToolInputDelta) -> None:
        """Take one piece of a call's arguments, and start the call when they are complete.

        Args:
            event: The piece.
        """
        if event.call_id in self._seen:
            return
        text = self._texts[event.call_id] = self._texts.get(event.call_id, "") + event.text
        args = complete_arguments(text) if text.strip() or not event.done else {}
        if args is None:
            if not self._reads(event, event.mcp_tool, None):
                self._changing.add(event.call_id)
            return
        self._seen.add(event.call_id)
        del self._texts[event.call_id]
        if not self._reads(event, event.mcp_tool, args):
            self._changing.add(event.call_id)
            return
        self._changing.discard(event.call_id)
        # A read after a call that can write must see that write.
        if self._changing or not self._ours(event):
            return
        name, args = proxied_call(args) if event.mcp_tool == CALL_TOOL else (event.mcp_tool, args)
        self._calls.guess(CLI_SCOPE, name, args)

    def _ours(self, event: ToolInputDelta | ToolStarted) -> bool:
        """Tell whether a call goes to Skynet's server.

        Args:
            event: The call's event.

        Returns:
            True for a tool that Skynet serves.
        """
        return event.mcp_server == self._server and event.mcp_tool in self._tools

    def _reads(self, event: ToolInputDelta | ToolStarted, name: str, args: dict | None) -> bool:
        """Tell whether a call only reads.

        Args:
            event: The call's event.
            name: The tool's name on its server.
            args: The arguments, or ``None`` while they are not complete.

        Returns:
            True for a plain read; an unknown call is no read.
        """
        if not self._ours(event):
            return event.kind in _READ_KINDS
        if name == CALL_TOOL and args is not None:
            name, _ = proxied_call(args)
        return name in READ_ONLY_TOOLS or name == SEARCH_TOOL


__all__ = ["CLI_SCOPE", "HostCallWatcher"]
