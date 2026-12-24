"""What this app run knows of the Antigravity sign-in, from the answers of ``agy`` itself.

A signed-out ``agy acp`` opens a browser sign-in when it starts, so nothing starts it to read the
state. Only an opened session shows that somebody is signed in, and a subagent needs that proof.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from typing import Any

from core.local.chat_providers.base import ProviderModel, SignedOutModels

logger = logging.getLogger(__name__)


class SignIn:
    """The sign-in state, and the listing that a pick of Antigravity started."""

    def __init__(self) -> None:
        """Begin with nothing known."""
        # Whether the last session that opened, or failed to, showed a sign-in.
        self.proven = False
        # The models of the last listing that answered; ``SignedOutModels`` when agy said so.
        self.models: list[ProviderModel] = []
        # Whether the last listing that ended gave no answer; not when the user stopped it.
        self.failed = False
        # Subagents start one at a time, so a sign-out that Skynet did not see costs one start, not one each.
        self.subagent_start = asyncio.Lock()
        self._listing: asyncio.Task[list[ProviderModel]] | None = None

    def opened(self) -> None:
        """Note that a session opened, so somebody is signed in."""
        self.proven = True
        if isinstance(self.models, SignedOutModels):
            self.models = []

    def lost(self, signed_out: bool) -> None:
        """Drop the proof.

        Args:
            signed_out: Whether agy said that a sign-in is needed; else its start only failed.
        """
        self.proven = False
        if signed_out:
            self.models = SignedOutModels()

    async def list_models(self, start: Callable[[], Coroutine[Any, Any, list[ProviderModel]]]) -> None:
        """List the models for a user action, or join the listing that runs, so two picks open one sign-in.

        Args:
            start: Starts agy and returns its models.
        """
        if self._listing is None or self._listing.done():
            self._listing = asyncio.create_task(start())
        listing = self._listing
        # ``wait`` leaves the listing running when the request that asked for it ends.
        await asyncio.wait({listing})
        self.failed = False
        if listing.cancelled():
            return
        if (error := listing.exception()) is not None:
            logger.warning("The Antigravity model list failed", exc_info=error)
            self.failed = True
            return
        models = listing.result()
        # A plain empty answer is a failure, which must not lose the models.
        if models or isinstance(models, SignedOutModels):
            self.models = models
        else:
            self.failed = True

    async def joined(self) -> bool:
        """Wait for a listing that runs, so a message sent during the sign-in does not open a second one.

        Returns:
            Whether the message may start agy: not after a listing that ended with no sign-in.
        """
        listing = self._listing
        if listing is None or listing.done():
            return True
        await asyncio.wait({listing})
        return self.proven

    async def cancel(self) -> None:
        """Stop the listing that runs, with its agy and its sign-in."""
        listing = self._listing
        if listing is not None and not listing.done():
            listing.cancel()
            await asyncio.wait({listing})


SIGN_IN = SignIn()
