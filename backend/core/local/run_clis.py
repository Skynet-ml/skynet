"""The CLIs that can run a local optimization run's agent step, and what each run can turn off in them.

A local run uses the user's own CLI on the Mac, driven through ``chat_providers``. The CLI starts with
the user's whole setup, and a run can leave parts of it out. ``SETUP_SWITCHES`` says which parts each CLI
can leave out. It holds only what the CLI's own flags, settings or documentation show, so a part with no
proof counts as not switchable: a control that does nothing would be a false promise.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import Any

from core.api.model_catalog import REASONING_EFFORTS
from core.local import cli_session
from core.local.chat_providers import antigravity_sign_in, registry
from core.local.cli_accounts import FIRST, AccountError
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
    for cli in {*models, *out} - {_ANTIGRAVITY}:
        _listed_sign_ins[cli] = cli not in out
    # A provider that the user turned off has no rows in the listing either.
    return [
        {
            "id": entry["id"],
            "label": entry["label"] or entry["name"],
            "available": entry["installed"],
            "signed_in": _listed_sign_in(entry["id"]) if entry["installed"] else False,
            "models": models.get(entry["id"], []),
            "efforts": [level for level in REASONING_EFFORTS if level in levels.get(entry["id"], ())],
            "setup": asdict(setup_switches(entry["id"])),
        }
        for entry in entries
        if entry["enabled"]
    ]


def _listed_sign_in(provider_id: str) -> bool | None:
    """Return what the listing shows about a CLI's sign-in.

    Args:
        provider_id: The chat provider.

    Returns:
        The answer, or ``None`` when nothing shows it.
    """
    if provider_id == _ANTIGRAVITY:
        return True if cli_session.chat_sign_in(provider_id) else None
    return _listed_sign_ins.get(provider_id)


def cli_label(provider_id: str) -> str:
    """Return a CLI's name for a message.

    Args:
        provider_id: The chat provider.

    Returns:
        The provider's name, or its id when this process does not know it.
    """
    provider = registry.PROVIDERS.get(provider_id)
    return provider.label if provider else provider_id


def cloud_login_problem(provider_id: str) -> str | None:
    """Say when a CLI would need the user's whole Google Cloud login, which stays closed to a run.

    Args:
        provider_id: The chat provider.

    Returns:
        The message for the user, or ``None``.
    """
    if provider_id != _ANTIGRAVITY:
        return None
    method = antigravity_sign_in.sign_in_method()
    if method.kind != "agent-platform" or method.has_key:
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
    if parts := unsupported_parts(provider_id, setup):
        return f"{name} cannot turn off {' and '.join(parts)} for one run. Turn that back on, or choose another CLI."
    if limit := cloud_login_problem(provider_id):
        return limit
    try:
        signed_in = cli_session.chat_sign_in(provider_id)
    except AccountError:
        logger.warning("Skynet cannot read the %s account of new chats", provider_id, exc_info=True)
        return f"Skynet cannot use the {name} account of your chats. Sign in to it again, or choose another account."
    if signed_in is None:
        signed_in = _listed_sign_ins.get(provider_id)
    if signed_in is False:
        return f"Sign in to {name} on this computer before a run uses it."
    return None
