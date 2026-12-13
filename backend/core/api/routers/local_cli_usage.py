"""Show the Mac app how much of the local CLI subscriptions Skynet used. [INTERNAL]

``GET /local/cli-usage`` exists only in local mode. Hosted deployments answer
404 and leave it out of the OpenAPI schema. The read never changes credits,
balances or wallet numbers. Each CLI entry also carries the subscription's
used percent from :func:`read_cli_quotas`.

``POST /local/cli-usage/{cli}/reset`` uses one of the user's own free limit
resets of that CLI when the user asks for it. It changes nothing in Skynet
except the CLI's saved cap, which a used reset ends.

Each CLI entry also carries ``update``: ``{current, latest}`` when a newer
version of that CLI exists, else ``None``. ``POST /local/cli-usage/{cli}/update``
starts the CLI's own updater in the background, and
``GET /local/cli-usage/{cli}/update`` reports how much of its download arrived.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from ...config import settings
from ...local.cli_catalog import CliProvider
from ...local.cli_login import sign_out_cli, start_cli_login
from ...local.cli_quota import read_cli_quotas, use_cli_reset
from ...local.cli_update import read_cli_updates, read_update, start_update
from ...local.cli_usage import local_cli_usage
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


def create_local_cli_usage_router(*, job_store: Any) -> APIRouter:
    """Build the local CLI usage router.

    Args:
        job_store: Job store whose ORM engine holds the usage evidence.

    Returns:
        A FastAPI ``APIRouter`` exposing ``GET /local/cli-usage``,
        ``POST /local/cli-usage/{cli}/reset``,
        ``POST /local/cli-usage/{cli}/login``,
        ``POST /local/cli-usage/{cli}/logout``
        and ``POST`` and ``GET /local/cli-usage/{cli}/update``.
    """
    router = APIRouter()

    @router.get("/local/cli-usage", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_usage(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report each CLI's subscription percent, and its calls and tokens from Skynet runs.

        Args:
            user: The signed-in local user.

        Returns:
            The document from :func:`local_cli_usage`, with a ``quota`` and
            an ``update`` on each CLI.
        """
        report = local_cli_usage(job_store.engine, settings, user.username)
        quotas = read_cli_quotas(settings)
        updates = read_cli_updates(settings)
        for entry in report["clis"]:
            entry["quota"] = quotas[entry["cli"]]
            entry["update"] = updates.get(entry["cli"])
        return report

    @router.post("/local/cli-usage/{cli}/reset", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_reset(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, str]:
        """Use one free limit reset of the named CLI.

        Args:
            cli: The CLI whose reset to use.
            user: The signed-in local user.

        Returns:
            ``{outcome}`` from :func:`use_cli_reset`.
        """
        del user
        return {"outcome": use_cli_reset(cli, settings)}

    @router.post("/local/cli-usage/{cli}/login", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_login(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Start the CLI's own sign-in, which opens the browser.

        Args:
            cli: The CLI to sign in.
            user: The signed-in local user.

        Returns:
            ``{status, url, seconds_left}`` from :func:`start_cli_login`.
        """
        del user
        return start_cli_login(cli, settings)

    @router.post("/local/cli-usage/{cli}/logout", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_logout(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, str]:
        """Sign the CLI out with its own sign-out command.

        Args:
            cli: The CLI to sign out.
            user: The signed-in local user.

        Returns:
            ``{status}`` from :func:`sign_out_cli`.
        """
        del user
        return sign_out_cli(cli, settings)

    @router.post("/local/cli-usage/{cli}/update", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_update(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Start the CLI's own updater in the background.

        Args:
            cli: The CLI to update.
            user: The signed-in local user.

        Returns:
            ``{status, bytes, total}`` from :func:`start_update`.
        """
        del user
        return start_update(cli, settings)

    @router.get("/local/cli-usage/{cli}/update", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_update_progress(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report the progress of the CLI's last update.

        Args:
            cli: The CLI.
            user: The signed-in local user.

        Returns:
            ``{status, bytes, total}`` from :func:`read_update`.
        """
        del user
        return read_update(cli)

    return router
