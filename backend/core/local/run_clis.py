"""The CLIs that can run a local optimization run's agent step, and what each run can turn off in them.

A local run uses the user's own CLI on the Mac, driven through ``chat_providers``. The CLI starts with
the user's whole setup, and a run can leave parts of it out. ``SETUP_SWITCHES`` says which parts each CLI
can leave out. It holds only what the CLI's own flags, settings or documentation show, so a part with no
proof counts as not switchable: a control that does nothing would be a false promise.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from core.api.model_catalog import CLI_EFFORTS
from core.config import settings
from core.local import cli_session, cli_sign_out, cli_update, wsl_engine
from core.local.chat_providers import antigravity_sign_in, registry
from core.local.cli_accounts import FIRST, AccountError, choose
from core.local.t3 import accounts as engine_accounts
from core.local.t3.engine import get_engine
from core.models.blackbox import CliSetup

logger = logging.getLogger(__name__)

_ACP_PREFIX = "acp:"
_ANTIGRAVITY = "antigravity"


@dataclass(frozen=True)
class SetupSwitches:
    """Which parts of the user's setup a CLI can leave out for one run."""

    instructions: bool = False
    skills: bool = False
    hooks: bool = False
    mcp_servers: bool = False
    mcp_servers_off: bool = False


# ``cli_run_options`` turns each ``True`` here into the CLI's own flags; keep the two in step. The CLIs that are not
# here (Antigravity, Copilot, Kiro, OpenCode, Muse, fx and the ACP agents) have no switch that Skynet could prove.
SETUP_SWITCHES: dict[str, SetupSwitches] = {
    "claude-code": SetupSwitches(instructions=True, skills=True, hooks=True, mcp_servers=True, mcp_servers_off=True),
    # Codex reads ``~/.codex/AGENTS.md`` with no known switch.
    "codex-cli": SetupSwitches(skills=True, hooks=True, mcp_servers=True, mcp_servers_off=True),
    # Pi turns its MCP servers off only all together.
    "pi": SetupSwitches(instructions=True, skills=True, hooks=True, mcp_servers=True),
}
_PART_NAMES = {
    "instructions": "the global instructions",
    "skills": "skills",
    "hooks": "hooks",
    "mcp_servers": "MCP servers",
    "mcp_servers_off": "single MCP servers",
}
# What the last listing said about each CLI's sign-in, for the CLIs that have no cheap question of their own.
_listed_sign_ins: dict[str, bool] = {}
# When this process last saw a sign-in end well, by CLI. A listing from before it has an old answer.
_sign_ins_ended: dict[str, float] = {}
_sign_outs_ended: dict[str, float] = {}
# The CLIs whose last listing had models.
_with_models: set[str] = set()
# Muse never says whether it is signed in, and it can show saved models while signed out. So T3 Code calls it
# ready when it has models, and never signed in or signed out.
_NO_ANSWER = "muse"


def setup_switches(provider_id: str) -> SetupSwitches:
    """Return which parts of the user's setup a CLI can leave out.

    Args:
        provider_id: The chat provider.

    Returns:
        The switches; all off for a CLI with no proven switch.
    """
    return SETUP_SWITCHES.get(provider_id, SetupSwitches())


def unsupported_parts(provider_id: str, setup: CliSetup | None) -> list[str]:
    """Name the parts that a run wants to leave out but its CLI cannot.

    Args:
        provider_id: The chat provider.
        setup: The run's setup, or ``None`` for the user's whole setup.

    Returns:
        The names for a message to the user.
    """
    if setup is None:
        return []
    off = {
        "instructions": not setup.instructions,
        "skills": not setup.skills,
        "hooks": not setup.hooks,
        "mcp_servers": not setup.mcp_servers,
        "mcp_servers_off": setup.mcp_servers and bool(setup.mcp_servers_off),
    }
    can = asdict(setup_switches(provider_id))
    return [_PART_NAMES[part] for part, wanted in off.items() if wanted and not can[part]]


async def run_cli_list(provider_id: str | None = None) -> list[dict[str, Any]]:
    """List the CLIs that a local run can use, with their models, efforts and setup switches.

    Args:
        provider_id: The one CLI that a user action needs, or ``None`` for all. Only a user action may start
            Antigravity, because a signed-out Antigravity opens a browser.

    Returns:
        ``{id, label, available, signed_in, models, efforts, setup}`` rows. ``signed_in`` is ``None`` when
        Skynet cannot tell. ``models`` holds ``{id, label}`` rows, and ``efforts`` the levels of all of them.
    """
    entries = [entry for entry in await registry.provider_list() if provider_id in (None, entry["id"])]
    started = time.monotonic()
    # An OpenCode run always uses the first account; the other CLIs run on their default.
    rows, signed_out = await registry.host_cli_listing(
        provider_id=provider_id, user_asked=provider_id is not None, accounts={"opencode": FIRST}
    )
    out = {entry["provider"] for entry in signed_out}
    models: dict[str, list[dict[str, str]]] = {}
    levels: dict[str, set[str]] = {}
    for row in rows:
        cli = row["provider"]
        models.setdefault(cli, []).append({"id": row["value"].partition("/")[2], "label": row["label"]})
        # A CLI without this capability ignores a level, so the run setup must not offer one.
        if "effort" in row["capabilities"]:
            levels.setdefault(cli, set()).update(row["reasoning_efforts"])
    _with_models.difference_update(entry["id"] for entry in entries)
    _with_models.update(models)
    for cli in {*models, *out} - {_ANTIGRAVITY, _NO_ANSWER}:
        # A listing that started before a sign-out still holds the old login.
        if _sign_outs_ended.get(cli, -math.inf) >= started:
            continue
        if cli not in out or _sign_ins_ended.get(cli, -math.inf) < started:
            _listed_sign_ins[cli] = cli not in out
    # A listing with no models and no "signed out" answer says nothing, so an old "signed out" is no longer true.
    for entry in entries:
        if entry["id"] not in models and entry["id"] not in out and _listed_sign_ins.get(entry["id"]) is False:
            del _listed_sign_ins[entry["id"]]
    asked = [entry["id"] for entry in entries if entry["enabled"] and entry["installed"]]
    answers = dict(
        zip(asked, await asyncio.gather(*(asyncio.to_thread(_row_sign_in, cli) for cli in asked)), strict=True)
    )
    # A provider that the user turned off has no rows in the listing either.
    return [
        {
            "id": entry["id"],
            "label": entry["label"] or entry["name"],
            "available": entry["installed"],
            "signed_in": answers.get(entry["id"]) if entry["installed"] else False,
            "models": models.get(entry["id"], []),
            "efforts": [level for level in CLI_EFFORTS if level in levels.get(entry["id"], ())],
            "setup": asdict(setup_switches(entry["id"])),
        }
        for entry in entries
        if entry["enabled"]
    ]


def _row_sign_in(provider_id: str) -> bool | None:
    """Return the sign-in that a CLI's row shows, which is the same answer as :func:`sign_in_status`.

    Args:
        provider_id: The chat provider.

    Returns:
        The answer, or ``None`` when nothing shows it. That is also the answer for an Antigravity with no proof.
    """
    try:
        signed_in = sign_in_status(provider_id)
    except AccountError:
        return None
    return signed_in or (None if provider_id == _ANTIGRAVITY else signed_in)


def _mark_file() -> Path | None:
    """Return the file that keeps Muse's completed sign-in across a restart.

    Returns:
        The file, or ``None`` with no state folder.
    """
    return Path(settings.local_state_dir).absolute() / "muse-sign-in.json" if settings.local_state_dir else None


def _marked() -> bool:
    """Tell whether a Muse sign-in completed here and no sign-out followed.

    Returns:
        Whether the mark is saved.
    """
    path = _mark_file()
    try:
        return path is not None and json.loads(path.read_text(encoding="utf-8")) == {_NO_ANSWER: True}
    except (OSError, ValueError):
        return False


def _mark(signed_in: bool) -> None:
    """Save or drop the mark. It holds no account data. A mark that cannot change only costs a restart's memory.

    Args:
        signed_in: Whether to save it.
    """
    path = _mark_file()
    if path is None:
        return
    try:
        if not signed_in:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(json.dumps({_NO_ANSWER: True}), encoding="utf-8")
    except OSError:
        logger.warning("The Muse sign-in mark could not change")


def forget_sign_in(provider_id: str) -> None:
    """Keep that Skynet signed a CLI out, so no earlier answer shows it as signed in.

    Args:
        provider_id: The chat provider.
    """
    if provider_id == _NO_ANSWER:
        _mark(False)
    # Antigravity keeps its own state, which the sign-out already cleared.
    if provider_id != _ANTIGRAVITY:
        # Muse never answers, so only this memory shows the sign-out. The other CLIs are asked again.
        if provider_id == _NO_ANSWER:
            _listed_sign_ins[provider_id] = False
        else:
            _listed_sign_ins.pop(provider_id, None)
        _sign_outs_ended[provider_id] = time.monotonic()
    _with_models.discard(provider_id)


def remember_sign_in(provider_id: str) -> None:
    """Keep that a sign-in ended well, for a CLI that never says whether it is signed in.

    Args:
        provider_id: The chat provider.
    """
    if provider_id != _ANTIGRAVITY:
        _listed_sign_ins[provider_id] = True
        _sign_ins_ended[provider_id] = time.monotonic()
        _sign_outs_ended.pop(provider_id, None)
    if provider_id == _NO_ANSWER:
        _mark(True)


def sign_in_status(provider_id: str) -> bool | None:
    """Tell whether a CLI is signed in: its own answer first, then the last sign-in or listing.

    Args:
        provider_id: The chat provider.

    Returns:
        The answer, or ``None`` when nothing shows it.

    Raises:
        AccountError: The CLI is not installed, or its list of accounts cannot be read.
    """
    signed_in = cli_session.chat_sign_in(provider_id)
    if signed_in is not None:
        return signed_in
    listed = _listed_sign_ins.get(provider_id)
    return True if listed is None and provider_id == _NO_ANSWER and _marked() else listed


async def sign_in_state(provider_id: str) -> dict[str, bool | None]:
    """Tell whether a CLI is signed in, and whether it is ready to use, as T3 Code does.

    A CLI that does not answer lists its models once, so the state is also right after a restart of the backend.
    With the engine in WSL the answer is the engine's, about the CLI in the Linux system.

    Args:
        provider_id: The chat provider.

    Returns:
        ``signed_in``, which is ``None`` when nothing shows it, and ``ready``: signed in, or no answer about
        the sign-in but models, and ``sign_out``: whether Skynet can sign it out.

    Raises:
        AccountError: The CLI is not installed, or its list of accounts cannot be read.
        T3EngineError: The engine in WSL does not answer.
    """
    if wsl_engine.is_on():
        row = await engine_accounts.read_row(get_engine().client(), provider_id)
        if row is None:
            return {"signed_in": None, "ready": False, "sign_out": False}
        answer = {"signed_in": True, "signed_out": False}.get(row["signIn"])
        # The engine is "ready" with a CLI that answers, also when the CLI does not tell its sign-in.
        works = answer is None and row["installed"] and row["status"] == "ready"
        return {"signed_in": answer, "ready": bool(answer or works), "sign_out": row["canSignOut"]}
    signed_in = await asyncio.to_thread(sign_in_status, provider_id)
    if signed_in is None and provider_id not in _with_models:
        await run_cli_list(provider_id)
        signed_in = await asyncio.to_thread(sign_in_status, provider_id)
    return {
        "signed_in": signed_in,
        "ready": signed_in or (signed_in is None and provider_id in _with_models),
        "sign_out": await asyncio.to_thread(cli_sign_out.can_sign_out, provider_id)
        or await cli_sign_out.engine_can_sign_out(provider_id),
    }


def cli_label(provider_id: str) -> str:
    """Return a CLI's name for a message.

    Args:
        provider_id: The chat provider.

    Returns:
        The provider's name, or its id when this process does not know it.
    """
    provider = registry.PROVIDERS.get(provider_id)
    return provider.label if provider else provider_id


def cloud_login_problem(provider_id: str, account_id: str | None = None) -> str | None:
    """Say when a CLI would need the user's whole Google Cloud login, which stays closed to a run.

    Args:
        provider_id: The chat provider.
        account_id: The account, or ``None`` for the one that a run uses.

    Returns:
        The message for the user, or ``None``.
    """
    if provider_id != _ANTIGRAVITY:
        return None
    method = antigravity_sign_in.sign_in_method()
    if method.kind != "agent-platform" or method.has_key:
        return None
    with contextlib.suppress(AccountError):
        # The setting is of the first account; an added one signs in with Google.
        if (account_id or choose(provider_id).id) != FIRST:
            return None
    return (
        "A local run cannot use Antigravity with Google's Agent Platform and no API key. "
        "Add an API key in the Antigravity settings, or choose another sign-in type."
    )


def cli_problem(provider_id: str, setup: CliSetup | None = None) -> str | None:
    """Say why a local run cannot use a CLI. It can start a CLI's own status command, but no model.

    Args:
        provider_id: The chat provider.
        setup: The run's setup choice, or ``None``.

    Returns:
        The message for the user, or ``None`` when nothing speaks against the CLI. A CLI that gives no
        cheap answer about its sign-in counts as usable: its step then reports the sign-in itself.
    """
    name = cli_label(provider_id)
    provider = registry.PROVIDERS.get(provider_id)
    # After a restart this process does not know the user's ACP agents until the registry index loads.
    if provider is None and not provider_id.startswith(_ACP_PREFIX):
        return f"Skynet does not know the CLI {provider_id}."
    if provider is not None and not provider.available():
        return f"{name} is not installed on this computer."
    if broken := cli_update.broken_problem(provider_id):
        return broken
    if parts := unsupported_parts(provider_id, setup):
        return f"{name} cannot turn off {' and '.join(parts)} for one run. Turn that back on, or choose another CLI."
    if limit := cloud_login_problem(provider_id):
        return limit
    try:
        signed_in = sign_in_status(provider_id)
    except AccountError:
        logger.warning("Skynet cannot read the %s account of new chats", provider_id, exc_info=True)
        return f"Skynet cannot use the {name} account of your chats. Sign in to it again, or choose another account."
    if signed_in is False:
        return f"Sign in to {name} on this computer before a run uses it."
    return None
