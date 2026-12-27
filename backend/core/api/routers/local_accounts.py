"""Serve the accounts of Claude Code and Codex on this Mac. [INTERNAL]

The ``/local/host-cli/accounts`` routes list, add, change, check, sign out and remove the
accounts that :mod:`core.local.cli_accounts` keeps. They exist only in local mode and stay out
of the OpenAPI schema. An answer holds account emails and states only: no path and no login.
An account signs in on the Mac through the host sign-in routes of ``local_runtime``,
with ``<provider id>@<account id>`` as the provider.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ...local import cli_accounts, cli_quota, host_login
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...storage.artifacts import owns_chat
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import require_local_mode

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_LOCAL_ONLY = [Depends(require_local_mode)]
_NOT_FOUND = {"removed", "unknown_provider"}


# A new account's CLI.
class AccountInput(BaseModel):
    provider: str


# A change to one account; an absent field stays as it is.
class AccountChange(BaseModel):
    default: bool = False
    paused: bool | None = None


# Every account of a CLI, the most important one first.
class AccountOrder(BaseModel):
    accounts: list[str]


def _rows(accounts: list[cli_accounts.CliAccount]) -> list[dict[str, Any]]:
    """Shape accounts for the app.

    Args:
        accounts: The accounts.

    Returns:
        ``{id, name, default, paused, limited}`` rows in the user's order; the CLI's own account has
        the id ``first``, and ``name`` is the account's email.
    """
    return [
        {
            "id": row.id,
            "name": cli_quota.account_name(row),
            "default": row.default,
            "paused": row.paused,
            "limited": row.limited,
        }
        for row in accounts
    ]


def _refused(error: cli_accounts.AccountError) -> HTTPException:
    """Map a refused change to its HTTP answer.

    Args:
        error: The account error.

    Returns:
        404 for an account or a CLI that is not there, else 409; ``detail`` is the reason code.
    """
    return HTTPException(status_code=404 if error.reason in _NOT_FOUND else 409, detail=error.reason)


def _known(provider_id: str) -> None:
    """Refuse a CLI that has one account only.

    Args:
        provider_id: The provider.

    Raises:
        HTTPException: 404 ``unknown_provider``.
    """
    if provider_id not in cli_accounts.VENDORS:
        raise HTTPException(status_code=404, detail="unknown_provider")


def create_local_accounts_router(*, job_store: Any) -> APIRouter:
    """Build the account routes of the Mac app.

    Args:
        job_store: Storage backend whose ``engine`` holds the chats.

    Returns:
        A router for ``/local/host-cli/accounts``.
    """
    router = APIRouter()

    @router.get("/local/host-cli/accounts", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def list_accounts(user: AuthenticatedUserDep, chat: Annotated[str | None, Query()] = None) -> dict[str, Any]:
        """List the accounts of each CLI, and the ones that a chat uses.

        Args:
            user: The signed-in local user.
            chat: A chat of the user, or ``None``.

        Returns:
            ``{accounts: {provider: [{id, name, default, paused}]}, chat: {provider: account id},
            chat_unreadable: [provider]}``. A chat's id that is not in the list is an account that the user
            removed. The chat waits for a pick on each CLI in ``chat_unreadable``: its file is damaged.

        Raises:
            HTTPException: 404 for a chat that is not the caller's, 409 ``unreadable`` for a damaged list.
        """
        if chat is not None and not owns_chat(job_store.engine, user.username, chat):
            raise HTTPException(status_code=404, detail="No chat.")
        folder = local_workspace(chat) if chat is not None else None
        try:
            rows = {provider: _rows(cli_accounts.accounts(provider)) for provider in cli_accounts.VENDORS}
        except cli_accounts.AccountError as error:
            raise _refused(error) from error
        used: dict[str, str] = {}
        unreadable: list[str] = []
        for provider in cli_accounts.VENDORS:
            try:
                account = cli_accounts.recorded(provider, folder)
            except cli_accounts.AccountError:
                unreadable.append(provider)
            else:
                if account is not None:
                    used[provider] = account
        return {"accounts": rows, "chat": used, "chat_unreadable": unreadable}

    @router.post("/local/host-cli/accounts", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def add_account(body: AccountInput, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Add an account that is not signed in yet.

        Args:
            body: The CLI.
            user: The signed-in local user.

        Returns:
            ``{account: {id, name, default, paused}}``.

        Raises:
            HTTPException: 404 for a CLI with one account only, 409 for a full list.
        """
        try:
            return {"account": _rows([cli_accounts.add(body.provider)])[0]}
        except cli_accounts.AccountError as error:
            raise _refused(error) from error

    @router.patch(
        "/local/host-cli/accounts/{provider_id}/{account_id}", include_in_schema=False, dependencies=_LOCAL_ONLY
    )
    def change_account(
        provider_id: str, account_id: str, body: AccountChange, user: AuthenticatedUserDep
    ) -> dict[str, Any]:
        """Put an account on top of the order, or pause or resume it.

        Args:
            provider_id: The CLI's provider.
            account_id: The account.
            body: The change.
            user: The signed-in local user.

        Returns:
            ``{accounts: [...]}`` of that CLI.

        Raises:
            HTTPException: 404 for an unknown account, 409 for a change that is not possible.
        """
        try:
            changed = cli_accounts.update(provider_id, account_id, default=body.default, paused=body.paused)
        except cli_accounts.AccountError as error:
            raise _refused(error) from error
        return {"accounts": _rows(changed)}

    @router.put("/local/host-cli/accounts/{provider_id}/order", include_in_schema=False, dependencies=_LOCAL_ONLY)
    def order_accounts(provider_id: str, body: AccountOrder, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Save the user's order of the accounts of a CLI.

        Args:
            provider_id: The CLI's provider.
            body: Every account id, the most important one first.
            user: The signed-in local user.

        Returns:
            ``{accounts: [...]}`` of that CLI.

        Raises:
            HTTPException: 404 when the ids are not the present accounts, 409 for a list that cannot be read.
        """
        try:
            changed = cli_accounts.reorder(provider_id, body.accounts)
        except cli_accounts.AccountError as error:
            raise _refused(error) from error
        return {"accounts": _rows(changed)}

    @router.get(
        "/local/host-cli/accounts/{provider_id}/{account_id}/status", include_in_schema=False, dependencies=_LOCAL_ONLY
    )
    def account_status(provider_id: str, account_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Ask the vendor's CLI whether an account is signed in, and with which email.

        Args:
            provider_id: The CLI's provider.
            account_id: The account.
            user: The signed-in local user.

        Returns:
            ``{signed_in, name}``: ``signed_in`` is ``null`` when the CLI gave no answer, and ``name`` is
            the account's email.

        Raises:
            HTTPException: 404 for an unknown account, 409 ``not_installed``.
        """
        _known(provider_id)
        try:
            signed_in = cli_accounts.signed_in(provider_id, account_id)
            if signed_in and provider_id == "codex-cli":
                cli_quota.keep_codex_email(cli_accounts.find(provider_id, account_id))
            return {"signed_in": signed_in, "name": cli_quota.account_name(cli_accounts.find(provider_id, account_id))}
        except cli_accounts.AccountError as error:
            raise _refused(error) from error

    @router.post(
        "/local/host-cli/accounts/{provider_id}/{account_id}/logout",
        include_in_schema=False,
        dependencies=_LOCAL_ONLY,
    )
    async def sign_out_account(provider_id: str, account_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Sign an added account out; its folder and its history stay.

        Args:
            provider_id: The CLI's provider.
            account_id: The added account.
            user: The signed-in local user.

        Returns:
            ``{signed_in: false}``.

        Raises:
            HTTPException: 404 for an unknown account, 409 when the sign-out did not work.
        """
        _known(provider_id)
        await asyncio.to_thread(host_login.cancel, f"{provider_id}@{account_id}")
        try:
            await cli_accounts.sign_out(provider_id, account_id)
        except cli_accounts.AccountError as error:
            raise _refused(error) from error
        return {"signed_in": False}

    @router.delete(
        "/local/host-cli/accounts/{provider_id}/{account_id}", include_in_schema=False, dependencies=_LOCAL_ONLY
    )
    async def remove_account(provider_id: str, account_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Sign an added account out, move its folder to the Trash and take it off the list.

        Args:
            provider_id: The CLI's provider.
            account_id: The added account.
            user: The signed-in local user.

        Returns:
            ``{accounts: [...]}`` of that CLI.

        Raises:
            HTTPException: 404 for an unknown account, 409 when it is the first or the default account, a turn
                uses it, or the sign-out or the move did not work. The account then stays.
        """
        _known(provider_id)
        await asyncio.to_thread(host_login.cancel, f"{provider_id}@{account_id}")
        try:
            return {"accounts": _rows(await cli_accounts.remove(provider_id, account_id))}
        except cli_accounts.AccountError as error:
            raise _refused(error) from error

    return router
