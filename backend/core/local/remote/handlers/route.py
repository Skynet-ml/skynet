"""Tell a paired phone where it can connect straight to this computer (SKY-1742)."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from ....remote_control.pairing import to_base64
from ....remote_control.protocol import Code, Result
from ..local_listener import DirectRoute
from .base import CommandContext, GroupHandler, Run, Services, failed

# The contract allows this many.
_MAX_ADDRESSES = 32


class Handler(GroupHandler):
    """The handler of the group ``route``."""

    group = "route"

    def __init__(self, services: Services) -> None:
        """Start as a group that is not built.

        Args:
            services: The shared services.
        """
        super().__init__(services)
        # The bridge sets it when this app can open a port. It returns ``None`` while no port is open.
        self.route: Callable[[], DirectRoute | None] | None = None

    def commands(self) -> Mapping[str, Run]:
        """Return the command, but only in an app that can open a port."""
        return {} if self.route is None else {"route.addresses": self.addresses}

    def addresses(self, _context: CommandContext) -> Result:
        """Return the open addresses and the hash of the TLS key.

        Returns:
            A failure while no port is open, for example with no private network.
        """
        route = self.route() if self.route is not None else None
        if route is None:
            return failed("no_address", "The computer has no address for a local connection now.")
        return Result(
            Code.OK,
            {
                "addresses": [{"host": host, "port": route.port} for host in route.addresses[:_MAX_ADDRESSES]],
                "certificate_pin": to_base64(route.tls_key_hash),
            },
        )
