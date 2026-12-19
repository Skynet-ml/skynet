"""Run a Mac app chat on the Kiro CLI (``kiro-cli acp``), as T3 Code does.

Ported from T3 Code ``packages/provider-kiro/src/server/``: ``acpSupport.ts``
(``KIRO_ACP_ARGS``, ``kiroAutopilotValue``, ``kiroPermissionDisposition``),
``constants.ts`` (``KIRO_SUPPORTED_RUNTIME_MODES``) and ``adapter.ts`` (the
hooks client capability, the late model option), and ``kiroApprovalOptions``
(Always allow only without a one-time choice).

Kiro supports Supervised and Full access only; any other chat mode runs
Supervised, as in T3. Skynet's MCP server joins through the stdio bridge, as
T3's does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.local.chat_providers.acp import (
    AcpChatProvider,
    AcpProviderFactory,
    Disposition,
    acp_disposition,
    select_option,
)
from core.local.chat_providers.base import ApprovalDecision, ChatMode


def kiro_mode(mode: ChatMode) -> ChatMode:
    """Return the mode Kiro runs for a chat mode.

    Args:
        mode: The chat mode.

    Returns:
        ``FULL_ACCESS`` for Full access, else ``SUPERVISED``.
    """
    return ChatMode.FULL_ACCESS if mode is ChatMode.FULL_ACCESS else ChatMode.SUPERVISED


class KiroChatProvider(AcpChatProvider):
    """One chat session on ``kiro-cli acp``."""

    provider_id = "kiro"
    binary = "kiro-cli"
    model_option_arrives_late = True

    def launch_args(self) -> list[str]:
        """Return the ``kiro-cli acp`` arguments.

        Returns:
            The arguments.
        """
        # T3 KIRO_ACP_ARGS: V3 is the engine T3 speaks; ``--auth-method=cli`` keeps tokens inside Kiro.
        return ["acp", "--agent-engine=v3", "--auth-method=cli"]

    def client_capabilities(self) -> dict[str, Any]:
        """Ask Kiro for its hook events, as T3 does.

        Returns:
            The capabilities.
        """
        return {**super().client_capabilities(), "_meta": {"kiro": {"hooks": {"enabled": True, "v2": True}}}}

    async def apply_mode(self, mode: ChatMode) -> None:
        """Set Kiro's ``autopilot`` option (T3 ``kiroAutopilotValue``); sessions start with it on.

        Args:
            mode: The chat mode.
        """
        await self._set_option_value("autopilot", "on" if kiro_mode(mode) is ChatMode.FULL_ACCESS else "off")

    def disposition(self, mode: ChatMode, cwd: Path, params: dict[str, Any]) -> Disposition:
        """Decide a permission request (T3 ``kiroPermissionDisposition``).

        Kiro's ``allow_always`` saves a consent rule for the whole workspace,
        so a policy approval without ``allow_once`` goes to the user.

        Args:
            mode: The chat mode.
            cwd: The chat folder.
            params: The request params.

        Returns:
            ``allow``, ``ask`` or ``deny``.
        """
        disposition = acp_disposition(kiro_mode(mode), cwd, params)
        options = params["options"] if isinstance(params.get("options"), list) else []
        offers_once = select_option(options, ApprovalDecision.ACCEPT) is not None
        return "ask" if disposition == "allow" and not offers_once else disposition

    def select_option(self, options: list[Any], decision: ApprovalDecision) -> str | None:
        """Prefer ``allow_once`` for Accept for session, since Kiro's ``allow_always`` outlives the chat.

        Args:
            options: The request's options.
            decision: The answer, not ``CANCEL``.

        Returns:
            The option id, or ``None``.
        """
        if decision is ApprovalDecision.ACCEPT_FOR_SESSION:
            return select_option(options, ApprovalDecision.ACCEPT) or select_option(options, decision)
        return select_option(options, decision)

    def session_scope(self, options: list[Any]) -> bool:
        """Offer Always allow only when Kiro has no one-time choice (T3 ``kiroApprovalOptions``).

        Args:
            options: The answerable options.

        Returns:
            Whether approving for the session is a real choice.
        """
        offers_once = select_option(options, ApprovalDecision.ACCEPT) is not None
        return not offers_once and select_option(options, ApprovalDecision.ACCEPT_FOR_SESSION) is not None


PROVIDER = AcpProviderFactory(KiroChatProvider, "Kiro")
