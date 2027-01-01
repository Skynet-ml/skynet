"""Show the Mac app how much of the local CLI subscriptions Skynet used. [INTERNAL]

``GET /local/cli-usage`` exists only in local mode. Hosted deployments answer
404 and leave it out of the OpenAPI schema. The read never changes credits,
balances or wallet numbers. Each CLI entry also carries the subscription's
used percent from :func:`read_cli_quotas`, and ``accounts``: the same for each
account that the user added to that CLI (:func:`read_account_quotas`). Factory
Droid has such an entry too when the user added it to Skynet, because it can
have several accounts; its counts of Skynet runs are always 0.

``POST /local/cli-usage/{cli}/reset`` uses one of the user's own free limit
resets of that CLI when the user asks for it. Claude and Codex have them; the
other CLIs answer ``unsupported``. It changes nothing in Skynet.

``GET /local/cli-usage/{cli}/login-folder`` reports whether the CLI is
installed in its Mac login folder and signed in there. A helper VM with no
network checks the login; for Claude, the host checks only the token file's
metadata. ``POST /local/cli-usage/{cli}/install`` installs the CLI into that
folder in a helper VM, and ``POST /local/cli-usage/{cli}/login/code`` sends
the code from the vendor's sign-in page to the helper VM of the running
sign-in (SKY-1215).

``GET /local/cli-usage/{cli}/models`` lists the models that the CLI offers,
for the proposer's model picker. The CLI lists them in a helper VM; Claude
Code has no list command, so its list is static (SKY-1190).

``GET /local/cli-usage/tokens?days=1|7|30|90&tz=<IANA zone>`` (or ``since`` and
``until`` days for a picked range) reads the token
use and cost of every local CLI. The chat engine gives them when it runs
(:func:`read_engine_usage`). Without the engine, and for one account, they come
from the CLIs' own transcripts and databases on this machine
(:func:`read_token_usage`). It reads no credentials, and it
sends nothing but a fetch of LiteLLM's public price table.

``POST /local/cli-usage/prewarm`` starts a new chat's CLI while the user
writes the first message, as Claude Desktop does for a draft. The body has
the composer's ``model``, ``trust_mode``, ``reasoning_effort``, ``fast_mode``
and ``interaction_mode``; the answer is ``{ready}``.

``GET /local/cli-usage/updates`` compares every installed host CLI with its
newest version, apart from the report so that a slow check never holds it.
``POST /local/cli-usage/providers/{provider_id}/update`` starts the update that
the user asked for, and ``GET`` on the same path reads its progress.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool

from ...async_tasks import log_failure
from ...config import settings
from ...local import cli_accounts, cli_session, cli_sign_out, cli_update, provider_usage, wsl_engine
from ...local.chat_providers import antigravity_sign_in, kept_clis
from ...local.cli_catalog import CLI_PROVIDER_IDS, CliProvider
from ...local.cli_login import sign_out_cli, start_cli_login
from ...local.cli_login_folders import install_cli, login_state, submit_login_code
from ...local.cli_models import read_cli_models
from ...local.cli_quota import read_account_quotas, read_cli_quotas, read_first_droid_quota, use_cli_reset
from ...local.cli_token_pricing import OwnPrices, own_prices, pricing_status, rate_table
from ...local.cli_token_usage import ALLOWED_DAYS, MAX_SPAN_DAYS, read_progress, read_token_usage
from ...local.cli_usage import WINDOWS, empty_window, local_cli_usage
from ...local.t3 import accounts as engine_accounts
from ...local.t3.client import T3EngineError
from ...local.t3.engine import get_engine
from ...local.t3.token_usage import read_engine_usage, to_pricing
from ...service_gateway.agents.cli_turn import CliTurnSettings, prewarm_host_cli
from ...service_gateway.agents.generalist import chat_mode_of
from ..auth import AuthenticatedUser, get_authenticated_user
from .local_runtime import require_local_mode

logger = logging.getLogger(__name__)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]
_NO_OWN_PRICES = OwnPrices()


async def _own_prices() -> OwnPrices:
    """Read the user's own model prices, which the chat engine keeps.

    Returns:
        The prices; none when the engine does not run or does not answer, so the report still comes.
    """
    engine = get_engine()
    if engine.status()["state"] != "ready":
        return _NO_OWN_PRICES
    try:
        return own_prices(await engine.client().call("usage", "prices"))
    except T3EngineError as exc:
        logger.warning("The usage report has no own prices: %s", exc)
        return _NO_OWN_PRICES


def create_local_cli_usage_router(*, job_store: Any) -> APIRouter:
    """Build the local CLI usage router.

    Args:
        job_store: Job store whose ORM engine holds the usage evidence.

    Returns:
        A FastAPI ``APIRouter`` exposing ``GET /local/cli-usage``,
        ``GET /local/cli-usage/tokens``, ``POST /local/cli-usage/prices/refresh``,
        ``POST /local/cli-usage/{cli}/reset``, ``POST /local/cli-usage/{cli}/login``,
        ``POST /local/cli-usage/{cli}/logout``, ``GET /local/cli-usage/{cli}/login-folder``,
        ``POST /local/cli-usage/{cli}/install``, ``POST /local/cli-usage/{cli}/login/code``,
        ``GET /local/cli-usage/{cli}/models``, ``POST /local/cli-usage/prewarm``,
        ``POST /local/cli-usage/providers/{provider_id}/allow``, ``GET /local/cli-usage/updates`` and
        ``POST`` and ``GET /local/cli-usage/providers/{provider_id}/update``.
    """
    router = APIRouter()

    @router.get("/local/cli-usage", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def cli_usage(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Report each CLI's subscription percent, and its calls and tokens from Skynet runs.

        Args:
            user: The signed-in local user.

        Returns:
            The document from :func:`local_cli_usage`, with a ``quota`` on each CLI, which is
            its first account, ``account_name`` of that account, ``order`` with every account id in the user's order,
            ``accounts`` with a quota for each added account. An added Droid is a CLI there, and not
            one of the ``providers``: every other added provider with its token log key and its limits.
        """
        report = await asyncio.to_thread(local_cli_usage, job_store.engine, user.username)
        quotas = await asyncio.to_thread(read_cli_quotas, settings)
        accounts = await asyncio.to_thread(read_account_quotas)
        for entry in report["clis"]:
            entry["quota"] = quotas[entry["cli"]]
            entry.update(accounts.get(entry["cli"], {"account_name": "", "order": [], "accounts": []}))
        listed = await provider_usage.providers()
        providers = [entry for entry in listed if entry["id"] != cli_accounts.DROID]
        if len(providers) != len(listed):
            report["clis"].append(
                {
                    "cli": "droid",
                    "last_used_at": None,
                    "windows": {window: empty_window() for window, _ in WINDOWS},
                    "quota": await asyncio.to_thread(read_first_droid_quota, settings),
                    **accounts["droid"],
                }
            )
        limits = await asyncio.to_thread(provider_usage.read_quotas, [entry["id"] for entry in providers])
        for entry in providers:
            entry["quota"] = limits[entry["id"]]
        report["providers"] = providers
        return report

    @router.post(
        "/local/cli-usage/providers/{provider_id}/allow",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    def allow_provider_usage(provider_id: str, user: AuthenticatedUserDep) -> dict[str, bool]:
        """Let Skynet read a provider's own stored key to show its plan limits.

        Args:
            provider_id: The provider id, such as ``opencode``.
            user: The signed-in local user.

        Returns:
            ``{"allowed": true}``.

        Raises:
            HTTPException: 404 when the provider needs no allow.
        """
        del user
        if not provider_usage.allow(provider_id):
            raise HTTPException(status_code=404, detail="this provider needs no usage access")
        return {"allowed": True}

    @router.get("/local/cli-usage/updates", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def cli_updates(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Compare every installed host CLI with its newest version.

        Args:
            user: The signed-in local user.

        Returns:
            ``{"updates": [...]}`` from :func:`cli_update.read_updates`.
        """
        del user
        return {"updates": await cli_update.read_updates()}

    @router.post(
        "/local/cli-usage/providers/{provider_id}/update",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def start_cli_update(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Update a host CLI through the owner of its install.

        Args:
            provider_id: The provider id, such as ``codex-cli``.
            user: The signed-in local user.

        Returns:
            The progress from :func:`cli_update.start_update`; ``busy`` while the CLI works in a chat.

        Raises:
            HTTPException: 404 when no host CLI has the id.
        """
        del user
        if not cli_update.supports(provider_id):
            raise HTTPException(status_code=404, detail="no CLI has this id")
        return await cli_update.start_update(provider_id)

    @router.get(
        "/local/cli-usage/providers/{provider_id}/update",
        include_in_schema=False,
        dependencies=[Depends(require_local_mode)],
    )
    async def read_cli_update(provider_id: str, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Read the progress of a host CLI's update.

        Args:
            provider_id: The provider id.
            user: The signed-in local user.

        Returns:
            The progress from :func:`cli_update.read_update`.

        Raises:
            HTTPException: 404 when no host CLI has the id.
        """
        del user
        if not cli_update.supports(provider_id):
            raise HTTPException(status_code=404, detail="no CLI has this id")
        return cli_update.read_update(provider_id)

    @router.get("/local/cli-usage/tokens", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def cli_token_usage(
        user: AuthenticatedUserDep,
        days: Annotated[int, Query()] = 7,
        tz: Annotated[str, Query(max_length=64)] = "UTC",
        since: Annotated[date | None, Query()] = None,
        until: Annotated[date | None, Query()] = None,
        cli: Annotated[Literal["claude", "codex", "pi", "opencode"] | None, Query()] = None,
        account: Annotated[str | None, Query(max_length=64)] = None,
        read: Annotated[str | None, Query(max_length=64)] = None,
    ) -> dict[str, Any]:
        """Report each local CLI's tokens and cost: from the chat engine when it runs, or from the transcripts.

        The engine tells no account apart, so the report of one account always comes from the transcripts.
        With the engine in WSL the transcripts on this computer are not those of the chats, so only the engine answers.

        Args:
            user: The signed-in local user.
            days: The period: 1 gives hourly buckets of the past 24 hours.
            tz: The viewer's IANA time zone, for day boundaries.
            since: The first day of a picked range; it needs ``until`` and overrides ``days``.
            until: The last day of a picked range.
            cli: The CLI of ``account``.
            account: Report only this account of ``cli``. Without both, the report has every CLI and account.
            read: The page's id for this read, to follow it with the progress route.

        Returns:
            The document from :func:`read_engine_usage` or :func:`read_token_usage`.

        Raises:
            HTTPException: 422 when ``days`` is not 1, 7, 30 or 90, or the range is
                half given, reversed or too long. 502 when the running engine has no answer. With the
                engine in WSL, 503 while it does not run, and 501 for one account.
        """
        del user
        only = (cli, account) if cli and account else None
        span = None
        if since is None and until is None:
            if days not in ALLOWED_DAYS:
                raise HTTPException(status_code=422, detail="days must be 1, 7, 30 or 90")
        elif since is None or until is None or not 0 <= (until - since).days < MAX_SPAN_DAYS:
            raise HTTPException(status_code=422, detail=f"since and until must span 1 to {MAX_SPAN_DAYS} days")
        else:
            span = (since, until)
        engine = get_engine()
        if only is None and engine.status()["state"] == "ready":
            try:
                return await read_engine_usage(engine.client(), days, tz, span)
            except T3EngineError as exc:
                raise HTTPException(status_code=502, detail="the chat engine could not read the token use") from exc
        if wsl_engine.is_on():
            if only is not None:
                raise HTTPException(status_code=501, detail="the chat engine does not tell the accounts apart")
            raise HTTPException(status_code=503, detail="the chat engine in WSL does not run")
        return await run_in_threadpool(
            read_token_usage,
            days,
            tz,
            state_dir=settings.local_state_dir,
            span=span,
            account=only,
            read_id=read,
            own=await _own_prices(),
        )

    @router.post("/local/cli-usage/prices/refresh", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def refresh_prices(user: AuthenticatedUserDep) -> dict[str, Any]:
        """Read the public model prices again. The request holds no user data.

        Args:
            user: The signed-in local user.

        Returns:
            The document from :func:`pricing_status`; its status is not ``fresh`` when no new prices came.

        Raises:
            HTTPException: 502 when the running chat engine, which prices the report, has no answer.
        """
        del user
        engine = get_engine()
        if engine.status()["state"] == "ready":
            try:
                return to_pricing(await engine.client().call("usage", "refreshRates"))
            except T3EngineError as exc:
                raise HTTPException(status_code=502, detail="the chat engine could not read the prices") from exc
        return pricing_status(await run_in_threadpool(rate_table, settings.local_state_dir, refresh=True))

    @router.get("/local/cli-usage/tokens/progress", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_token_usage_progress(
        user: AuthenticatedUserDep, read: Annotated[str, Query(max_length=64)]
    ) -> dict[str, int] | None:
        """Report how far a running token usage read is.

        Args:
            user: The signed-in local user.
            read: The id that the page gave the read.

        Returns:
            The document from :func:`read_progress`, or ``None`` when no such read runs.
        """
        del user
        return read_progress(read)

    @router.post("/local/cli-usage/{cli}/reset", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_reset(
        cli: CliProvider,
        user: AuthenticatedUserDep,
        account: Annotated[str, Body(embed=True)] = cli_accounts.FIRST,
        credit: Annotated[str | None, Body(embed=True)] = None,
    ) -> dict[str, str]:
        """Use one free limit reset of the CLI.

        Args:
            cli: The CLI whose reset to use.
            user: The signed-in local user.
            account: The account of that CLI.
            credit: The reset that the user picked, or ``None`` for the next one.

        Returns:
            The answer from :func:`use_cli_reset`; ``unsupported`` for a CLI without one.
        """
        del user
        return use_cli_reset(cli, settings, account, credit)

    @router.post("/local/cli-usage/{cli}/login", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def cli_login(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, Any]:
        """Start the CLI's own sign-in in a helper VM.

        The CLI runs in a helper VM (``claude setup-token``, ``codex login
        --device-auth`` or ``agy login --no-browser``), nothing opens a browser
        on the host, and the app must open the returned ``url``. With no login
        folder, the answer is ``error``. A sign-in that works also stops the
        processes that the CLI's chats keep, because they hold the old login.

        Args:
            cli: The CLI to sign in.
            user: The signed-in local user.

        Returns:
            ``{status, url, user_code, seconds_left}`` from :func:`start_cli_login`.
        """
        del user
        loop = asyncio.get_running_loop()

        def signed_in() -> None:
            """Forget the old sign-in's limit, and stop the kept CLIs on the API loop, which owns their timers."""
            cli_accounts.clear_limit(CLI_PROVIDER_IDS[cli], cli_accounts.FIRST)
            stop = asyncio.run_coroutine_threadsafe(kept_clis.stop_provider(CLI_PROVIDER_IDS[cli]), loop)
            stop.add_done_callback(log_failure)

        return await asyncio.to_thread(start_cli_login, cli, settings, on_signed_in=signed_in)

    @router.post("/local/cli-usage/{cli}/logout", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def cli_logout(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, str]:
        """Sign the CLI out.

        No command runs for Claude Code: the host deletes its token files, and
        the token stays valid at Anthropic until the user revokes it there.
        Codex and Antigravity run their sign-out in a helper VM, and a status
        check in a separate helper VM decides the result. With no login
        folder, the answer is ``error``. A sign-out also stops the processes that
        the CLI's chats keep, because they hold the old login.

        With the engine in WSL, the engine signs out the CLI of the Linux system, and nothing changes in Windows.

        The user's own CLI on this computer stays signed in. For Antigravity the
        chats' Google sign-in, which only Skynet uses, goes too.

        Args:
            cli: The CLI to sign out.
            user: The signed-in local user.

        Returns:
            ``{status}`` from :func:`sign_out_cli`, or ``mac_signed_in`` when chats and
            runs can still use a sign-in on this computer.
        """
        del user
        if wsl_engine.is_on():
            try:
                await cli_sign_out.sign_out(CLI_PROVIDER_IDS[cli])
            except cli_sign_out.SignOutError:
                return {"status": "error"}
            return {"status": "signed_out"}
        if cli == "antigravity":
            # A chat's agy that still runs could write its token file again.
            await kept_clis.stop_provider(CLI_PROVIDER_IDS[cli])
        try:
            return await asyncio.to_thread(cli_session.sign_out_state, cli, settings, sign_out_cli)
        finally:
            if cli == "antigravity":
                antigravity_sign_in.SIGN_IN.lost(signed_out=True)
            # After the token files are gone: a turn or prewarm that read the old token before
            # then has an older sign-out count and keeps no CLI.
            await kept_clis.stop_provider(CLI_PROVIDER_IDS[cli])

    @router.get(
        "/local/cli-usage/{cli}/login-folder", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    async def cli_login_folder(
        cli: CliProvider, user: AuthenticatedUserDep, runs: Annotated[bool, Query()] = False
    ) -> dict[str, str]:
        """Report the sign-in that local runs can use.

        Args:
            cli: The CLI to check.
            user: The signed-in local user.
            runs: Ask about the default account, which a run uses, not about the first account.

        Returns:
            ``signed_in`` with ``source`` ``mac`` when runs can use the sign-in on this computer,
            else ``{status}`` from :func:`login_state`. A Claude Code login made in Skynet
            also has ``expires_at``. With the engine in WSL, the chats' sign-in is the engine's answer.
        """
        del user
        if wsl_engine.is_on() and not runs:
            try:
                row = await engine_accounts.read_row(get_engine().client(), CLI_PROVIDER_IDS[cli])
            except (T3EngineError, cli_accounts.AccountError):
                row = None
            if row and not row["installed"]:
                return {"status": "not_installed"}
            return {"status": row["signIn"] if row and row["signIn"] != "unknown" else "error"}
        return await run_in_threadpool(cli_session.login_folder_state, cli, settings, login_state, runs=runs)

    @router.post("/local/cli-usage/{cli}/install", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_install(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, str]:
        """Install the CLI into its Mac login folder.

        Args:
            cli: The CLI to install.
            user: The signed-in local user.

        Returns:
            ``{status}`` from :func:`install_cli`.
        """
        del user
        return install_cli(cli, settings)

    @router.post(
        "/local/cli-usage/{cli}/login/code", include_in_schema=False, dependencies=[Depends(require_local_mode)]
    )
    def cli_login_code(
        cli: CliProvider, user: AuthenticatedUserDep, code: Annotated[str, Body(embed=True)]
    ) -> dict[str, str]:
        """Send the code from the vendor's sign-in page to the running sign-in.

        Args:
            cli: The CLI that signs in.
            user: The signed-in local user.
            code: The code that the user copied.

        Returns:
            ``{status}`` from :func:`submit_login_code`.
        """
        del user
        return submit_login_code(cli, code)

    @router.get("/local/cli-usage/{cli}/models", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    def cli_models(cli: CliProvider, user: AuthenticatedUserDep) -> dict[str, Any]:
        """List the models that the CLI offers, in its own picker order.

        Args:
            cli: The CLI.
            user: The signed-in local user.

        Returns:
            ``{source, models: [{id, label}]}`` from :func:`read_cli_models`.
        """
        del user
        return read_cli_models(cli, settings)

    @router.post("/local/cli-usage/prewarm", include_in_schema=False, dependencies=[Depends(require_local_mode)])
    async def cli_prewarm(
        user: AuthenticatedUserDep,
        model: Annotated[str, Body(embed=True)],
        trust_mode: Annotated[str, Body(embed=True)] = "supervised",
        reasoning_effort: Annotated[str | None, Body(embed=True)] = None,
        fast_mode: Annotated[bool, Body(embed=True)] = False,
        interaction_mode: Annotated[Literal["default", "plan"], Body(embed=True)] = "default",
        code_mode: Annotated[bool, Body(embed=True)] = False,
        prompt_suggestions: Annotated[bool, Body(embed=True)] = False,
        cli_account: Annotated[str | None, Body(embed=True)] = None,
    ) -> dict[str, bool]:
        """Start the CLI of a new chat's draft, so its first message skips the CLI's start-up.

        Args:
            user: The signed-in local user.
            model: The composer pick, ``<provider_id>/<model>``.
            trust_mode: The chat mode.
            reasoning_effort: The effort pick, or ``None``.
            fast_mode: Whether fast mode is on.
            interaction_mode: ``plan`` or ``default``.
            code_mode: Whether the CLI's own code mode is on.
            prompt_suggestions: Whether the user's Chat setting for suggestions is on.
            cli_account: The CLI account pick, or ``None`` for the default account.

        Returns:
            ``{ready}``: whether a CLI for these options waits for the first message. Never with the engine in
            WSL, because Skynet starts a CLI of Windows and the chat uses that of the Linux system.

        Raises:
            HTTPException: 422 when ``trust_mode`` names no chat mode.
        """
        del user
        try:
            mode = chat_mode_of(trust_mode)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Unknown chat mode.") from exc
        turn = CliTurnSettings(
            effort=reasoning_effort,
            fast_mode=fast_mode,
            interaction_mode=interaction_mode,
            code_mode=code_mode,
            prompt_suggestions=prompt_suggestions,
            account=cli_account,
        )
        if wsl_engine.is_on():
            return {"ready": False}
        return {"ready": await prewarm_host_cli(model, mode, turn)}

    return router
