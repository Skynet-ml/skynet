"""What this app run knows of the Antigravity sign-in, from the answers of ``agy`` itself.

A signed-out ``agy acp`` opens a browser sign-in when it starts, so nothing starts it to read the
state. Only an opened session shows that somebody is signed in, and a subagent needs that proof.
A saved key needs no browser, so it counts as signed in.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from core.local import cli_settings
from core.local.chat_providers.base import ProviderModel, SignedOutModels

logger = logging.getLogger(__name__)

_PROVIDER_ID = "antigravity"


@dataclass(frozen=True)
class Method:
    """How the user signs in to Antigravity, from the CLI's settings."""

    kind: str
    project: str
    location: str
    has_key: bool

    @property
    def ready(self) -> bool:
        """Whether saved values alone sign in, with no browser."""
        if self.kind == "gemini-api-key":
            return self.has_key
        return self.kind == "agent-platform" and (self.has_key or bool(self.project and self.location))

    def missing(self) -> str | None:
        """Return what the user must still add before agy can sign in.

        Returns:
            The reason, or ``None``.
        """
        if self.kind == "gemini-api-key" and not self.ready:
            return "Add the Gemini API key in the Antigravity settings"
        if self.kind == "agent-platform" and not self.ready:
            return "Add the API key, or the Google Cloud project and location, in the Antigravity settings"
        if self.kind == "oauth-business" and not (self.project and self.location):
            return "Add the Google Cloud project and location in the Antigravity settings"
        return None


def sign_in_method() -> Method:
    """Read the sign-in type that the user picked; a Google account is the default.

    Returns:
        The method, without the key itself.
    """
    kind = cli_settings.value_for(_PROVIDER_ID, "signInType")
    return Method(
        kind if kind in cli_settings.ANTIGRAVITY_SIGN_INS else "oauth-personal",
        str(cli_settings.value_for(_PROVIDER_ID, "gcpProject") or "").strip(),
        str(cli_settings.value_for(_PROVIDER_ID, "gcpLocation") or "").strip(),
        cli_settings.has_secret(_PROVIDER_ID, "apiKey"),
    )


class SignIn:
    """The sign-in state, and the listing that a pick of Antigravity started."""

    def __init__(self) -> None:
        """Begin with nothing known."""
        self._proven = False
        self._models: list[ProviderModel] = []
        # The method that the state is about; another one starts with nothing known.
        self._method: Method | None = None
        # Whether the last listing that ended gave no answer; not when the user stopped it.
        self.failed = False
        # Subagents start one at a time, so a sign-out that Skynet did not see costs one start, not one each.
        self.subagent_start = asyncio.Lock()
        self._listing: asyncio.Task[list[ProviderModel]] | None = None
        self._listing_method: Method | None = None

    def _sync(self) -> Method:
        """Forget the state of an earlier sign-in method.

        Returns:
            The method now.
        """
        method = sign_in_method()
        if method != self._method:
            if self._method is not None:
                self._proven, self._models, self.failed = False, [], False
            self._method = method
        return method

    @property
    def proven(self) -> bool:
        """Whether a saved key signs in, or the last session that opened, or failed to, showed a sign-in."""
        return self._sync().ready or self._proven

    @proven.setter
    def proven(self, value: bool) -> None:
        """Set the proof of the method now.

        Args:
            value: Whether somebody is signed in.
        """
        self._sync()
        self._proven = value

    @property
    def models(self) -> list[ProviderModel]:
        """The models of the last listing that answered; ``SignedOutModels`` when agy said so."""
        self._sync()
        return self._models

    @models.setter
    def models(self, value: list[ProviderModel]) -> None:
        """Set the models of the method now.

        Args:
            value: The models.
        """
        self._sync()
        self._models = value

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
        method = sign_in_method()
        if method != self._listing_method:
            # A listing that waits in the browser for the earlier method must not answer for this one.
            await self.cancel()
        if self._listing is None or self._listing.done():
            self._listing, self._listing_method = asyncio.create_task(start()), method
        listing = self._listing
        # ``wait`` leaves the listing running when the request that asked for it ends.
        await asyncio.wait({listing})
        self.failed = False
        if listing.cancelled() or method != sign_in_method():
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
