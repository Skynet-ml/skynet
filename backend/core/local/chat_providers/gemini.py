"""Run a Mac app chat on the Gemini CLI (``gemini --experimental-acp``), as T3 Code does.

Ported from T3 Code ``packages/provider-acp-registry`` (the Gemini registry
flavor): the launch command, the ``plan`` client capability and the generic
ACP permission policy. Gemini sets no session mode; the client policy answers
its approvals from the chat mode. Skynet's MCP server joins through the stdio
bridge, as T3's does.
"""

from __future__ import annotations

from typing import Any

from core.local.chat_providers.acp import AcpChatProvider, AcpProviderFactory


class GeminiChatProvider(AcpChatProvider):
    """One chat session on ``gemini --experimental-acp``."""

    provider_id = "gemini-cli"
    binary = "gemini"

    def launch_args(self) -> list[str]:
        """Return the Gemini ACP argument.

        Returns:
            The arguments.
        """
        return ["--experimental-acp"]

    def client_capabilities(self) -> dict[str, Any]:
        """Add the ``plan`` capability that T3's registry flavors send.

        Returns:
            The capabilities.
        """
        return {**super().client_capabilities(), "plan": {}}


PROVIDER = AcpProviderFactory(GeminiChatProvider, "Gemini CLI")
