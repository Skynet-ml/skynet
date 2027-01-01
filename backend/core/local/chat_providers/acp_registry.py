"""Run a Mac app chat on any agent in the public ACP registry, as T3 Code's ACP registry driver does.

Ported from T3 Code ``packages/provider-acp-registry/src/server``:
``AcpRegistrySupport.ts`` (the registry fetch and cache, the agent schema,
``resolveAcpRegistryPlatformTarget``, ``resolveAcpRegistryDistribution``,
``normalizeRegistryCommandPath``, ``validateArchiveEntries``, ``archiveKind``,
``installBinary``, ``assertExecutableInRoot``, ``ensureGlobalPackage``, the
install lock and the launch environment), ``adapter.ts`` (the per-agent
flavors), ``devinAcp.ts``, ``kimiAcp.ts`` and ``copilotAcp.ts``.

Each registry agent becomes one provider, ``acp:<registry id>``. T3 hides the
registry agents that a first-class driver runs (``FIRST_CLASS_REGISTRY_AGENT_IDS``);
this module hides those ids and the agents that Skynet's dedicated providers run.
An agent installs into Skynet's own state
folder on its first turn, never into the user's global npm, uv or PATH.
Only the Mac app (``local_state_dir`` set) lists registry agents.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import itertools
import json
import logging
import os
import platform
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from core.config import settings
from core.local import cli_settings, login_env, wsl_engine
from core.local.chat_providers.acp import AcpChatProvider, AcpError
from core.local.chat_providers.acp_terminals import AcpTerminals, TerminalError
from core.local.chat_providers.base import ApprovalDecision, Notice, ProviderEvent, ProviderModel, ToolKind
from core.local.chat_providers.kept_clis import kill_cli
from core.local.claude_code import cli_argv, find_cli, search_path, windows_env
from core.local.cli_accounts import DROID, VENDORS, listing_env
from core.local.cli_commands import CliCommand
from core.local.cli_probe import cli_env, probe_env
from core.platform_compat import IS_WINDOWS, new_group_kwargs

logger = logging.getLogger(__name__)

_DROID_KEY = "FACTORY_API_KEY"
# What Droid's program gives for a used-up plan: HTTP 402 from its server, or this text.
_DROID_LIMIT = re.compile(r"(?:^|[:\"']\s*|Unrecoverable )402\b|usage limit reached", re.IGNORECASE)

REGISTRY_URL = "https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json"
_MAX_REGISTRY_BYTES = 1024 * 1024
_MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024
_MAX_LISTING_BYTES = 64 * 1024 * 1024
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_AGENTS = 512
_REGISTRY_TIMEOUT_SECONDS = 30.0
_ARCHIVE_TIMEOUT_SECONDS = 20 * 60.0
_INSTALL_TIMEOUT_SECONDS = 20 * 60.0
# T3 searches reuse an index younger than this; a launch always uses the newest index it has.
_REFRESH_AGE_SECONDS = 5 * 60.0
_FRESH_SECONDS = 60 * 60.0
_LOCK_RETRIES = 300
_LOCK_DELAY_SECONDS = 0.1
_LOCK_STALE_SECONDS = 5 * 60.0
_STOP_GRACE_SECONDS = 3.0

# The start of every registry agent's provider id, so ``acp:goose``; no built-in CLI id has it.
PROVIDER_ID_PREFIX = "acp:"
LOCAL_AGENT_PREFIX = "local-"
_MAX_LOCAL_ITEMS = 64
_MAX_ARGUMENT = 4096
_LOCAL_AGENTS_LOCK = threading.Lock()

# T3 web ``FIRST_CLASS_REGISTRY_AGENT_IDS`` (its first-class drivers), plus the agents that
# Skynet's dedicated copilot and kiro providers run. Skynet does not support Gemini CLI.
# T3's one Grok Build covers both ``cursor`` and ``grok-build``, and runs the first.
HIDDEN_AGENT_IDS = frozenset(
    {
        "codex-acp",
        "claude-acp",
        "antigravity-acp",
        "opencode",
        "opencode-v2",
        "pi-acp",
        "gemini",
        "github-copilot-cli",
        "kiro",
        "grok-build",
    }
)
# T3 names this agent for what it is now; the index still has the old name.
_LABELS = {"cursor": "Grok Build"}

_AGENT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_RUNNER_VERSION = r"v?[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
_NPX_PACKAGE = re.compile(rf"^(?:@[^/@\s]+/[^@\s]+|[a-z0-9][a-z0-9._-]*)@{_RUNNER_VERSION}$", re.IGNORECASE)
_UVX_PACKAGE = re.compile(rf"^[a-z0-9][a-z0-9._-]*(?:@|==){_RUNNER_VERSION}$", re.IGNORECASE)
_SHA256 = re.compile(r"^[a-f0-9]{64}$", re.IGNORECASE)
_COMMAND_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$", re.IGNORECASE)
_KIMI_SESSION_ID = re.compile(r"^[\w-]+$")
_KIMI_POLLS = 41
_KIMI_POLL_SECONDS = 0.05
# Mistral Vibe's application rate-limit code, outside ACP (T3 MISTRAL_VIBE_RATE_LIMITED).
_INTERNAL_ERROR = -32603
_VIBE_RATE_LIMITED = -31001
_SUBAGENT_STARTED = "cognition.ai/subagent_started"
_SUBAGENT_COMPLETED = "cognition.ai/subagent_completed"


class RegistryError(RuntimeError):
    """A registry fetch, resolve or install failed (T3 ``AcpRegistryError``)."""

    def __init__(self, reason: str, detail: str) -> None:
        """Keep T3's failure reason with the message.

        Args:
            reason: T3's reason, such as ``checksum_mismatch``.
            detail: The message.
        """
        super().__init__(detail)
        self.reason = reason


def _is_str(value: Any, limit: int, pattern: re.Pattern[str] | None = None) -> bool:
    """Tell whether a value is a string within T3's bound and pattern.

    Args:
        value: The value.
        limit: The maximum length.
        pattern: The pattern it must match, if any.

    Returns:
        Whether it is valid.
    """
    return isinstance(value, str) and len(value) <= limit and (pattern is None or pattern.match(value) is not None)


def _is_https(value: Any) -> bool:
    """Tell whether a value is an HTTPS URL with no embedded credentials (T3 ``HttpsUrl``).

    Args:
        value: The value.

    Returns:
        Whether it is valid.
    """
    if not _is_str(value, 2048):
        return False
    try:
        url = urlsplit(value)
    except ValueError:
        return False
    return url.scheme == "https" and bool(url.hostname) and url.username is None and url.password is None


def _is_args(value: Any) -> bool:
    """Tell whether a value is a valid optional ``args`` list.

    Args:
        value: The value.

    Returns:
        Whether it is valid.
    """
    return value is None or (
        isinstance(value, list) and len(value) <= 64 and all(_is_str(item, 1024) for item in value)
    )


def _is_env(value: Any) -> bool:
    """Tell whether a value is a valid optional ``env`` map.

    Args:
        value: The value.

    Returns:
        Whether it is valid.
    """
    return value is None or (
        isinstance(value, dict) and all(_is_str(k, 256) and _is_str(v, 1024) for k, v in value.items())
    )


def _valid_package(value: Any, pattern: re.Pattern[str]) -> bool:
    """Tell whether an ``npx`` or ``uvx`` distribution is valid.

    Args:
        value: The distribution.
        pattern: The exact-version package pattern.

    Returns:
        Whether it is valid.
    """
    return (
        isinstance(value, dict)
        and _is_str(value.get("package"), 256, pattern)
        and _is_args(value.get("args"))
        and _is_env(value.get("env"))
    )


def _valid_binary_target(value: Any) -> bool:
    """Tell whether one platform's binary target is valid (T3 ``AcpRegistryBinaryTarget``).

    Args:
        value: The target.

    Returns:
        Whether it is valid.
    """
    return (
        isinstance(value, dict)
        and _is_https(value.get("archive"))
        and _is_str(value.get("cmd"), 1024)
        and (value.get("sha256") is None or _is_str(value.get("sha256"), 64, _SHA256))
        and _is_args(value.get("args"))
        and _is_env(value.get("env"))
    )


def website(agent: dict[str, Any] | None) -> str | None:
    """Return an agent's registry ``website`` when it is a safe HTTPS link.

    The UI renders it as a link, and the registry is remote data, so any other value gives ``None``.

    Args:
        agent: The registry agent, or ``None``.

    Returns:
        The HTTPS URL, or ``None``.
    """
    value = (agent or {}).get("website")
    return value if _is_https(value) else None


def parse_agent(value: Any) -> dict[str, Any] | None:
    """Validate one registry agent as T3's ``AcpRegistryAgent`` schema does.

    Args:
        value: The raw agent.

    Returns:
        The agent, or ``None`` when it is invalid.
    """
    if not isinstance(value, dict):
        return None
    name, version = value.get("name"), value.get("version")
    distribution = value.get("distribution")
    if not (
        _is_str(value.get("id"), 128, _AGENT_ID)
        and _is_str(name, 160)
        and name.strip()
        and _is_str(version, 128, _VERSION)
        and _is_str(value.get("description"), 1024)
        and isinstance(distribution, dict)
    ):
        return None
    binary, npx, uvx = distribution.get("binary"), distribution.get("npx"), distribution.get("uvx")
    if binary is not None and not (
        isinstance(binary, dict) and all(_valid_binary_target(target) for target in binary.values())
    ):
        return None
    if (npx is not None and not _valid_package(npx, _NPX_PACKAGE)) or (
        uvx is not None and not _valid_package(uvx, _UVX_PACKAGE)
    ):
        return None
    return value


def parse_registry(text: str | bytes) -> list[dict[str, Any]]:
    """Decode a registry index and drop the agents that fail the schema, as T3 does.

    Args:
        text: The ``registry.json`` text.

    Returns:
        The valid agents, in registry order.

    Raises:
        RegistryError: When the envelope is invalid.
    """
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RegistryError("registry_invalid", "The ACP registry is not valid JSON.") from exc
    agents = data.get("agents") if isinstance(data, dict) else None
    if not (_is_str(data.get("version") if isinstance(data, dict) else None, 128, _VERSION)) or not (
        isinstance(agents, list) and len(agents) <= _MAX_AGENTS
    ):
        raise RegistryError("registry_invalid", "The ACP registry has an invalid envelope.")
    valid = []
    for raw in agents:
        agent = parse_agent(raw)
        if agent is None:
            logger.warning("Skipping an invalid ACP registry agent")
        else:
            valid.append(agent)
    return valid


def _local_agent(value: Any) -> dict[str, Any] | None:
    """Validate one agent that the user added by its command, and give it the shape of a registry agent.

    Args:
        value: ``{id, name, command, args}``.

    Returns:
        The agent, or ``None`` when it is invalid.
    """
    if not isinstance(value, dict):
        return None
    name, command, args = value.get("name"), value.get("command"), value.get("args")
    if not (
        _is_str(value.get("id"), 128, _AGENT_ID)
        and value["id"].startswith(LOCAL_AGENT_PREFIX)
        and _is_str(name, 160)
        and name.strip()
        and _is_str(command, _MAX_ARGUMENT)
        and command.strip()
        and isinstance(args, list)
        and len(args) <= _MAX_LOCAL_ITEMS
        and all(_is_str(arg, _MAX_ARGUMENT) and "\0" not in arg for arg in args)
    ):
        return None
    return {
        "id": value["id"],
        "name": name,
        "version": "local",
        "description": "",
        "distribution": {"local": {"command": command, "args": args}},
    }


def _local_command(command: str) -> Path | None:
    """Find the program of an agent that the user added.

    Args:
        command: A path, or a name on the search path.

    Returns:
        The program, or ``None`` when this user cannot run it.
    """
    if "/" in command or os.sep in command:
        with contextlib.suppress(RuntimeError):
            command = str(Path(command).expanduser())
        # A relative path would depend on the backend's own folder.
        if not Path(command).is_absolute():
            return None
    found = shutil.which(command, path=search_path())
    return Path(found) if found else None


def platform_target(system: str | None = None, machine: str | None = None, musl: bool | None = None) -> str | None:
    """Name this host the way the registry does (T3 ``resolveAcpRegistryPlatformTarget``).

    Args:
        system: ``sys.platform``; ``None`` reads this host.
        machine: ``platform.machine()``; ``None`` reads this host.
        musl: Whether Linux uses musl; ``None`` detects it.

    Returns:
        A target such as ``darwin-aarch64``, or ``None`` on an unknown host.
    """
    system = sys.platform if system is None else system
    machine = (platform.machine() if machine is None else machine).lower()
    os_name = {"darwin": "darwin", "linux": "linux", "win32": "windows"}.get(system)
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64"}.get(machine)
    if os_name is None or arch is None:
        return None
    if os_name == "linux" and (any(Path("/lib").glob("ld-musl-*")) if musl is None else musl):
        return f"linux-{arch}-musl"
    return f"{os_name}-{arch}"


def _target_candidates(target: str | None) -> list[str]:
    """Return the binary targets to try (T3 ``resolveAcpRegistryPlatformTargetCandidates``).

    Args:
        target: This host's target.

    Returns:
        The targets, best first.
    """
    if target is None:
        return []
    # Windows 11 ARM can emulate x86_64 binaries when no native build exists.
    return ["windows-aarch64", "windows-x86_64"] if target == "windows-aarch64" else [target]


def resolve_distribution(agent: dict[str, Any], target: str | None) -> dict[str, Any] | None:
    """Pick the agent's distribution for this host: binary, then npx, then uvx (T3 ``auto``).

    Args:
        agent: The agent.
        target: This host's target.

    Returns:
        ``{kind, args, env}`` plus ``target``/``binary``, ``package`` or ``command``, or ``None``.
    """
    distribution = agent["distribution"]
    if "local" in distribution:
        return {"kind": "local", "env": {}, **distribution["local"]}
    binaries = distribution.get("binary") or {}
    for candidate in _target_candidates(target):
        if candidate in binaries:
            binary = binaries[candidate]
            return {
                "kind": "binary",
                "args": binary.get("args") or [],
                "env": binary.get("env") or {},
                "target": candidate,
                "binary": binary,
            }
    for kind in ("npx", "uvx"):
        package = distribution.get(kind)
        if package is not None:
            return {
                "kind": kind,
                "args": package.get("args") or [],
                "env": package.get("env") or {},
                "package": package["package"],
            }
    return None


def command_segments(command: str) -> list[str] | None:
    """Split a registry command path, refusing any that leaves its folder (T3 ``normalizeRegistryCommandPath``).

    Args:
        command: The ``cmd`` or an archive entry.

    Returns:
        The path segments, or ``None`` when the path is unsafe.
    """
    normalized = command.strip().replace("\\", "/")
    normalized = normalized.removeprefix("./")
    segments = [segment for segment in normalized.split("/") if segment]
    if (
        not segments
        or normalized.startswith("/")
        or re.match(r"^[a-zA-Z]:", normalized)
        or any(segment in (".", "..") for segment in segments)
    ):
        return None
    return segments


def safe_archive_entries(listing: str) -> bool:
    """Tell whether every archive entry stays inside the install folder (T3 ``validateArchiveEntries``).

    Args:
        listing: The ``tar -t`` or ``unzip -Z1`` output.

    Returns:
        Whether all entries are safe.
    """
    entries = [entry.strip() for entry in listing.splitlines() if entry.strip()]
    return all(entry == "./" or command_segments(entry) is not None for entry in entries)


def archive_kind(url: str) -> str:
    """Name an archive's format from its URL path (T3 ``archiveKind``).

    Args:
        url: The archive URL.

    Returns:
        ``tar_gz``, ``tar_bz2``, ``zip`` or ``raw``.
    """
    path = urlsplit(url).path.lower()
    if path.endswith((".tar.gz", ".tgz")):
        return "tar_gz"
    if path.endswith((".tar.bz2", ".tbz2")):
        return "tar_bz2"
    return "zip" if path.endswith(".zip") else "raw"


def _package_identity(spec: str, kind: str) -> tuple[str, str]:
    """Split an exact package spec (T3 ``parseNpxPackageSpec`` and ``parseUvxPackageSpec``).

    Args:
        spec: The package spec.
        kind: ``npx`` or ``uvx``.

    Returns:
        The package name and version.
    """
    if kind == "uvx" and "==" in spec:
        name, _, version = spec.rpartition("==")
    else:
        name, _, version = spec.rpartition("@")
    return name, re.sub(r"^v", "", version, flags=re.IGNORECASE)


def _npm_command_name(agent_id: str, package: str, manifest: dict[str, Any]) -> str | None:
    """Pick the package's command (T3 ``npmCommandName``).

    Args:
        agent_id: The registry agent id.
        package: The package name.
        manifest: Its ``package.json``.

    Returns:
        The command name, or ``None`` when it is ambiguous.
    """
    base = package.split("/")[-1]
    bins = manifest.get("bin")
    if isinstance(bins, str):
        return base
    if not isinstance(bins, dict) or not all(_is_str(name, 128, _COMMAND_NAME) for name in bins):
        return None
    names = sorted(bins)
    if len(names) == 1:
        return names[0]
    if base in bins:
        return base
    if agent_id in bins:
        return agent_id
    return names[0] if len(set(bins.values())) == 1 else None


def _command_candidates(agent_id: str, package: str) -> list[str]:
    """List the commands a uv tool may install (T3 ``packageCommandCandidates``).

    Args:
        agent_id: The registry agent id.
        package: The package name.

    Returns:
        The candidate names, without duplicates.
    """
    base = package.split("/")[-1]
    names = [agent_id, base, re.sub(r"-acp$", "", base)]
    return [name for name in dict.fromkeys(names) if _COMMAND_NAME.match(name) and len(name) <= 128]


@functools.cache
def _runner(name: str) -> str | None:
    """Find ``npm`` or ``uv`` once per process; ``find_cli`` may start a login shell.

    Args:
        name: The runner.

    Returns:
        Its path, or ``None``.
    """
    return find_cli(name)


def _executable_in_root(root: Path, executable: Path, make_executable: bool = False) -> Path:
    """Check that the command resolves inside its install folder (T3 ``assertExecutableInRoot``).

    Args:
        root: The install folder.
        executable: The command path.
        make_executable: Whether to set mode 755 first.

    Returns:
        The command's real path.

    Raises:
        RegistryError: When it leaves the folder or is not an executable file.
    """
    real_root, real = root.resolve(), executable.resolve()
    if not real.is_relative_to(real_root):
        raise RegistryError("archive_invalid", "The agent's command resolves outside its install folder.")
    # chmod follows symlinks, so change the mode only once the real path is known to be inside.
    if make_executable:
        real.chmod(0o755)
    info = real.stat()
    # Windows has no executable bit.
    if not stat.S_ISREG(info.st_mode) or not (IS_WINDOWS or info.st_mode & 0o111):
        raise RegistryError("archive_invalid", "The agent's command is not a regular executable file.")
    return real


async def _run(command: str, args: list[str], env: dict[str, str], limit: int = _MAX_LISTING_BYTES) -> str:
    """Run a helper program in its own process group and return its output.

    Args:
        command: The program.
        args: Its arguments.
        env: Its environment.
        limit: The largest output kept.

    Returns:
        Its stdout.

    Raises:
        RegistryError: When it fails, times out or prints too much.
    """
    proc = await asyncio.create_subprocess_exec(
        *cli_argv(command),
        *args,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **new_group_kwargs(),
    )
    try:
        # Python 3.11's ``wait_for`` loses a cancel that comes together with the program's exit.
        async with asyncio.timeout(_INSTALL_TIMEOUT_SECONDS):
            stdout, stderr = await proc.communicate()
    except (TimeoutError, asyncio.CancelledError):
        await kill_cli(proc)
        raise
    name = Path(command).name
    if proc.returncode != 0:
        tail = stderr.decode(errors="replace").strip()[-1000:]
        raise RegistryError("install_failed", f"{name} failed: {tail}")
    if len(stdout) > limit:
        raise RegistryError("install_failed", f"{name} printed too much output.")
    return stdout.decode(errors="replace")


def _bin_folder(root: Path) -> Path:
    """Return the folder with the commands of a managed package prefix (T3 ``AcpRegistrySupport.ts``).

    Args:
        root: The prefix, ``npm`` or ``python``.

    Returns:
        ``<root>/bin``, or the prefix itself for npm on Windows.
    """
    return root if IS_WINDOWS and root.name == "npm" else root / "bin"


class Catalog:
    """The registry index and the agents installed from it (T3 ``AcpRegistryCatalog``)."""

    def __init__(self, root: Path, url: str = REGISTRY_URL, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Bind the catalog to its state folder.

        Args:
            root: The folder for the registry cache and the installs.
            url: The registry URL.
            transport: An HTTP transport for tests.
        """
        self.cache_path = root / "acp-registry" / "registry.json"
        self.local_path = root / "acp-registry" / "local.json"
        self.tools_dir = root / "acp-tools"
        self.url = url
        self.target = platform_target()
        self._transport = transport
        self._agents: list[dict[str, Any]] | None = None
        self._fetched_at = 0.0
        self._fetch_lock = asyncio.Lock()

    def agents(self) -> list[dict[str, Any]]:
        """Return the newest index this process has, reading the disk cache first, then the user's own agents.

        Returns:
            The agents; only the user's own before the first fetch.
        """
        if self._agents is None:
            with contextlib.suppress(OSError, RegistryError):
                self._agents = parse_registry(self.cache_path.read_bytes())
        listed = self._agents or []
        known = {agent["id"] for agent in listed}
        return [*listed, *(agent for agent in self.local_agents() if agent["id"] not in known)]

    def local_agents(self) -> list[dict[str, Any]]:
        """Read the agents that the user added by their command (T3 ``Run a local command``).

        Returns:
            The valid agents, in the order they were added.
        """
        try:
            rows = json.loads(self.local_path.read_bytes())
        except (OSError, ValueError):
            return []
        return [agent for row in rows if (agent := _local_agent(row))] if isinstance(rows, list) else []

    def add_local_agent(self, name: str, command: str, args: list[str]) -> str:
        """Save an ACP agent of the user. Its arguments are literal; no shell reads them.

        Args:
            name: The name to show.
            command: A path, or a name on the search path.
            args: The arguments.

        Returns:
            The provider id.

        Raises:
            RegistryError: ``local_command`` when the program cannot run, ``local_agent`` for another bad value.
        """
        name, command = name.strip(), command.strip()
        with _LOCAL_AGENTS_LOCK:
            agents = self.local_agents()
            taken = {agent["id"] for agent in agents}
            slug = LOCAL_AGENT_PREFIX + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64] or "agent")
            agent_id = next(
                candidate
                for candidate in itertools.chain([slug], (f"{slug}-{number}" for number in itertools.count(2)))
                if candidate not in taken
            )
            agent = _local_agent({"id": agent_id, "name": name, "command": command, "args": args})
            if agent is None or len(agents) >= _MAX_LOCAL_ITEMS:
                raise RegistryError("local_agent", "The name, the command or an argument is not valid.")
            runs = wsl_engine.can_run(command) if wsl_engine.is_on() else _local_command(command) is not None
            if not runs:
                raise RegistryError("local_command", f"Skynet cannot run '{command[:256]}'.")
            self._save_local_agents([*agents, agent])
        return f"{PROVIDER_ID_PREFIX}{agent_id}"

    def remove_local_agent(self, agent_id: str) -> bool:
        """Forget an agent of the user. Its program stays.

        Args:
            agent_id: The agent's id, without ``acp:``.

        Returns:
            Whether it was in the list.
        """
        with _LOCAL_AGENTS_LOCK:
            agents = self.local_agents()
            kept = [agent for agent in agents if agent["id"] != agent_id]
            if len(kept) == len(agents):
                return False
            self._save_local_agents(kept)
        return True

    def _save_local_agents(self, agents: list[dict[str, Any]]) -> None:
        """Write the user's agents.

        Args:
            agents: The agents.
        """
        rows = [{"id": agent["id"], "name": agent["name"], **agent["distribution"]["local"]} for agent in agents]
        self.local_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.local_path.with_name(f"local.json.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.local_path)

    def agent(self, agent_id: str) -> dict[str, Any] | None:
        """Find one agent in the index.

        Args:
            agent_id: The registry id.

        Returns:
            The agent, or ``None``.
        """
        return next((agent for agent in self.agents() if agent["id"] == agent_id), None)

    async def refresh(self, max_age: float = 0.0) -> list[dict[str, Any]]:
        """Fetch the registry, or fall back to the index in memory and then on disk, as T3 does.

        Args:
            max_age: Reuse an index fetched less than this many seconds ago.

        Returns:
            The agents.
        """
        async with self._fetch_lock:
            if self._agents is not None and time.monotonic() - self._fetched_at < max_age:
                return self._agents
            try:
                text = await self._fetch()
                agents = parse_registry(text)
            except (httpx.HTTPError, RegistryError) as exc:
                logger.warning("The ACP registry fetch failed: %s", exc)
                return self.agents()
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.cache_path.with_name(f"registry.json.{os.getpid()}.tmp")
            temporary.write_bytes(text)
            temporary.replace(self.cache_path)
            self._agents, self._fetched_at = agents, time.monotonic()
            return agents

    def is_fresh(self) -> bool:
        """Tell whether the index came from the registry in the last hour, not from an old copy.

        Returns:
            ``False`` when the last fetches failed, so the index may miss a new version.
        """
        return self._fetched_at > 0 and time.monotonic() - self._fetched_at < _FRESH_SECONDS

    async def _fetch(self) -> bytes:
        """Download the registry with T3's size cap.

        Returns:
            The body.

        Raises:
            RegistryError: When the body is too large or the status is not 200.
        """
        body = bytearray()
        async with (
            httpx.AsyncClient(timeout=_REGISTRY_TIMEOUT_SECONDS, transport=self._transport) as client,
            client.stream("GET", self.url) as response,
        ):
            if response.status_code != 200:
                raise RegistryError("registry_unavailable", f"The ACP registry answered {response.status_code}.")
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > _MAX_REGISTRY_BYTES:
                    raise RegistryError("registry_invalid", "The ACP registry is larger than 1 MiB.")
        return bytes(body)

    def _version_root(self, agent: dict[str, Any]) -> Path:
        """Return the agent's install folder for its version (T3 ``agentInstallRoot``).

        Args:
            agent: The agent.

        Returns:
            ``<tools>/<id>/<encoded version>``.
        """
        return self.tools_dir / agent["id"] / quote(agent["version"], safe="")

    def installed(self, agent: dict[str, Any]) -> bool:
        """Tell whether this version of the agent is already installed.

        Args:
            agent: The agent.

        Returns:
            Whether its command exists.
        """
        return self.installed_command(agent) is not None

    def installed_command(self, agent: dict[str, Any]) -> Path | None:
        """Find the command of this version of the agent; nothing is installed.

        Args:
            agent: The agent.

        Returns:
            The command, or ``None`` when this version is not installed.
        """
        distribution = resolve_distribution(agent, self.target)
        if distribution is None:
            return None
        if distribution["kind"] == "local":
            return _local_command(distribution["command"])
        if distribution["kind"] == "binary":
            segments = command_segments(distribution["binary"]["cmd"])
            root = self._version_root(agent) / distribution["target"]
            command = root.joinpath(*segments) if segments is not None else None
            return command if command is not None and command.is_file() else None
        return self._installed_package(agent, distribution["kind"], distribution["package"])

    def installed_versions(self, agent: dict[str, Any]) -> set[str]:
        """List the versions of the agent that Skynet installed.

        A failed package install leaves its folder without a command, so that does not count.

        Args:
            agent: The agent.

        Returns:
            Each version whose install has files. For the user's own agent, a value that changes with its program.
        """
        if "local" in agent.get("distribution", {}):
            command = self.installed_command(agent)
            if command is None:
                return set()
            try:
                stamp = command.stat()
            except OSError:
                return set()
            return {f"{stamp.st_mtime_ns}-{stamp.st_ctime_ns}"}
        versions = set()
        for root in (self.tools_dir / agent["id"]).glob("[!.]*/[!.]*"):
            files = _bin_folder(root) if root.name in ("npm", "python") else root
            # The npm prefix on Windows also holds the packages of an install that failed.
            if files.is_dir() and any(files.glob("*.cmd") if files == root and root.name == "npm" else files.iterdir()):
                versions.add(unquote(root.parent.name))
        return versions

    def installed_any_version(self, agent: dict[str, Any]) -> bool:
        """Tell whether Skynet ever installed the agent, so a version bump does not hide it.

        Args:
            agent: The agent.

        Returns:
            Whether any version's install has files.
        """
        return bool(self.installed_versions(agent))

    async def uninstall(self, agent_id: str) -> None:
        """Delete every version of an agent that Skynet installed (T3 ``uninstallManagedBinary``).

        An agent that the user added by its command keeps its files: Skynet did not install them.

        Args:
            agent_id: The registry id.

        Raises:
            RegistryError: When another install holds the lock too long.
            OSError: When a file cannot be deleted.
        """
        folder = self.tools_dir / agent_id
        if not _AGENT_ID.match(agent_id) or agent_id.startswith(LOCAL_AGENT_PREFIX) or not folder.is_dir():
            return
        async with self._install_lock(agent_id):
            await asyncio.to_thread(shutil.rmtree, folder)

    def runner_available(self, agent: dict[str, Any]) -> bool:
        """Tell whether the agent can run here (T3 ``inspect`` short of ``missing_runner``).

        Args:
            agent: The agent.

        Returns:
            Whether a distribution fits this host and its package runner is installed.
        """
        distribution = resolve_distribution(agent, self.target)
        if distribution is None:
            return False
        if distribution["kind"] == "local":
            return self.installed(agent)
        return distribution["kind"] == "binary" or _runner("npm" if distribution["kind"] == "npx" else "uv") is not None

    async def resolve(self, agent_id: str) -> tuple[str, list[str], dict[str, str], str | None]:
        """Install the agent when needed and return how to launch it (T3 ``resolve``).

        Args:
            agent_id: The registry id.

        Returns:
            The command, its arguments, the distribution's env, and the package bin folder.

        Raises:
            RegistryError: When the agent is unknown, unsupported or fails to install.
        """
        agent = self.agent(agent_id)
        if agent is None:
            raise RegistryError("agent_not_found", f"The ACP registry has no agent '{agent_id}'.")
        try:
            return await self._resolve(agent)
        except RegistryError as exc:
            if exc.reason != "download_failed":
                raise
            # A cached index can pin a version whose archive was since removed upstream.
            latest = next((a for a in await self.refresh() if a["id"] == agent_id), None)
            if latest is None or _launch_identity(latest, self.target) == _launch_identity(agent, self.target):
                raise
            return await self._resolve(latest)

    async def _resolve(self, agent: dict[str, Any]) -> tuple[str, list[str], dict[str, str], str | None]:
        """Install one agent version and return how to launch it (T3 ``resolveWithRegistry``).

        Args:
            agent: The agent.

        Returns:
            The command, its arguments, the distribution's env, and the package bin folder.

        Raises:
            RegistryError: When no distribution fits or the install fails.
        """
        distribution = resolve_distribution(agent, self.target)
        if distribution is None:
            raise RegistryError("unsupported_distribution", f"{agent['id']} has no distribution for {self.target}.")
        if distribution["kind"] == "local":
            program = self.installed_command(agent)
            if program is None:
                raise RegistryError("local_command", f"Skynet cannot run '{distribution['command'][:256]}'.")
            return str(program), list(distribution["args"]), {}, None
        async with self._install_lock(agent["id"]):
            if distribution["kind"] == "binary":
                command, bin_dir = await self._install_binary(agent, distribution), None
            else:
                command, bin_dir = await self._ensure_package(agent, distribution["kind"], distribution["package"])
        return str(command), list(distribution["args"]), dict(distribution["env"]), bin_dir

    @contextlib.asynccontextmanager
    async def _install_lock(self, agent_id: str) -> Any:
        """Hold the agent's install lock file, as T3 ``withInstallPermit`` does across processes.

        Args:
            agent_id: The registry id.

        Yields:
            Nothing; the lock is held inside the block.

        Raises:
            RegistryError: When another install holds the lock too long.
        """
        self.tools_dir.mkdir(parents=True, exist_ok=True)
        lock = self.tools_dir / f"{agent_id}.lock"
        for _ in range(_LOCK_RETRIES):
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                break
            except FileExistsError:
                with contextlib.suppress(OSError):
                    if time.time() - lock.stat().st_mtime > _LOCK_STALE_SECONDS:
                        lock.unlink()
                        continue
                await asyncio.sleep(_LOCK_DELAY_SECONDS)
        else:
            raise RegistryError("install_failed", f"Another install of {agent_id} holds its lock.")
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)

    async def _install_binary(self, agent: dict[str, Any], distribution: dict[str, Any]) -> Path:
        """Download, verify and unpack a binary distribution (T3 ``installBinary``).

        Args:
            agent: The agent.
            distribution: The resolved binary distribution.

        Returns:
            The command's real path.

        Raises:
            RegistryError: On a download, checksum or archive failure.
        """
        target = distribution["binary"]
        segments = command_segments(target["cmd"])
        if segments is None:
            raise RegistryError("archive_invalid", f"{agent['id']} declares an unsafe command path.")
        install_root = self._version_root(agent) / distribution["target"]
        executable = install_root.joinpath(*segments)
        if executable.is_file():
            return _executable_in_root(install_root, executable)
        install_root.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{agent['id']}-install-", dir=install_root.parent))
        try:
            kind = archive_kind(target["archive"])
            archive = staging / {"tar_gz": "agent.tar.gz", "tar_bz2": "agent.tar.bz2", "zip": "agent.zip"}.get(
                kind, "agent.bin"
            )
            digest = await self._download(agent["id"], target["archive"], archive)
            if target.get("sha256") is not None and digest != target["sha256"].lower():
                raise RegistryError(
                    "checksum_mismatch", f"The {agent['id']} download did not match its declared SHA-256."
                )
            extraction_root = staging / "root"
            extraction_root.mkdir()
            if kind == "raw":
                staged = extraction_root.joinpath(*segments)
                staged.parent.mkdir(parents=True, exist_ok=True)
                archive.rename(staged)
            else:
                await self._unpack(agent["id"], kind, archive, extraction_root)
            staged = extraction_root.joinpath(*segments)
            if not staged.exists():
                raise RegistryError("archive_invalid", f"The {agent['id']} archive has no '{target['cmd']}'.")
            _executable_in_root(extraction_root, staged, make_executable=True)
            shutil.rmtree(install_root, ignore_errors=True)
            extraction_root.rename(install_root)
            return _executable_in_root(install_root, executable)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    async def _download(self, agent_id: str, url: str, path: Path) -> str:
        """Stream an archive to disk with T3's size cap and hash it.

        Args:
            agent_id: The registry id, for messages.
            url: The archive URL.
            path: The file to write.

        Returns:
            The SHA-256 hex digest.

        Raises:
            RegistryError: When the download fails or is too large.
        """

        async def check(request: httpx.Request) -> None:
            """Refuse a redirect away from HTTPS, because the registry can leave the checksum out.

            Args:
                request: The next request.

            Raises:
                RegistryError: When the address is not HTTPS.
            """
            if not _is_https(str(request.url)):
                raise RegistryError("download_failed", f"The {agent_id} download left HTTPS.")

        digest, size = hashlib.sha256(), 0
        try:
            async with (
                httpx.AsyncClient(
                    timeout=httpx.Timeout(_ARCHIVE_TIMEOUT_SECONDS),
                    follow_redirects=True,
                    transport=self._transport,
                    event_hooks={"request": [check]},
                ) as client,
                client.stream("GET", url) as response,
            ):
                if response.status_code != 200:
                    raise RegistryError("download_failed", f"The {agent_id} download answered {response.status_code}.")
                with path.open("wb") as file:
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > _MAX_ARCHIVE_BYTES:
                            raise RegistryError("archive_invalid", f"The {agent_id} archive is larger than 1 GiB.")
                        digest.update(chunk)
                        file.write(chunk)
        except httpx.HTTPError as exc:
            raise RegistryError("download_failed", f"Could not download {agent_id}.") from exc
        return digest.hexdigest()

    async def _unpack(self, agent_id: str, kind: str, archive: Path, root: Path) -> None:
        """List an archive, refuse unsafe entries, then extract it with tar or unzip, as T3 does.

        Args:
            agent_id: The registry id, for messages.
            kind: The archive kind.
            archive: The archive file.
            root: The extraction folder.

        Raises:
            RegistryError: When an entry is unsafe or a tool fails.
        """
        env = {**probe_env(), **windows_env(), "PATH": search_path()}
        # The tar of Windows reads zip files too, and a full path keeps out another tar on PATH (T3 does the same).
        tar = str(Path(os.environ["SYSTEMROOT"]) / "System32/tar.exe") if IS_WINDOWS else "tar"
        unzip = kind == "zip" and not IS_WINDOWS
        if unzip:
            listing = await _run("unzip", ["-Z1", str(archive)], env)
        else:
            flag = {"tar_gz": "-tzf", "zip": "-tf"}.get(kind, "-tjf")
            listing = await _run(tar, [flag, str(archive)], env)
        if not safe_archive_entries(listing):
            raise RegistryError("archive_invalid", f"The {agent_id} archive has an unsafe path.")
        if unzip:
            await _run("unzip", ["-q", str(archive), "-d", str(root)], env)
        else:
            flag = {"tar_gz": "-xzf", "zip": "-xf"}.get(kind, "-xjf")
            await _run(tar, [flag, str(archive), "-C", str(root)], env)

    def _package_root(self, agent: dict[str, Any], kind: str) -> Path:
        """Return the managed package prefix (T3 ``packageInstallRoot``).

        Args:
            agent: The agent.
            kind: ``npx`` or ``uvx``.

        Returns:
            ``<version root>/npm`` or ``<version root>/python``.
        """
        return self._version_root(agent) / ("npm" if kind == "npx" else "python")

    def _installed_package(self, agent: dict[str, Any], kind: str, spec: str) -> Path | None:
        """Find the package's command in its managed prefix.

        The prefix holds one exact version, so its files stand in for T3's install receipt.

        Args:
            agent: The agent.
            kind: ``npx`` or ``uvx``.
            spec: The exact package spec.

        Returns:
            The command, or ``None`` when it is not installed.
        """
        root = self._package_root(agent, kind)
        folder = _bin_folder(root)
        name, version = _package_identity(spec, kind)
        if kind == "uvx":
            suffix = ".exe" if IS_WINDOWS else ""
            files = (folder / f"{n}{suffix}" for n in _command_candidates(agent["id"], name))
            return next((file for file in files if file.is_file()), None)
        manifest_path = (root if IS_WINDOWS else root / "lib") / "node_modules" / name / "package.json"
        try:
            if manifest_path.stat().st_size > _MAX_MANIFEST_BYTES:
                return None
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(manifest, dict) or manifest.get("name") != name or manifest.get("version") != version:
            return None
        command = _npm_command_name(agent["id"], name, manifest)
        if not command:
            return None
        file = folder / (f"{command}.cmd" if IS_WINDOWS else command)
        return file if file.is_file() else None

    async def _ensure_package(self, agent: dict[str, Any], kind: str, spec: str) -> tuple[Path, str]:
        """Install an npm or uv package into Skynet's own prefix (T3 ``ensureGlobalPackage``).

        Args:
            agent: The agent.
            kind: ``npx`` or ``uvx``.
            spec: The exact package spec.

        Returns:
            The command and its bin folder.

        Raises:
            RegistryError: When the runner is missing or the install fails.
        """
        manager_name = "npm" if kind == "npx" else "uv"
        manager = _runner(manager_name)
        if manager is None:
            raise RegistryError("runner_unavailable", f"{agent['id']} needs '{manager_name}', which is not installed.")
        existing = self._installed_package(agent, kind, spec)
        root = self._package_root(agent, kind)
        if existing is not None:
            return existing, str(_bin_folder(root))
        root.mkdir(parents=True, exist_ok=True)
        path = os.pathsep.join([str(Path(manager).parent), search_path()])
        env = {k: v for k, v in cli_env().items() if k.lower() != "npm_config_prefix"} | windows_env() | {"PATH": path}
        if kind == "npx":
            env["npm_config_prefix"] = str(root)
            args = ["install", "--global", spec, "--prefix", str(root)]
        else:
            env |= {"UV_TOOL_DIR": str(root), "UV_TOOL_BIN_DIR": str(root / "bin")}
            args = ["tool", "install", "--force", spec]
        await _run(manager, args, env)
        installed = self._installed_package(agent, kind, spec)
        if installed is None:
            raise RegistryError("install_failed", f"{spec} installed, but its command was not found.")
        return installed, str(_bin_folder(root))


def _launch_identity(agent: dict[str, Any], target: str | None) -> str:
    """Describe what a launch would run, to tell whether a new index changes it (T3 ``registryLaunchIdentity``).

    Args:
        agent: The agent.
        target: This host's target.

    Returns:
        A stable JSON string.
    """
    distribution = resolve_distribution(agent, target) or {}
    binary = distribution.get("binary") or {}
    return json.dumps(
        {
            "version": agent["version"],
            "kind": distribution.get("kind"),
            "package": distribution.get("package"),
            "archive": binary.get("archive"),
            "cmd": binary.get("cmd"),
            "sha256": binary.get("sha256"),
            "args": distribution.get("args"),
            "env": sorted((distribution.get("env") or {}).items()),
        },
        sort_keys=True,
    )


def _record(value: Any) -> dict[str, Any]:
    """Return a value when it is a JSON object, else ``{}``.

    Args:
        value: Any value.

    Returns:
        The object or ``{}``.
    """
    return value if isinstance(value, dict) else {}


def normalize_devin_update(params: dict[str, Any]) -> dict[str, Any]:
    """Route a Devin subagent update to its parent session (T3 ``normalizeDevinSessionUpdate``).

    Args:
        params: The ``session/update`` params.

    Returns:
        The routed params.
    """
    update = _record(params.get("update"))
    meta = _record(update.get("_meta"))
    parent = _record(meta.get("cognition.ai/subagent_context")).get("parentAgentId")
    routed = {**params, "sessionId": parent} if isinstance(parent, str) and parent != "root" else params
    message_id = meta.get("cognition.ai/streamingMessageId")
    if update.get("sessionUpdate") in ("agent_message_chunk", "agent_thought_chunk") and isinstance(message_id, str):
        return {**routed, "update": {**update, "messageId": message_id}}
    return routed


def normalize_devin_tool(tool: dict[str, Any]) -> dict[str, Any]:
    """Name a Devin tool call from its inference tool name, and show a subagent's result (T3 ``normalizeDevinToolCall``).

    Args:
        tool: The tracked tool call.

    Returns:
        The tool call with a better title; a finished subagent carries its summary and outcome.
    """
    meta = _record(tool.get("_meta"))
    name = meta.get("cognition.ai/inferenceToolName")
    if isinstance(name, str) and tool.get("title") in (None, "", "Tool"):
        tool = {**tool, "title": name}
    # T3 extractDevinSubagentUpdate: the completed meta, not the tool status, carries the subagent's outcome.
    completed = _record(meta.get(_SUBAGENT_COMPLETED))
    if isinstance(completed.get("agentId"), str):
        summary = completed.get("summary")
        status = "failed" if completed.get("success") is False else "completed"
        tool = {**tool, "status": status, **({"rawOutput": summary} if isinstance(summary, str) else {})}
    return tool


def devin_subagent(tool: dict[str, Any]) -> str | None:
    """Return the child agent id of a Devin subagent tool call (T3 ``extractDevinSubagentUpdate``).

    Args:
        tool: The tracked tool call.

    Returns:
        The agent id, or ``None`` for another tool.
    """
    meta = _record(tool.get("_meta"))
    data = _record(meta.get(_SUBAGENT_COMPLETED)) or _record(meta.get(_SUBAGENT_STARTED))
    agent_id = data.get("agentId")
    return agent_id if isinstance(agent_id, str) else None


def devin_answerable_options(options: list[Any]) -> list[Any]:
    """Drop Devin's ``plan_bypass`` option (T3 ``devinAnswerablePermissionOptions``).

    Args:
        options: The permission options.

    Returns:
        The options T3 may answer with.
    """
    # Devin's plan exit offers several allow_once options in no promised order; T3 never answers with bypass.
    return [option for option in options if str(_record(option).get("optionId", "")).strip() != "plan_bypass"]


def kimi_turn_failure(line: str) -> tuple[str, str] | None:
    """Read a failed ``turn.ended`` record of Kimi's main agent (T3 ``turnFailure``).

    Args:
        line: One ``wire.jsonl`` line.

    Returns:
        The error message and T3's failure class, or ``None`` when the line is not a failed main-agent turn.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not (
        isinstance(record, dict)
        and record.get("type") == "turn.ended"
        and record.get("agentId") == "main"
        and record.get("reason") == "failed"
    ):
        return None
    error = _record(record.get("error"))
    message = error.get("message")
    code = error.get("code")
    failure_class = (
        "usage_limit"
        if code == "provider.rate_limit"
        else "transport_error"
        if code == "provider.connection_error"
        else "provider_error"
    )
    return (message if isinstance(message, str) else "Kimi stopped this turn because of an error.", failure_class)


# The agents that said, at their last start, that they take the protocol's ``logout`` request.
LOGOUT_AGENTS: set[str] = set()


class RegistryChatProvider(AcpChatProvider):
    """One chat session on a registry agent. ``create_session_class`` sets the agent."""

    agent_id = ""
    catalog: Catalog | None = None
    capabilities = AcpChatProvider.capabilities

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session; the agent installs and starts on the first turn.

        Args:
            binary: Unused; the registry chooses the command.
        """
        super().__init__(binary)
        self._launch: tuple[list[str], dict[str, str], str | None] = ([], {}, None)
        # Whether the session runs on an added account of Droid.
        self._added_account = False
        self._terminals: AcpTerminals | None = None
        self._terminal_env: dict[str, str] = {}
        self._terminal_tasks: set[asyncio.Task[None]] = set()
        # The commands that the user approved and that did not start yet.
        self._approved_commands = 0

    async def _start(self, cwd: Path, env: dict[str, str]) -> None:
        """Install the agent when needed, then start it through the ACP client (T3 ``makeAcpRegistryRuntime``).

        The user's own program replaces the installed command and keeps the registry's arguments.

        Args:
            cwd: The process's working folder.
            env: Extra environment variables.

        Raises:
            AcpError: When the agent cannot be installed.
        """
        assert self.catalog is not None
        self._added_account = VENDORS[DROID].folder_variable in env
        # ``launch_env`` runs on the event loop, where it cannot wait for the login shell.
        await asyncio.to_thread(login_env.wait)
        program = cli_settings.own_program(self.provider_id)
        if program is not None:
            agent = self.catalog.agent(self.agent_id)
            distribution = (resolve_distribution(agent, self.catalog.target) if agent else None) or {}
            self._binary = program
            self._launch = list(distribution.get("args") or []), dict(distribution.get("env") or {}), None
        else:
            try:
                command, args, dist_env, bin_dir = await self.catalog.resolve(self.agent_id)
            except (RegistryError, OSError) as exc:
                raise AcpError(f"could not install {self.agent_id}: {exc}") from exc
            self._binary, self._launch = command, (args, dist_env, bin_dir)
        self._terminal_env = {**self.launch_env(), **env}
        await super()._start(cwd, env)
        auth = _record(_record(self._init.get("agentCapabilities")).get("auth"))
        if auth.get("logout") not in (None, False):
            LOGOUT_AGENTS.add(self.provider_id)
        else:
            LOGOUT_AGENTS.discard(self.provider_id)

    def launch_args(self) -> list[str]:
        """Return the distribution's arguments.

        Returns:
            The arguments.
        """
        return self._launch[0]

    def launch_env(self) -> dict[str, str]:
        """Return the allow-listed environment plus the user's and the distribution's, package bin folder first.

        The backend's own environment holds its database address and signing secrets, so a
        third-party agent must never get all of it.

        Returns:
            The environment.
        """
        _args, dist_env, bin_dir = self._launch
        path = os.pathsep.join([bin_dir, search_path()]) if bin_dir else search_path()
        env = {
            **cli_env(),
            **cli_settings.user_env(self.provider_id),
            **cli_settings.keys_env(self.provider_id),
            "PATH": path,
            **dist_env,
        }
        if self._added_account:
            # Droid uses a key before the sign-in of its folder, so the turn would count on the key's account.
            env.pop(_DROID_KEY, None)
        return env

    def limit_reached(self, error: AcpError) -> bool:
        """Tell whether a failed prompt met a usage limit of the plan.

        Args:
            error: The ``session/prompt`` error.

        Returns:
            Whether it did. Droid has no error code for it: it gives the text of its server's answer.
        """
        if self.provider_id != DROID:
            return super().limit_reached(error)
        return _DROID_LIMIT.search(f"{error}: {error.data or ''}") is not None

    def client_capabilities(self) -> dict[str, Any]:
        """Add T3's ``plan`` capability and the agent's capability meta.

        Returns:
            The capabilities.
        """
        capabilities = {**super().client_capabilities(), "plan": {}}
        if self.agent_id == "devin":
            capabilities["_meta"] = {"cognition.ai/subagentSupport": True, "cognition.ai/messageGrouping": True}
            # Devin sends shell source, and Windows has no shell for it.
            capabilities["terminal"] = not IS_WINDOWS and not self._no_tools
        return capabilities

    async def _on_request(self, rpc_id: Any, method: str, params: dict[str, Any]) -> None:
        """Run Devin's commands (T3 ``wireAcpRuntimeTerminalHandlers``); the base answers the rest.

        Args:
            rpc_id: The request id.
            method: The request method.
            params: Its params.
        """
        if self.agent_id != "devin" or IS_WINDOWS or not method.startswith("terminal/"):
            await super()._on_request(rpc_id, method, params)
            return
        # A wait for a command's exit must not stop the reader of the agent's other messages.
        task = asyncio.create_task(self._on_terminal(rpc_id, method, params))
        self._terminal_tasks.add(task)
        task.add_done_callback(self._terminal_tasks.discard)

    async def _on_terminal(self, rpc_id: Any, method: str, params: dict[str, Any]) -> None:
        """Answer one ``terminal/*`` request.

        Args:
            rpc_id: The request id.
            method: The request method.
            params: Its params.
        """
        try:
            if method == "terminal/create":
                self._check_command()
            if self._terminals is None:
                self._terminals = AcpTerminals(self._cwd, self._terminal_env)
            answer: dict[str, Any] = {"result": await self._terminals.handle(method, params)}
        except (TerminalError, KeyError, TypeError) as exc:
            answer = {"error": {"code": _INTERNAL_ERROR, "message": str(exc)}}
        with contextlib.suppress(AcpError):
            await self._send({"id": rpc_id, **answer})

    def _check_command(self) -> None:
        """Refuse a command that the chat mode or the user did not allow (T3 ``guardClientTerminalCreate``).

        T3 lets one approval open every command of the turn. Here it opens one command.

        Raises:
            TerminalError: When the command may not run.
        """
        if self._interrupting:
            raise TerminalError("The user stopped the turn.")
        if self._no_tools:
            raise TerminalError("This turn has no tools.")
        disposition = self.disposition(self._mode, self._cwd, {"toolCall": {"kind": "execute"}})
        if disposition == "allow" or (disposition == "ask" and self._memory().commands_approved):
            return
        if disposition == "ask" and self._approved_commands:
            self._approved_commands -= 1
            return
        raise TerminalError(
            "The active Skynet runtime policy requires approval for terminal/create. "
            "Request permission with session/request_permission before retrying."
            if disposition == "ask"
            else "The active Skynet runtime policy does not allow terminal/create."
        )

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer an approval request, and remember an approved command for its ``terminal/create``.

        Args:
            request_id: The event's request id.
            decision: The user's answer.
        """
        if request_id in self._pending and request_id in self._pending_commands:
            self._pending_commands.discard(request_id)
            if decision is ApprovalDecision.ACCEPT_FOR_SESSION:
                self._memory().commands_approved = True
            elif decision is ApprovalDecision.ACCEPT:
                self._approved_commands += 1
        await super().respond(request_id, decision)

    async def close(self) -> None:
        """Stop the agent, then the commands that it started."""
        await super().close()
        if self._terminals is not None:
            await self._terminals.close()
        await asyncio.gather(*self._terminal_tasks, return_exceptions=True)

    def normalize_update(self, params: dict[str, Any]) -> dict[str, Any]:
        """Apply Devin's update routing.

        Args:
            params: The ``session/update`` params.

        Returns:
            The params to route.
        """
        return normalize_devin_update(params) if self.agent_id == "devin" else params

    def normalize_tool(self, tool: dict[str, Any]) -> dict[str, Any]:
        """Apply Devin's tool title.

        Args:
            tool: The tracked tool call.

        Returns:
            The tool call to show.
        """
        if self.agent_id != "devin":
            return tool
        child = devin_subagent(tool)
        if child is not None and tool.get("toolCallId"):
            # Devin routes the child's updates to its agent id, which streams under this item.
            self._subagents[child] = str(tool["toolCallId"])
        return normalize_devin_tool(self._with_terminal_output(tool))

    def _with_terminal_output(self, tool: dict[str, Any]) -> dict[str, Any]:
        """Put a terminal's output in place of its reference (T3 ``resolveEmbeddedTerminalContent``).

        Args:
            tool: The tracked tool call.

        Returns:
            The tool call.
        """
        content = tool.get("content")
        if self._terminals is None or not isinstance(content, list):
            return tool
        shown = []
        for entry in content:
            if _record(entry).get("type") == "terminal":
                terminal_id = str(entry.get("terminalId"))
                text = self._terminals.snapshot(terminal_id)
                text = f"[terminal {terminal_id}]" if text is None else text
                entry = {"type": "content", "content": {"type": "text", "text": text}}
            shown.append(entry)
        return {**tool, "content": shown}

    def tool_kind(self, tool: dict[str, Any]) -> ToolKind:
        """Mark Devin's subagent tool calls as subagent items.

        Args:
            tool: The shown tool call.

        Returns:
            The item type.
        """
        if self.agent_id == "devin" and devin_subagent(tool) is not None:
            return "subagent"
        return super().tool_kind(tool)

    def prompt_failure(self, error: AcpError) -> str:
        """Report Mistral Vibe's rate limit as a rate-limit notice (T3 ``acpRegistryPromptFailure``).

        Args:
            error: The ``session/prompt`` error.

        Returns:
            The message.
        """
        message = super().prompt_failure(error)
        if self.agent_id == "mistral-vibe" and error.code == _VIBE_RATE_LIMITED:
            self._events.put_nowait(Notice("error", message, "rate_limit"))
        return message

    def notification_events(self, method: str, params: dict[str, Any]) -> list[ProviderEvent]:
        """Show Mistral Vibe's SDK backoff as a retry notice (T3 ``registerMistralVibeAcpExtensions``).

        Args:
            method: The notification method.
            params: Its params.

        Returns:
            The events.
        """
        detail = params.get("detail")
        if self.agent_id != "mistral-vibe" or method != "_session/retrying" or not isinstance(detail, str):
            return []
        if params.get("sessionId") != self._session_id:
            return []
        kind = "rate_limit" if params.get("category") == "rate_limited" else "retry"
        return [Notice("warning", detail, kind)]

    def permission_options(self, options: list[Any]) -> list[Any]:
        """Apply Devin's option filter.

        Args:
            options: The request's options.

        Returns:
            The answerable options.
        """
        return devin_answerable_options(options) if self.agent_id == "devin" else options

    async def watch_prompt_outcome(self) -> Callable[[dict[str, Any]], Awaitable[str | None]] | None:
        """Read Kimi Code's real turn outcome from its session log (T3 ``makeKimiPromptOutcomeWatch``).

        Kimi Code answers a failed turn with ``end_turn`` and no error; its main
        agent's ``wire.jsonl`` records the real outcome.

        Returns:
            The check, or ``None`` for other agents.
        """
        session_id = self._session_id or ""
        if self.agent_id != "kimi-code" or not _KIMI_SESSION_ID.match(session_id):
            return None
        # The agent runs with the variables that the user saved for it, so its log is where they point.
        env = {**cli_env(), **cli_settings.known_env(self.provider_id)}
        sessions = Path(env.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code") / "sessions"

        def find_wire() -> Path | None:
            """Find this session's main-agent log in any workspace folder.

            Returns:
                The log, or ``None``.
            """
            with contextlib.suppress(OSError):
                for workspace in sorted(sessions.iterdir()):
                    wire = workspace / session_id / "agents" / "main" / "wire.jsonl"
                    if wire.is_file():
                        return wire
            return None

        before = find_wire()
        start = before.stat().st_size if before is not None else 0

        async def check(result: dict[str, Any]) -> str | None:
            """Return the error of a failed turn the log records after the prompt started.

            Args:
                result: The ``session/prompt`` result.

            Returns:
                The error, or ``None``.
            """
            if result.get("stopReason") != "end_turn":
                return None
            # A new session's log can first appear with its first prompt.
            wire = before or find_wire()
            if wire is None:
                return None
            offset, ended = start, None
            # Kimi writes turn.ended on a microtask after it answers the prompt.
            for _ in range(_KIMI_POLLS):
                with contextlib.suppress(OSError), wire.open("rb") as file:
                    file.seek(offset)
                    data = file.read()
                    complete = data.rfind(b"\n") + 1
                    offset += complete
                    for line in data[:complete].decode(errors="replace").splitlines():
                        with contextlib.suppress(ValueError):
                            record = _record(json.loads(line))
                            if record.get("type") == "turn.ended" and record.get("agentId") == "main":
                                ended = line
                failure = kimi_turn_failure(ended) if ended else None
                if failure is not None and failure[1] == "usage_limit":
                    self._events.put_nowait(Notice("error", failure[0], "rate_limit"))
                if ended:
                    return failure[0] if failure is not None else None
                await asyncio.sleep(_KIMI_POLL_SECONDS)
            logger.warning("Kimi's session log has no outcome for this turn.")
            return None

        return check


class RegistryProviderFactory:
    """The ``PROVIDER`` hooks for one registry agent."""

    def __init__(self, catalog: Catalog, agent: dict[str, Any]) -> None:
        """Bind the factory to an agent.

        Args:
            catalog: The catalog.
            agent: The agent.
        """
        self._catalog = catalog
        self._agent_id = agent["id"]
        self.provider_id = f"{PROVIDER_ID_PREFIX}{agent['id']}"
        self.binary = agent["id"]
        self.label = _LABELS.get(agent["id"]) or agent["name"].strip()
        self._session_class = type(
            "RegistryChatProvider_" + re.sub(r"\W", "_", agent["id"]),
            (RegistryChatProvider,),
            {"provider_id": self.provider_id, "binary": agent["id"], "agent_id": agent["id"], "catalog": catalog},
        )
        self.capabilities = self._session_class.capabilities

    def available(self) -> bool:
        """Return whether the agent is in the index and can run on this host.

        Returns:
            Whether a distribution fits and its runner is installed, or the user set a program.
        """
        agent = self._catalog.agent(self._agent_id)
        if agent is None:
            return False
        return self._catalog.runner_available(agent) or cli_settings.own_program(self.provider_id) is not None

    def installed(self) -> bool:
        """Return whether Skynet already installed this agent's current version.

        Returns:
            Whether the agent is in the index and its command exists.
        """
        agent = self._catalog.agent(self._agent_id)
        return agent is not None and self._catalog.installed(agent)

    def installed_command(self) -> Path | None:
        """Return the command of this agent's current version that Skynet installed.

        Returns:
            The command, or ``None`` when there is none.
        """
        agent = self._catalog.agent(self._agent_id)
        return self._catalog.installed_command(agent) if agent else None

    def installed_any_version(self) -> bool:
        """Return whether Skynet installed this agent before, in any version.

        Returns:
            Whether the agent is in the index and has an install.
        """
        agent = self._catalog.agent(self._agent_id)
        return agent is not None and self._catalog.installed_any_version(agent)

    def installed_versions(self) -> set[str]:
        """Return the versions of this agent that Skynet installed.

        Returns:
            See :meth:`Catalog.installed_versions`; empty when the index no longer has the agent.
        """
        agent = self._catalog.agent(self._agent_id)
        return self._catalog.installed_versions(agent) if agent else set()

    def agent(self) -> dict[str, Any] | None:
        """Return the agent's registry entry.

        Returns:
            The entry, or ``None`` when the index no longer has it.
        """
        return self._catalog.agent(self._agent_id)

    def index_is_fresh(self) -> bool:
        """Tell whether the agent's index entry is recent.

        Returns:
            See :meth:`Catalog.is_fresh`.
        """
        return self._catalog.is_fresh()

    async def install(self) -> None:
        """Install the index's version of the agent when it is missing.

        Raises:
            RegistryError: When the install fails.
        """
        await self._catalog.resolve(self._agent_id)

    async def list_models(self) -> list[ProviderModel]:
        """Return the installed agent's models; an agent not yet installed offers its default model.

        Listing never installs: the first turn installs the agent, as T3's ``resolve`` does.

        Returns:
            The models.
        """
        agent = self._catalog.agent(self._agent_id)
        if agent is None:
            return []
        if not self._catalog.installed(agent) and cli_settings.own_program(self.provider_id) is None:
            return [ProviderModel("default", "Default (installs on first use)")]
        return await self._session_class().list_models()

    async def list_account_models(self, account: str | None) -> list[ProviderModel]:
        """Return the models that the sign-in of one account gives; only Droid has several accounts.

        Args:
            account: The account, or ``None`` for the default.

        Returns:
            The models.
        """
        env = await asyncio.to_thread(listing_env, self.provider_id, account)
        if env and (self.installed() or cli_settings.own_program(self.provider_id) is not None):
            return await self._session_class().list_models(env)
        return await self.list_models()

    async def list_commands(self, env: Mapping[str, str]) -> AsyncGenerator[tuple[list[CliCommand], bool]]:
        """Read the installed agent's slash commands, read in an empty folder; this never installs the agent.

        Args:
            env: The account's folder variable; empty for an agent with one account.

        Yields:
            The commands so far, and whether the list is full; nothing when the agent is not installed or gave no
            list.
        """
        if not self.installed():
            return
        with tempfile.TemporaryDirectory(prefix="skynet-acp-", ignore_cleanup_errors=True) as empty:
            async with contextlib.aclosing(self._session_class().list_commands(Path(empty), env)) as lists:
                async for listed in lists:
                    yield listed

    def create(self) -> RegistryChatProvider:
        """Return a new session.

        Returns:
            The session.
        """
        return self._session_class()


@functools.cache
def default_catalog() -> Catalog | None:
    """Return the Mac app's catalog in ``<local_state_dir>/chat-providers``.

    Returns:
        The catalog, or ``None`` outside the Mac app.
    """
    if not settings.local_state_dir:
        return None
    return Catalog(Path(settings.local_state_dir) / "chat-providers")


def providers(catalog: Catalog | None = None) -> list[RegistryProviderFactory]:
    """Build one provider per registry agent that fits this host, from the cached index.

    Args:
        catalog: The catalog; ``None`` uses the Mac app's.

    Returns:
        The providers, in registry order, without the hidden agents.
    """
    catalog = catalog or default_catalog()
    if catalog is None:
        return []
    return [
        RegistryProviderFactory(catalog, agent)
        for agent in catalog.agents()
        if agent["id"] not in HIDDEN_AGENT_IDS and resolve_distribution(agent, catalog.target) is not None
    ]


async def refresh_providers(catalog: Catalog | None = None) -> list[RegistryProviderFactory]:
    """Refresh the index when it is older than T3's search age, then build the providers.

    Args:
        catalog: The catalog; ``None`` uses the Mac app's.

    Returns:
        The providers.
    """
    catalog = catalog or default_catalog()
    if catalog is None:
        return []
    await catalog.refresh(_REFRESH_AGE_SECONDS)
    return providers(catalog)
