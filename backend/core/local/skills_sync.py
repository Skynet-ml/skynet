"""Keep the user's own skills on this Mac and the skills of the linked account the same (SKY-1407).

The sync is off until the user turns it on, and it belongs to one link: after
an unlink, or with another account, it is off again. It covers the folders in
the user's skills folder (``~/.claude/skills``) and the skills of the plugins.
Skills of a project or a policy, and folders behind a link, never sync.

The user can choose all skills or single ones. A skill that they take out loses
its pair, so nothing is deleted on any side. With all skills on, the plugins
are on too, until they switch one off.

A plugin's skills go only from this Mac to the account, because its CLI owns
its folder. Each version waits until the user approves these exact files. The
state records which hosted skills came from a plugin, so they never come back
as the user's own skills. A plugin never replaces a skill that it did not send.
A skill that cannot go does not stop the other skills of its plugin.

Each skill that is the same on both sides is a *pair*: its hosted id and the
digest of its files. A side whose skill still has that digest did not change,
so the other side's change or deletion goes to it. When both sides changed,
the later action wins. The sync keeps a copy before it replaces or deletes a
version that the user did not replace himself, and the user can restore it.
The pairs belong to one skills folder: with another folder in its place, both
sides join as in a first sync. They also join when two or more skills had a
pair and all of them are gone from the Mac at once. Then a missing skill comes
back, because no deletion is certain.

A version that a Mac's token wrote waits until the user approves these exact
files on this Mac, because a stolen token could plant a script here. That is
also true for this Mac's own token, unless the state holds the record that this
Mac sent these exact files. A version of the web session comes in directly. A
kept copy of a version that waited needs the same approval before a restore.

The on or off switch of the web chat covers only the web chat. A skill that is
off there does not come to a Mac that does not hold it. A Mac that holds it
keeps it, active and in sync, and the settings say so.

Files reach the skills folder with a rename, after a check of every path, and
the sync never runs one. Logs hold no name and no text of a skill.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable, Collection, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Engine

from ..api.errors import DomainError
from ..config import settings
from ..safe_paths import check_name, is_redirect, open_below, replace_file, stat_redirects
from ..service_gateway.agents.skills import SKILL_FILE
from ..service_gateway.agents.web_skills import (
    SKILL_BYTES_MAX,
    SKILL_FILES_MAX,
    UploadedSkill,
    _name_key,
    is_leftover,
    is_skill_name,
    read_upload,
)
from . import hosted_link, installed_plugins, wsl_engine

logger = logging.getLogger(__name__)

SKILLS_PATH = "/agent/skills"
SYNC_INTERVAL_SECONDS = 60.0
_STATE_FOLDER = "skills-sync"
_STAGE_PREFIX = ".skynet-sync-"
# The CLI keeps its own downloaded skills in this folder of the skills folder.
_NOT_OURS = frozenset({"synced"})
_ENTRIES_MAX = 5_000
_FIELDS = frozenset({"key", "account", "synced_at", "error", "waiting", "skipped"})
# The first two come only from a server that still has its own limit for skills.
_FULL_CODES = frozenset({"agent.skill.limit", "agent.skill.account_full", "user.storage.quota_exceeded"})
# The hosted skill changed after this run read the list, so the next run compares again.
_MOVED_CODES = frozenset({"agent.skill.changed", "agent.skill.not_found", "agent.skill.name_taken"})
# Another upload of the account runs. The run tries again after these seconds, then leaves the skill to the next run.
_BUSY_WAITS = (0.5, 1.0, 2.0)

_SECRET_FILE = re.compile(
    r"(?i)^(?:\.env(?!\.(?:example|sample|template)$)(?:\..+)?|\.envrc|\.netrc|\.npmrc|\.pypirc|id_(?:rsa|dsa|ecdsa|ed25519)"
    r"|credentials(?:\.json)?|.+\.(?:pem|key|p12|pfx|keychain-db))$"
)
# Each repeat ends soon, or no second match can start inside of it, so a long run without a space costs linear time.
_SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b(?:skyd|skyl|skym|github_pat|sk|rk|pk|ghp|gho|ghs|ghu|glpat|xox[abeprs]|AIza|hf)[-_]?[A-Za-z0-9_-]{16,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bnpm_[A-Za-z0-9]{36}\b|\bSG\.[\w-]{16,}\.[\w-]{16,}"
    r"|hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{8,}"
    r"|[A-Za-z0-9_-]\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|(?i:bearer)\s+(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{16,}"
    r"|://[^\s/:@]+:[^\s/@<>{}$]{3,}@"
    # A name such as DB_PASSWORD with a value that is quoted, or that holds a digit.
    r"|(?i:passw(?:or)?d|passphrase|secret|token|api[_-]?key|access[_-]?key)[\"']?\s*[:=]\s*"
    r"(?:\"[^\s\"<>{}$]{8,}\"|'[^\s'<>{}$]{8,}'|(?=[^\s\"'<>{}$()\[\]]{0,200}\d)[^\s\"'<>{}$()\[\]]{8,})"
)

# A plugin's server goes to the account only with a plain address: a query, a user name, a variable or a long random
# piece can be a key.
_SERVER_URL = re.compile(r"https://(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/[A-Za-z0-9._~/-]*)?")
_KEY_LIKE = re.compile(r"(?=[a-z_-]*[A-Z0-9])[A-Za-z0-9_-]{20,}")
_SERVER_URL_MAX = 2048
# The form of a connection's name in the account.
_SERVER_NAME = re.compile(r"[a-z][a-z0-9_-]{0,39}")

# A review shows at most this many characters of one file.
_SHOWN_MAX = 262_144
# And at most this many characters of all files together, as the user sees them.
_SHOWN_TOTAL = 1_048_576
# Words and emojis use these four. A run of them, or one after nothing visible, can hide a message.
_JOINERS = "\u200c\u200d\ufe0e\ufe0f"
_SPECIAL = re.compile(rf"[{_JOINERS}]+|[^\n\t -~]")
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"})
# Characters without a shape that Unicode puts in the categories of marks and letters.
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\uffa0\ufe00-\ufe0f\U000e0000-\U000e0fff]")

# Who wrote a hosted version, in the words of the server. The web session's versions need no approval.
_WRITERS = frozenset({"web", "this_mac", "mac", "api_token"})

# The two sides and the actions of one step.
Side = Literal["mac", "web"]
Action = Literal["none", "pair", "forget", "push", "pull", "delete_mac", "delete_web"]
# What one switch covers: every skill and plugin, every plugin, one skill or one plugin.
Kind = Literal["all", "plugins", "skill", "plugin"]

# One sync or restore at a time, so two never write the skills folder together.
_run_lock = threading.Lock()
_state_lock = threading.RLock()
_last_run = 0.0


class _StoppedError(Exception):
    """The user turned the sync off, or linked another account, while a run was active."""


class _MovedError(Exception):
    """A skill changed while a run handled it. The next run compares it again."""


class _RefusedError(Exception):
    """A folder on the Mac that cannot sync. The message is the reason that the settings show."""


@dataclass(frozen=True)
class LocalSkill:
    """One entry of the skills folder.

    ``refusal`` says why it does not sync. An entry with a refusal still takes
    its name, so the sync neither writes there nor reads a deletion.
    ``edited`` is the time of the last file change, and ``touched`` counts the
    folders too, which also change when a file is removed. ``plugin`` is the id
    of the plugin that holds the skill, and ``folder`` is the skill's place there.
    """

    name: str
    digest: str = ""
    edited: float = 0.0
    touched: float = 0.0
    secret: bool = False
    refusal: str | None = None
    plugin: str | None = None
    folder: Path | None = None


@dataclass(frozen=True)
class HostedSkill:
    """One skill of the account, as the hosted list names it. ``writer`` is the token that sent it."""

    id: str
    name: str
    digest: str
    updated_at: float
    enabled: bool
    writer: Any


@dataclass(frozen=True)
class _Plugin:
    """What one sync does with the skills of one plugin, by the skill's name key.

    ``send`` go to the account when the user approved them, and ``same`` are there already. ``skipped`` holds the
    reason of each other one. ``servers`` is the answer of :func:`_plugin_servers`.
    """

    id: str
    name: str
    skills: dict[str, LocalSkill]
    send: tuple[str, ...]
    same: tuple[str, ...]
    skipped: dict[str, str]
    servers: list[dict[str, str]]


@dataclass(frozen=True)
class _Account:
    """The hosted list. ``offset`` turns a time of this Mac into a time of the server."""

    account: str
    skills: dict[str, HostedSkill]
    deletions: dict[str, float]
    offset: float


# The digest of a folder that did not change since the last look.
_seen_folders: dict[str, tuple[tuple[Any, ...], LocalSkill]] = {}


def skills_root() -> Path:
    """Find the user's own skills folder, as the Claude CLI does.

    Returns:
        The folder, which may not exist yet.
    """
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(config) if config else Path.home() / ".claude") / "skills"


def _folder_id(folder: Path) -> dict[str, float | None] | None:
    """Tell one folder from another one that comes in its place later.

    Args:
        folder: The folder.

    Returns:
        The number and the birth time of the folder, or ``None`` when it is missing or unreadable.
    """
    try:
        info = folder.stat()
    except OSError:
        return None
    # Not the number of the disk: macOS gives a new one at each start. The birth time separates two disks, whose top
    # folders have the same number. Linux does not tell it, so there the folder number alone counts.
    return {"inode": info.st_ino, "born": getattr(info, "st_birthtime", None)}


def _same_folder(saved: Any, folder: dict[str, float | None] | None) -> bool:
    """Say if the folder is the one of the last sync.

    Args:
        saved: The folder in the state file.
        folder: The answer of :func:`_folder_id` now.

    Returns:
        True for the same folder.
    """
    if isinstance(saved, list) and folder is not None:
        # An older version saved the number of the disk and the number of the folder.
        return saved[1:] == [folder["inode"]]
    return saved == folder


def _lost_all(pairs: Mapping[str, Any], local: Mapping[str, LocalSkill]) -> bool:
    """Say if the Mac lost all its paired skills at once, for example with an emptied folder.

    Args:
        pairs: The pairs of the last sync.
        local: The skills on the Mac.

    Returns:
        True for two or more pairs without one skill. The deletion of a last single skill is a normal one.
    """
    return len(pairs) > 1 and not pairs.keys() & local.keys()


def _base() -> Path:
    """Return the folder for the sync's own files.

    Returns:
        A folder in the app's state folder, which no agent reads skills from.

    Raises:
        DomainError: 503 when the app gave no state folder.
    """
    if not settings.local_state_dir:
        raise DomainError("hosted_link.failed", status=503)
    return Path(settings.local_state_dir) / _STATE_FOLDER


def _write_json(path: Path, value: Any) -> None:
    """Write a private JSON file in one step.

    Args:
        path: The file.
        value: The JSON value.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # mkstemp makes the file readable by the user only. On Windows, the profile folder limits who can read it.
    handle, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state-")
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        json.dump(value, file)
    replace_file(tmp, path)


def _link_stamp(engine: Engine, username: str) -> str | None:
    """Name the current link, so a later link never continues its sync.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        A digest of the user, the time and the account of the link, or ``None`` when the Mac has no linked account.
    """
    link = hosted_link.link_status(engine, username)
    if link is None:
        return None
    # A link over an older one keeps its time, so the account must count too.
    linked_at = link.connected_at.replace(tzinfo=None).isoformat()
    return sha256(json.dumps([username, linked_at, link.account_label]).encode()).hexdigest()


def _last_link() -> tuple[str, str] | None:
    """Read whose sync was on last, also while the sync is off.

    Returns:
        The stamp of the link and the tag of its account, or ``None`` when no link proves an account.
    """
    try:
        state = json.loads((_base() / "state.json").read_text(encoding="utf-8"))
        return str(state["link"]), _account_tag(state["account"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _holds_copies() -> bool:
    """Say if this Mac holds a kept copy of any account.

    Returns:
        True when it does.
    """
    return bool(settings.local_state_dir) and any(_copies_folder("*").parent.glob("*/*/copy.json"))


def _copies_owner(engine: Engine, username: str) -> str | None:
    """Find the account whose kept copies the user may reach while the sync is off.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The tag of the account that is linked now, or ``None`` when nothing proves it.
    """
    stamp = _link_stamp(engine, username)
    if stamp is None or not _holds_copies():
        return None
    last = _last_link()
    if last is not None and last[0] == stamp:
        return last[1]
    try:
        return _linked_account(engine, username)[0].account
    except DomainError:
        return None


def _chosen(choice: Mapping[str, Any] | None, kind: Kind, name: str | None, *, on: bool) -> dict[str, Any]:
    """Apply one switch to what the user chose.

    Args:
        choice: The choice before, or ``None`` when nothing is on.
        kind: What the switch covers.
        name: The skill's folder name or the plugin's id, for a switch of one.
        on: The new position.

    Returns:
        The new choice: ``all`` and ``all_plugins``, and in ``skills`` and ``plugins`` each one that the user switched
        on its own. The plugins are in the order in which they chose them.
    """
    nothing: dict[str, Any] = {"all": False, "skills": {}, "all_plugins": False, "plugins": {}}
    old = choice or nothing
    skills, plugins = dict(old["skills"]), dict(old["plugins"])
    if kind in {"skill", "plugin"} and not name:
        return dict(old)
    if kind == "skill" and name:
        key = _name_key(name)
        skills = {other: value for other, value in skills.items() if _name_key(other) != key} | {name: on}
        return {**old, "skills": skills}
    if kind == "plugin" and name:
        if plugins.get(name) is not on:
            plugins.pop(name, None)
        return {**old, "plugins": plugins | {name: on}}
    plugins = {plugin: True for plugin, value in plugins.items() if value and on}
    if kind == "plugins":
        return {**old, "all_plugins": on, "plugins": plugins}
    return {"all": on, "skills": {}, "all_plugins": on, "plugins": plugins}


def _covers(choice: Mapping[str, Any], key: str) -> bool:
    """Tell whether the user chose one of their own skills.

    Args:
        choice: The answer of :func:`_chosen`.
        key: The skill's name key.

    Returns:
        The position of its own switch, or else of the switch for all.
    """
    return next((on for name, on in choice["skills"].items() if _name_key(name) == key), choice["all"])


def _load(engine: Engine, username: str) -> dict[str, Any] | None:
    """Read the state of a sync that is on for the current link and skills folder.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The state, or ``None`` when the sync is off. A damaged file is off.
    """
    if not settings.local_state_dir:
        return None
    try:
        state = json.loads((_base() / "state.json").read_text(encoding="utf-8"))
        if state["root"] != str(skills_root()) or not isinstance(state["pairs"], dict) or not state.keys() >= _FIELDS:
            return None
        # A state file of an older version has no record, so no version counts as sent by this Mac.
        if not isinstance(state.setdefault("sent", {}), dict):
            return None
        # Its one map of approvals did not say if the user agreed to send or to add, so it counts for neither.
        state.pop("approved", None)
        agreed = state.setdefault("agreed", {"mac": {}, "web": {}})
        if not isinstance(agreed["mac"], dict) or not isinstance(agreed["web"], dict):
            return None
        # A sync that an older version turned on covers all skills. Its plugins wait for the user's approval.
        choice = state.setdefault("choice", _chosen(None, "all", None, on=True))
        if not isinstance(choice["skills"], dict) or not isinstance(choice["plugins"], dict):
            return None
        if not isinstance(choice["all"], bool) or not isinstance(choice["all_plugins"], bool):
            return None
        if not all(isinstance(state.setdefault(name, {}), dict) for name in ("from_plugins", "plugins", "sending")):
            return None
        stamp = state["link"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return state if stamp == _link_stamp(engine, username) else None


@contextmanager
def _state(engine: Engine, username: str, key: str) -> Generator[dict[str, Any]]:
    """Change the state of a run that is still current.

    Args:
        engine: The local database.
        username: The local user.
        key: The key of the state that the run started with.

    Yields:
        The state, which is written after the block.

    Raises:
        _StoppedError: When the user turned the sync off, or the link changed.
    """
    with _state_lock:
        state = _load(engine, username)
        if state is None or state["key"] != key:
            raise _StoppedError
        yield state
        _write_json(_base() / "state.json", state)


def _walk(folder: Path) -> tuple[list[tuple[str, str, os.stat_result]], float]:
    """List the files of one skill without following a link.

    Args:
        folder: The skill's folder.

    Returns:
        ``(relative path, path, stat)`` for each file, and the newest time of a folder.

    Raises:
        _RefusedError: For a link, a special file, or more than a skill can hold.
    """
    files: list[tuple[str, str, os.stat_result]] = []
    touched = folder.stat().st_mtime
    waiting = [("", str(folder))]
    entries = size = 0
    while waiting:
        prefix, path = waiting.pop()
        with os.scandir(path) as listing:
            for entry in listing:
                if is_leftover(entry.name):
                    continue
                entries += 1
                info = entry.stat(follow_symlinks=False)
                name = f"{prefix}{entry.name}"
                if stat_redirects(info):
                    raise _RefusedError("link")
                if stat.S_ISDIR(info.st_mode):
                    touched = max(touched, info.st_mtime)
                    waiting.append((f"{name}/", entry.path))
                elif stat.S_ISREG(info.st_mode):
                    size += info.st_size
                    files.append((name, entry.path, info))
                else:
                    raise _RefusedError("link")
                if entries > _ENTRIES_MAX or len(files) > SKILL_FILES_MAX or size > SKILL_BYTES_MAX:
                    raise _RefusedError("too_large")
    return sorted(files), touched


def _read(files: Sequence[tuple[str, str, os.stat_result]]) -> list[tuple[str, bytes]]:
    """Read the files of a skill.

    Args:
        files: The answer of :func:`_walk`.

    Returns:
        The relative paths with their bytes.

    Raises:
        _RefusedError: When a file grew past the limit.
    """
    found: list[tuple[str, bytes]] = []
    left = SKILL_BYTES_MAX
    for name, path, _info in files:
        # A file that became a link after the walk must not send another file.
        with open_below(path[: -len(name) - 1], name) as file:
            data = file.read(left + 1)
        left -= len(data)
        if left < 0:
            raise _RefusedError("too_large")
        found.append((name, data))
    return found


def _checked(name: str, files: Sequence[tuple[str, bytes]]) -> UploadedSkill:
    """Check the files of a skill as an upload does.

    Args:
        name: The skill's name.
        files: The relative paths with their bytes.

    Returns:
        The skill.

    Raises:
        DomainError: When the web would refuse it.
    """
    return read_upload([(f"{name}/{path}", data) for path, data in files])


def _looks_secret(files: Sequence[tuple[str, bytes]]) -> bool:
    """Tell whether a skill seems to hold a key or a password.

    Args:
        files: The relative paths with their bytes.

    Returns:
        True when a file's name or text looks like a secret.
    """
    return any(
        _SECRET_FILE.match(path.rsplit("/", 1)[-1]) or _SECRET_TEXT.search(data.decode("utf-8", "replace"))
        for path, data in files
    )


def _local_skill(folder: Path, name: str | None = None) -> LocalSkill | None:
    """Read one entry of the skills folder, or one skill's folder in a plugin.

    Args:
        folder: The entry.
        name: The skill's name, or ``None`` for the folder's name. A plugin that is itself one skill has its version
            as the folder's name.

    Returns:
        The skill, or ``None`` when it is gone.
    """
    name = name or folder.name
    try:
        if is_redirect(folder):
            return LocalSkill(name, refusal="link")
        if not folder.is_dir():
            return LocalSkill(name, refusal="other")
        files, touched = _walk(folder)
        if not any(path == SKILL_FILE for path, _path, _info in files):
            return LocalSkill(name, refusal="other")
        signature = (name, touched, *((n, i.st_size, i.st_mtime_ns, i.st_ctime_ns, i.st_ino) for n, _p, i in files))
        known = _seen_folders.get(str(folder))
        if known is not None and known[0] == signature:
            return known[1]
        content = _read(files)
        skill = LocalSkill(
            name,
            digest=_checked(name, content).digest,
            edited=max(info.st_mtime for _name, _path, info in files),
            touched=touched,
            secret=_looks_secret(content),
        )
    except FileNotFoundError:
        return LocalSkill(name, refusal="unreadable") if os.path.lexists(folder) else None
    except _RefusedError as exc:
        return LocalSkill(name, refusal=str(exc))
    except DomainError as exc:
        return LocalSkill(name, refusal="too_large" if exc.code == "agent.skill.too_large" else "refused")
    except OSError:
        return LocalSkill(name, refusal="unreadable")
    _seen_folders[str(folder)] = (signature, skill)
    return skill


def local_skills() -> dict[str, LocalSkill] | None:
    """Read the user's own skills folder.

    Returns:
        The entries by the form of the name that ignores case, or ``None`` when the folder is missing or unreadable.
    """
    root = skills_root()
    try:
        names = sorted(entry.name for entry in root.iterdir())
    except OSError:
        return None
    found: dict[str, LocalSkill] = {}
    for name in names:
        key = _name_key(name)
        if name.startswith(".") or key in _NOT_OURS:
            continue
        skill = _local_skill(root / name)
        if skill is None:
            continue
        # A disk that tells upper case from lower case can hold two folders of one name.
        found[key] = LocalSkill(name, refusal="refused") if key in found else skill
    return found


def _plugin_servers(plugin: installed_plugins.InstalledPlugin) -> list[dict[str, str]]:
    """List the MCP servers of a plugin that can run in the account, without a secret.

    Args:
        plugin: The plugin.

    Returns:
        The ``name`` and the ``url`` of each server that has only a plain web address. A server with a header, a key,
        a variable or any other field stays on this Mac, and so does one that is a command.
    """
    found: dict[str, dict[str, str]] = {}
    for server in (server for copy in plugin.copies if copy.enabled for server in copy.servers):
        name, url = server.name.lower(), server.raw.get("url")
        if (
            isinstance(url, str)
            and server.raw.keys() <= {"type", "url"}
            and server.raw.get("type", "http") in {"http", "streamable-http"}
            and len(url) <= _SERVER_URL_MAX
            and _SERVER_URL.fullmatch(url)
            and not _KEY_LIKE.search(url)
            and not _SECRET_TEXT.search(url)
            and _SERVER_NAME.fullmatch(name)
        ):
            found.setdefault(name, {"name": name, "url": url})
    return list(found.values())


def _plugin_skills(choice: Mapping[str, Any]) -> list[tuple[str, str, dict[str, LocalSkill], list[dict[str, str]]]]:
    """Read the skills of the plugins that the user chose. Nothing here writes to a plugin's folder.

    Args:
        choice: The answer of :func:`_chosen`.

    Returns:
        The id, the name, the skills and the web servers of each plugin that is on in a CLI: first the ones that the
        user switched on, in the user's order.
    """
    if not choice["all_plugins"] and True not in choice["plugins"].values():
        return []
    found = {
        plugin.id: plugin
        for plugin in installed_plugins.installed_plugins()
        if plugin.enabled and choice["plugins"].get(plugin.id, choice["all_plugins"])
    }
    groups = []
    for plugin_id in [*(name for name in choice["plugins"] if name in found), *found]:
        plugin = found.pop(plugin_id, None)
        if plugin is None:
            continue
        skills: dict[str, LocalSkill] = {}
        for file in (file for copy in plugin.copies if copy.enabled for file in copy.skills):
            # A command of a plugin is one file in a folder of many. It has no folder to send, so it is no skill here.
            if file.skill.path.name != SKILL_FILE:
                continue
            folder = Path(file.skill.path.parent)
            skill = _local_skill(folder, file.name)
            if skill is None:
                skill = LocalSkill(file.name, refusal="refused")
            key = _name_key(skill.name)
            if key not in skills or skills[key].refusal is not None:
                skills[key] = replace(skill, plugin=plugin_id, folder=folder)
        groups.append((plugin_id, plugin.name, skills, _plugin_servers(plugin)))
    return groups


def _came_from_plugin(record: Mapping[str, Any] | None, hosted: HostedSkill | None) -> bool:
    """Tell whether a hosted skill is the one that a plugin's sync sent.

    Args:
        record: The entry of ``from_plugins`` with the skill's name.
        hosted: The skill of the account.

    Returns:
        True when both name the same hosted skill.
    """
    return record is not None and hosted is not None and record["id"] == hosted.id


def _plan_plugins(
    groups: Sequence[tuple[str, str, dict[str, LocalSkill], list[dict[str, str]]]],
    own: Collection[str],
    hosted: Mapping[str, HostedSkill],
    records: Mapping[str, Mapping[str, Any]],
) -> list[_Plugin]:
    """Choose what goes to the account from each plugin.

    Args:
        groups: The answer of :func:`_plugin_skills`.
        own: The name keys of the user's own skills, which a plugin never replaces.
        hosted: The skills of the account.
        records: The skills that the plugins sent before.

    Returns:
        The plan of each plugin, in the same order.
    """
    plans = []
    claimed: dict[str, str] = {}
    for plugin_id, name, skills, servers in groups:
        new, changed, same, skipped = [], [], [], {}
        for key, skill in skills.items():
            theirs, record = hosted.get(key), records.get(key)
            if record is not None and record["plugin"] != plugin_id:
                record = None
            if skill.refusal is not None:
                skipped[key] = skill.refusal
            elif key in own or claimed.get(key, skill.digest) != skill.digest:
                skipped[key] = "taken"
            elif key in claimed:
                # An earlier plugin has the same files, and one copy in the account is enough.
                continue
            elif theirs is not None and theirs.digest == skill.digest and _came_from_plugin(record, theirs):
                same.append(key)
            elif theirs is None and record is not None and not record.get("again"):
                # The user deleted it in the account. Only a new "on" of the plugin sends it again.
                skipped[key] = "removed"
            elif theirs is None:
                new.append(key)
            elif _came_from_plugin(record, theirs) and record is not None and record["digest"] == theirs.digest:
                changed.append(key)
            else:
                # The user or another plugin put it there, so it is not this plugin's to change, also with equal files.
                skipped[key] = "taken"
        claimed |= {key: skills[key].digest for key in (*new, *changed, *same)}
        plans.append(_Plugin(plugin_id, name, skills, (*changed, *new), tuple(same), skipped, servers))
    return plans


def _epoch(value: Any) -> float:
    """Read a time of the hosted server.

    Args:
        value: The ISO time.

    Returns:
        The seconds since the epoch.
    """
    moment = datetime.fromisoformat(value)
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def _account_tag(value: Any) -> str:
    """Check the id of an account, because it names a folder on this Mac.

    Args:
        value: The id that the server gave.

    Returns:
        The id.

    Raises:
        ValueError: When it is not a digest.
    """
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("account")
    return value


def _read_account(engine: Engine, username: str) -> _Account:
    """Read the state of the account's skills.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The skills, the deletions and the clock difference.

    Raises:
        DomainError: 502 for an answer without a list. A bad answer must never read as "all deleted".
    """
    answer = hosted_link.hosted_get(engine, username, f"{SKILLS_PATH}/sync")
    try:
        skills = [
            HostedSkill(
                str(row["id"]),
                str(row["name"]),
                str(row["digest"]),
                _epoch(row["updated_at"]),
                enabled=row.get("enabled") is not False,
                writer=row.get("written_by"),
            )
            for row in answer["skills"]
        ]
        return _Account(
            account=_account_tag(answer["account"]),
            skills={_name_key(skill.name): skill for skill in skills},
            deletions={str(row["skill_id"]): _epoch(row["deleted_at"]) for row in answer["deletions"]},
            offset=_epoch(answer["now"]) - time.time(),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise DomainError("hosted_link.failed", status=502) from exc


def _linked_account(engine: Engine, username: str) -> tuple[_Account, str]:
    """Read the account together with the link that proves it.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The state of the account and the stamp of its link.

    Raises:
        DomainError: When the server gives no answer, or the link changed during it.
    """
    stamp = _link_stamp(engine, username)
    account = _read_account(engine, username)
    if stamp is None or stamp != _link_stamp(engine, username):
        raise DomainError("hosted_link.failed", status=503)
    return account, stamp


def decide(
    local: LocalSkill | None,
    hosted: HostedSkill | None,
    pair: Mapping[str, Any] | None,
    *,
    offset: float,
    now: float,
    deleted_at: float | None = None,
) -> Action:
    """Choose what one sync does with one skill.

    All times are compared in the server's time. The Mac's clock can be wrong,
    so a change on the Mac is never later than now, and never earlier than the
    last time that this sync saw the skill unchanged.

    Args:
        local: The skill on the Mac, or ``None``.
        hosted: The skill of the account, or ``None``.
        pair: The state at the last sync: ``digest`` and ``seen`` (server time), or ``None``.
        offset: The server's time minus the Mac's time.
        now: The Mac's time.
        deleted_at: When the paired skill left the account, if the account still knows.

    Returns:
        The action.
    """
    seen = float(pair["seen"]) if pair else 0.0
    if local is None and hosted is None:
        return "forget" if pair else "none"
    if local is None:
        assert hosted is not None
        if pair is None:
            return "pull"
        # The Mac does not know when the folder was deleted, so an edit in the account always stays.
        return "delete_web" if hosted.digest == pair["digest"] else "pull"
    # A removed file changes only its folder, which a visit in the Finder can change too.
    edited = max(local.edited, local.touched) if pair else local.edited
    edited_at = max(seen, min(edited, now) + offset)
    if hosted is None:
        if pair is None:
            return "push"
        if local.digest == pair["digest"]:
            return "delete_mac"
        return "push" if deleted_at is None or edited_at > deleted_at else "delete_mac"
    if local.digest == hosted.digest:
        return "none" if pair and pair["digest"] == local.digest and pair["id"] == hosted.id else "pair"
    if pair and local.digest == pair["digest"]:
        return "pull"
    if pair and hosted.digest == pair["digest"]:
        return "push"
    return "push" if edited_at > hosted.updated_at else "pull"


def _source(hosted: HostedSkill) -> str:
    """Name who wrote a version, for the user who must approve it.

    Args:
        hosted: The skill.

    Returns:
        The writer that the server gave, or ``unknown`` for a missing or a new value.
    """
    return hosted.writer if isinstance(hosted.writer, str) and hosted.writer in _WRITERS else "unknown"


class _Run:
    """One pass over the skills of one account."""

    def __init__(self, engine: Engine, username: str, state: Mapping[str, Any], account: _Account) -> None:
        """Keep what every step needs.

        Args:
            engine: The local database.
            username: The local user.
            state: The state at the start.
            account: The hosted list.
        """
        self.engine = engine
        self.username = username
        self.key = state["key"]
        # By the side that holds the version: "mac" is a consent to send it, "web" to add it to this Mac.
        self.agreed: dict[str, dict[str, str]] = state["agreed"]
        self.sent: dict[str, str] = state["sent"]
        self.from_plugins: dict[str, dict[str, Any]] = state["from_plugins"]
        # The plugin skills whose upload started and got no answer.
        self.sending: dict[str, dict[str, Any]] = state["sending"]
        self.plugins: dict[str, dict[str, Any]] = {}
        self.account = account
        self.root = skills_root()
        self.waiting: list[dict[str, Any]] = []
        self.skipped: list[dict[str, str]] = []

    def state(self) -> Any:
        """Open the state for a change.

        Returns:
            The context manager of :func:`_state`.
        """
        return _state(self.engine, self.username, self.key)

    def trusts(self, key: str, hosted: HostedSkill, pair: Mapping[str, Any] | None) -> bool:
        """Say if the files of a hosted skill may be on this Mac without a new approval.

        Args:
            key: The skill's name key.
            hosted: The skill.
            pair: The state at the last sync.

        Returns:
            True for the web session, and for files that the user approved or that this Mac held or sent.
            A writer that is missing or unknown gives False.
        """
        return (
            hosted.writer == "web"
            or hosted.digest == self.agreed["web"].get(key)
            or (pair is not None and hosted.digest == pair["digest"])
            or (hosted.writer == "this_mac" and hosted.digest == self.sent.get(key))
        )

    def pair(self, key: str, skill_id: str, digest: str, *, sent: bool = False) -> None:
        """Record that both sides hold the same files. This uses up the user's approvals of the skill.

        Args:
            key: The skill's name key.
            skill_id: The hosted id.
            digest: The digest of the files.
            sent: True when this Mac just sent these files, and the server confirmed it.
        """
        with self.state() as state:
            self.set_pair(state, key, skill_id, digest, sent=sent)

    def set_pair(self, state: dict[str, Any], key: str, skill_id: str, digest: str, *, sent: bool = False) -> None:
        """Change a state as :meth:`pair` does.

        Args:
            state: The state to change.
            key: The skill's name key.
            skill_id: The hosted id.
            digest: The digest of the files.
            sent: True when this Mac just sent these files, and the server confirmed it.
        """
        if sent:
            state["sent"][key] = digest
        elif state["sent"].get(key) != digest:
            # An older version of this Mac must not come back with a stolen token.
            state["sent"].pop(key, None)
        for agreed in state["agreed"].values():
            agreed.pop(key, None)
        state["pairs"][key] = {"id": skill_id, "digest": digest, "seen": time.time() + self.account.offset}

    def came_from(self, key: str, skill_id: str, local: LocalSkill) -> None:
        """Record that the account holds a plugin's skill. This uses up the user's approval.

        A switch during the upload stops the run, but the skill is in the account then. Without the record it would
        come back as the user's own, so this writes to the state of the account and not to the one of the run.

        Args:
            key: The skill's name key.
            skill_id: The hosted id.
            local: The plugin's skill.

        Raises:
            _StoppedError: When the state is not the one of this account any more.
        """
        record = {"id": skill_id, "digest": local.digest, "plugin": local.plugin}
        if self.from_plugins.get(key) == record:
            return
        with _state_lock:
            records = _kept_records(self.account.account)
            try:
                state = json.loads((_base() / "state.json").read_text(encoding="utf-8"))
                same = state["account"] == self.account.account
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                same = False
            if not same:
                raise _StoppedError
            state["from_plugins"] = {**records, key: record}
            if "agreed" in state:
                state["agreed"]["mac"].pop(key, None)
            state.get("sending", {}).pop(key, None)
            _write_json(_base() / "state.json", state)
        self.from_plugins[key] = record

    def claim_sent(self, own: Collection[str]) -> None:
        """Record the plugin skills that reached the account in a run that got no answer.

        Without the record such a skill is not the plugin's to change any more. Equal files alone are no proof,
        because the user can put the same ones there. An entry stays only while the account looks as it did before
        the upload, because a slow upload can still arrive.

        Args:
            own: The name keys of the user's own skills, which a plugin never takes over.
        """
        if not self.sending:
            return
        still_open = {}
        with self.state() as state:
            for key, sent in state["sending"].items():
                hosted = self.account.skills.get(key)
                if (
                    hosted is not None
                    and key not in own
                    and hosted.writer == "this_mac"
                    and hosted.digest == sent["digest"]
                    and sent["id"] in {None, hosted.id}
                ):
                    record = {"id": hosted.id, "digest": hosted.digest, "plugin": sent["plugin"]}
                    self.from_plugins[key] = state["from_plugins"][key] = record
                    if state["agreed"]["mac"].get(key) == hosted.digest:
                        del state["agreed"]["mac"][key]
                elif key not in own and (
                    sent["id"] is None
                    if hosted is None
                    else sent["id"] == hosted.id and hosted.digest == self.from_plugins.get(key, {}).get("digest")
                ):
                    still_open[key] = sent
            state["sending"] = still_open

    def forget(self, key: str) -> None:
        """Drop a pair, the record of what this Mac sent and the user's approvals of the skill.

        Args:
            key: The skill's name key.
        """
        with self.state() as state:
            for records in (state["pairs"], state["sent"], *state["agreed"].values()):
                records.pop(key, None)

    def drop_outdated(self, held: Collection[tuple[str, LocalSkill]]) -> None:
        """Drop each record of a version that its side no longer holds, so the version asks if it comes back.

        Args:
            held: The skills on the Mac with their name keys. Two plugins can hold two skills of one name.
        """
        on_mac = {(key, skill.digest) for key, skill in held}
        on_web = {(key, skill.digest) for key, skill in self.account.skills.items()}
        with self.state() as state:
            for records, versions in (
                (state["agreed"]["mac"], on_mac),
                (state["agreed"]["web"], on_web),
                (state["sent"], on_web),
            ):
                for key in [key for key, digest in records.items() if (key, digest) not in versions]:
                    del records[key]

    def call(self, method: str, path: str, files: Sequence[tuple[str, bytes]] | None = None) -> Any:
        """Call a skill route, only while the sync is on.

        Args:
            method: The HTTP verb.
            path: The path below the skill routes.
            files: The files of an upload.

        Returns:
            The answer.

        Raises:
            _MovedError: When the hosted skill changed since the list, or the account stays busy with other uploads.
        """
        waits = iter(_BUSY_WAITS)
        while True:
            with self.state():
                pass
            try:
                return hosted_link.hosted_request(
                    self.engine, self.username, method, f"{SKILLS_PATH}{path}", keep_client_status=True, files=files
                )
            except DomainError as exc:
                hosted_code = exc.params.get("hosted_code")
                wait = next(waits, None) if hosted_code == "agent.skill.busy" else None
                if wait is None:
                    if hosted_code == "agent.skill.busy" or hosted_code in _MOVED_CODES:
                        raise _MovedError from exc
                    raise
            time.sleep(wait)

    def download(self, hosted: HostedSkill) -> list[tuple[str, bytes]]:
        """Read the files of a hosted skill and check them as an upload.

        Args:
            hosted: The skill.

        Returns:
            The relative paths with their bytes.

        Raises:
            _MovedError: When the files are not the ones of the list.
        """
        answer = self.call("GET", f"/{hosted.id}/files")
        try:
            files = [
                (row["path"], base64.b64decode(row["base64"]) if "base64" in row else row["text"].encode())
                for row in answer["files"]
            ]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise DomainError("hosted_link.failed", status=502) from exc
        # The check refuses a path that leaves the folder, also from a server that this Mac should not trust.
        if _checked(hosted.name, files).digest != hosted.digest:
            raise _MovedError
        return files

    def keep_hosted(self, key: str, hosted: HostedSkill, pair: Mapping[str, Any] | None) -> None:
        """Keep a copy of a version of the account.

        Args:
            key: The skill's name key.
            hosted: The skill.
            pair: The state at the last sync.
        """
        files = self.download(hosted)
        if _same_copies(self.account.account, hosted.name, hosted.digest):
            return
        _keep(
            self.account.account,
            hosted.name,
            hosted.digest,
            "web",
            lambda folder: _write_files(folder, files),
            trusted=self.trusts(key, hosted, pair),
            source=_source(hosted),
        )

    def push(self, key: str, local: LocalSkill, hosted: HostedSkill | None, pair: Mapping[str, Any] | None) -> None:
        """Send a skill of the Mac to the account.

        Args:
            key: The skill's name key.
            local: The skill on the Mac.
            hosted: The version that it replaces, or ``None``.
            pair: The state at the last sync.
        """
        if (local.secret or local.plugin) and self.agreed["mac"].get(key) != local.digest:
            row = {"name": local.name, "digest": local.digest, "side": "mac"}
            self.waiting.append({**row, "plugin": local.plugin, "secret": local.secret} if local.plugin else row)
            return
        files = _read(_walk(local.folder or self.root / local.name)[0])
        if _checked(local.name, files).digest != local.digest:
            raise _MovedError
        upload = [(f"{local.name}/{path}", data) for path, data in files]
        if hosted is not None and (pair is None or pair["digest"] != hosted.digest):
            self.keep_hosted(key, hosted, pair)
        earlier = None
        if local.plugin:
            with self.state() as state:
                earlier = state["sending"].get(key)
                state["sending"][key] = {
                    "digest": local.digest,
                    "plugin": local.plugin,
                    "id": hosted.id if hosted else None,
                }
        try:
            if hosted is None:
                answer = self.call("POST", f"?account={self.account.account}", upload)
            else:
                answer = self.call("PUT", f"/{hosted.id}?digest={hosted.digest}", upload)
        except (_MovedError, DomainError) as exc:
            # The server refused it, so nothing arrived that a later run could claim. An earlier upload without an
            # answer can be the reason, so its entry comes back.
            if local.plugin and (isinstance(exc, _MovedError) or exc.status_code < 500):
                with self.state() as state:
                    if earlier is None:
                        state["sending"].pop(key, None)
                    else:
                        state["sending"][key] = earlier
            raise
        if local.plugin:
            self.came_from(key, str(answer["id"]), local)
        else:
            self.pair(key, str(answer["id"]), local.digest, sent=True)

    def send_plugin(self, plan: _Plugin) -> None:
        """Send the skills of one plugin, and count how many are in the account.

        Args:
            plan: The answer of :func:`_plan_plugins`.
        """
        before = len(self.waiting)
        hosted = self.account.skills
        for key in plan.same:
            self.came_from(key, hosted[key].id, plan.skills[key])
        for key in plan.send:
            self.step("push", key, plan.skills[key], hosted.get(key), self.from_plugins.get(key))
        for key, reason in plan.skipped.items():
            self.skipped.append({"name": plan.skills[key].name, "reason": reason, "plugin": plan.id})
        self.plugins[plan.id] = {
            "name": plan.name,
            "total": len(plan.skills),
            "synced": sum(
                key not in plan.skipped and self.from_plugins.get(key, {}).get("digest") == skill.digest
                for key, skill in plan.skills.items()
            ),
            "waiting": len(self.waiting) - before,
            "servers": plan.servers,
        }

    def pull(self, key: str, local: LocalSkill | None, hosted: HostedSkill, pair: Mapping[str, Any] | None) -> None:
        """Bring a skill of the account to the Mac, or let it wait for the user's approval.

        Args:
            key: The skill's name key.
            local: The version that it replaces, or ``None``.
            hosted: The skill.
            pair: The state at the last sync.
        """
        if not self.trusts(key, hosted, pair):
            row = {"name": hosted.name, "digest": hosted.digest, "side": "web"}
            self.waiting.append({**row, "id": hosted.id, "source": _source(hosted)})
            return
        files = self.download(hosted)
        keep = False
        if local is not None:
            keep = pair is None or pair["digest"] != local.digest or _holds_git(self.root / local.name)
            if keep:
                _keep_local(self.account.account, self.root, local)
            # Without the pair, a stop between the two renames reads as "new on the web", not as a deletion.
            # The approval stays until the files are in place, so the next run can try again.
            with self.state() as state:
                state["pairs"].pop(key, None)
        try:
            with self.state():
                _place(self.account.account, self.root, hosted.name, files, local, keep=keep)
        except (_MovedError, _RefusedError, OSError):
            # The folder is still there, so the next run must know that only the account changed.
            if local is not None and pair is not None and os.path.lexists(self.root / local.name):
                with self.state() as state:
                    state["pairs"][key] = pair
            raise
        self.pair(key, hosted.id, hosted.digest)

    def delete_mac(self, key: str, local: LocalSkill) -> None:
        """Delete a skill of the Mac that left the account.

        Args:
            key: The skill's name key.
            local: The skill.
        """
        _keep_local(self.account.account, self.root, local)
        with self.state():
            _remove(self.account.account, self.root, local)
        self.forget(key)

    def delete_web(self, key: str, hosted: HostedSkill, pair: Mapping[str, Any] | None) -> None:
        """Delete a skill of the account that left the Mac.

        Args:
            key: The skill's name key.
            hosted: The skill.
            pair: The state at the last sync.
        """
        self.keep_hosted(key, hosted, pair)
        self.call("DELETE", f"/{hosted.id}?digest={hosted.digest}")
        self.forget(key)

    def step(self, action: Action, key: str, local: LocalSkill | None, hosted: HostedSkill | None, pair: Any) -> None:
        """Do the action for one skill, and skip only that skill when it fails for its own reason.

        Args:
            action: The answer of :func:`decide`.
            key: The skill's name key.
            local: The skill on the Mac.
            hosted: The skill of the account.
            pair: The state at the last sync.

        Raises:
            DomainError: When the link or the server fails, so the next skill fails too.
        """
        name = local.name if local else hosted.name if hosted else key
        plugin = {"plugin": local.plugin} if local and local.plugin else {}
        try:
            if action == "forget":
                self.forget(key)
            elif action == "push" and local:
                self.push(key, local, hosted, pair)
            elif action == "pull" and hosted:
                self.pull(key, local, hosted, pair)
            elif action == "delete_mac" and local:
                self.delete_mac(key, local)
            elif action == "delete_web" and hosted:
                self.delete_web(key, hosted, pair)
        except _MovedError:
            logger.info("Skill sync: a skill changed during the run")
        except (_RefusedError, OSError) as exc:
            logger.warning("Skill sync: a skill was not readable or writable (%s)", type(exc).__name__)
            self.skipped.append({"name": name, "reason": "unreadable", **plugin})
        except DomainError as exc:
            hosted_code = exc.params.get("hosted_code")
            refusal = exc.code.startswith("agent.skill.") or (
                exc.code == "hosted_link.failed" and 400 <= exc.status_code < 500 and exc.status_code != 429
            )
            if not refusal:
                raise
            logger.warning("Skill sync: a skill was refused (%s)", hosted_code or exc.code)
            reason = "full" if hosted_code in _FULL_CODES else "refused"
            self.skipped.append({"name": name, "reason": reason, **plugin})


def _write_files(folder: Path, files: Sequence[tuple[str, bytes]], executable: frozenset[str] = frozenset()) -> None:
    """Write checked files into a new folder.

    Args:
        folder: The folder, which does not exist yet.
        files: The relative paths with their bytes, already checked.
        executable: The answer of :func:`_executable` for the files that the user made executable before.
    """
    folder.mkdir()
    for name, data in files:
        for part in name.split("/"):
            check_name(part)
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(data)
        # The account keeps no modes. A script has the same mode as in the web chat.
        path.chmod(0o755 if data.startswith(b"#!") or _composed(name) in executable else 0o644)


@contextmanager
def _stage(root: Path) -> Generator[Path]:
    """Make a work folder next to the skills, so a rename puts a skill in its place in one step.

    Args:
        root: The skills folder.

    Yields:
        The work folder, which is removed after the block. Its name starts with a dot, so no agent loads it.
        It stays when its ``old`` folder still holds a skill, and :func:`_clear_stages` saves that skill later.
    """
    root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=_STAGE_PREFIX, dir=root))
    try:
        yield stage
    finally:
        if not (stage / "old").exists():
            shutil.rmtree(stage, ignore_errors=True)


def _check_unchanged(root: Path, local: LocalSkill) -> None:
    """Check right before a write that the user did not change the skill.

    Args:
        root: The skills folder.
        local: The skill that the run read.

    Raises:
        _MovedError: When it changed.
    """
    current = _local_skill(root / local.name)
    if current is None or current.digest != local.digest:
        raise _MovedError


def _holds_git(folder: Path) -> bool:
    """Say if a skill holds a Git history below its top level, which no replacement can take over.

    Args:
        folder: The skill's folder.

    Returns:
        True with such a history.
    """
    return any(path.parent != folder for path in folder.rglob(".git"))


def _composed(path: str) -> str:
    """Return a path in the form that the account stores. A Mac can hold the same name in another form.

    Args:
        path: The relative path of a file.

    Returns:
        The path with composed accents.
    """
    return unicodedata.normalize("NFC", path)


def _executable(files: Sequence[tuple[str, str, os.stat_result]]) -> frozenset[str]:
    """Name the files that the user can run.

    Args:
        files: The answer of :func:`_walk`.

    Returns:
        The relative paths in the form of :func:`_composed`.
    """
    return frozenset(_composed(name) for name, _path, info in files if info.st_mode & stat.S_IXUSR)


def _take(account: str, root: Path, local: LocalSkill, stage: Path, *, keep: bool) -> Path:
    """Move a skill out of the skills folder, or leave it there when the user just changed it.

    Args:
        account: The account's tag.
        root: The skills folder.
        local: The skill that the run read.
        stage: The work folder.
        keep: True when the skill needs a copy.

    Returns:
        The skill's new place.

    Raises:
        _MovedError: When the user changed the skill, also between the check and the move.
    """
    _check_unchanged(root, local)
    old = stage / "old"
    old.mkdir()
    taken = (root / local.name).rename(old / local.name)
    try:
        # No other program finds the folder here, so this check has no gap.
        if keep:
            _keep_local(account, old, local)
        else:
            _check_unchanged(old, local)
    except BaseException:
        taken.rename(root / local.name)
        old.rmdir()
        raise
    finally:
        _seen_folders.pop(str(taken), None)
    return taken


def _place(
    account: str,
    root: Path,
    name: str,
    files: Sequence[tuple[str, bytes]],
    old: LocalSkill | None,
    *,
    keep: bool,
    executable: frozenset[str] = frozenset(),
) -> None:
    """Put a skill into the skills folder.

    Args:
        account: The account's tag.
        root: The skills folder.
        name: The skill's checked name.
        files: The checked files.
        old: The version that it replaces, or ``None``.
        keep: True when the replaced version needs a copy.
        executable: The files that the user can run, next to those of the replaced version.

    Raises:
        _MovedError: When the user changed or added the folder in the meantime.
    """
    folder = root / (old.name if old else name)
    check_name(folder.name)
    if old:
        executable |= _executable(_walk(folder)[0])
    with _stage(root) as stage:
        _write_files(stage / "new", files, executable)
        if old is None:
            if os.path.lexists(folder):
                raise _MovedError
            (stage / "new").rename(folder)
            return
        taken = _take(account, root, old, stage, keep=keep)
        try:
            (stage / "new").rename(folder)
        except OSError:
            taken.rename(folder)
            (stage / "old").rmdir()
            raise
        # The history of a skill that is a Git repository stays with it.
        # Not ``exists``: a link to a server must not be followed.
        if os.path.lexists(taken / ".git"):
            (taken / ".git").rename(folder / ".git")
        (stage / "old").rename(stage / "gone")


def _remove(account: str, root: Path, local: LocalSkill) -> None:
    """Delete a skill from the skills folder, and keep a copy of it.

    Args:
        account: The account's tag.
        root: The skills folder.
        local: The skill that the run read.
    """
    with _stage(root) as stage:
        _take(account, root, local, stage, keep=True)
        (stage / "old").rename(stage / "gone")


def _copies_folder(account: str) -> Path:
    """Return the folder of the kept copies of one account.

    Args:
        account: The account's tag.

    Returns:
        The folder. Another account never reads it.
    """
    return _base() / "copies" / account


def _copies(account: str) -> list[dict[str, Any]]:
    """List the kept copies of one account, the newest first.

    Args:
        account: The account's tag.

    Returns:
        ``id``, ``name``, ``side``, ``digest``, ``trusted`` and ``kept_at`` of each copy.
    """
    found = []
    for path in _copies_folder(account).glob("*/copy.json"):
        try:
            found.append({**json.loads(path.read_text(encoding="utf-8")), "id": path.parent.name})
        except (OSError, ValueError, TypeError):
            continue
    return sorted(found, key=lambda copy: str(copy.get("kept_at")), reverse=True)


def _keep(
    account: str,
    name: str,
    digest: str,
    side: Side,
    write: Callable[[Path], object],
    *,
    trusted: bool,
    source: str,
) -> None:
    """Keep a copy of a version that the sync replaces or deletes.

    Args:
        account: The account's tag.
        name: The skill's name.
        digest: The digest of its files.
        side: Where the version was.
        write: Writes the files into a folder that does not exist yet.
        trusted: False for files that the user must approve before they come to this Mac.
        source: Who wrote the version.
    """
    folder = _copies_folder(account)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    work = Path(tempfile.mkdtemp(dir=folder, prefix=".new-"))
    try:
        write(work / "files")
        _write_json(
            work / "copy.json",
            {
                "name": name,
                "digest": digest,
                "side": side,
                "trusted": trusted,
                "source": source,
                "kept_at": datetime.now(UTC).isoformat(),
            },
        )
        work.rename(folder / uuid4().hex)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _same_copies(account: str, name: str, digest: str) -> list[Path]:
    """Find the kept copies of the same files.

    Args:
        account: The account's tag.
        name: The skill's name.
        digest: The digest of its files.

    Returns:
        The folders of the files. The digest does not cover file modes and a Git history.
    """
    return [
        _copies_folder(account) / copy["id"] / "files"
        for copy in _copies(account)
        if copy.get("name") == name and copy.get("digest") == digest
    ]


def _is_special(path: Path) -> bool:
    """Say if an entry holds no work and cannot be copied: a socket or a pipe, which Git makes for itself, or a junction.

    Args:
        path: The entry.

    Returns:
        False for a file, a folder and a link.
    """
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        return False
    # A junction has the mode of a folder, so a copy would take the files of its target.
    return is_redirect(path) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))


def _copy_tree(source: Path, folder: Path) -> None:
    """Copy a skill with its file modes and its Git history.

    Args:
        source: The skill.
        folder: The new folder.
    """
    shutil.copytree(
        source, folder, symlinks=True, ignore=lambda at, names: {name for name in names if _is_special(Path(at, name))}
    )


def _tree(folder: Path) -> set[tuple[str, int, int, int]]:
    """Describe everything in a folder, with the file modes and the Git history.

    Args:
        folder: The folder.

    Returns:
        The path, the mode, the size and the time of each entry that a copy holds. The time of a folder does not count.
    """
    found = set()
    for path in folder.rglob("*"):
        if _is_special(path):
            continue
        info = path.lstat()
        size, changed = (0, 0) if stat.S_ISDIR(info.st_mode) else (info.st_size, info.st_mtime_ns)
        found.add((str(path.relative_to(folder)), info.st_mode, size, changed))
    return found


def _keep_local(account: str, root: Path, local: LocalSkill) -> None:
    """Keep a copy of a skill of the Mac, with its file modes and its Git history.

    Args:
        account: The account's tag.
        root: The skills folder.
        local: The skill.
    """
    source = root / local.name
    same = _same_copies(account, local.name, local.digest)
    if not same or _tree(source) not in [_tree(files) for files in same]:
        _keep(
            account,
            local.name,
            local.digest,
            "mac",
            lambda folder: _copy_tree(source, folder),
            trusted=True,
            source="this_mac",
        )
    # The copy must be the version that the run read, or it would hide a newer change.
    _check_unchanged(root, local)


def _clear_leftovers() -> None:
    """Remove the work files that a stopped process left in the sync's own folder. The caller holds the run lock."""
    base = _base()
    # The settings write the state without the run lock.
    with _state_lock:
        for path in base.glob(".state-????????"):
            if path.is_file() and not path.is_symlink():
                path.unlink(missing_ok=True)
    # A copy gets its final name only when it is complete, so its original is still in place.
    for path in base.glob("copies/*/.new-????????"):
        # This refuses a link.
        shutil.rmtree(path, ignore_errors=True)


def _clear_stages(root: Path, account: str) -> None:
    """Remove the work folders of a run that did not end, for example after a crash.

    Args:
        root: The skills folder.
        account: The account's tag. A skill that such a run took out of the skills folder becomes a kept copy.
    """
    for stage in root.glob(f"{_STAGE_PREFIX}*"):
        try:
            for folder in (stage / "old").glob("[!.]*"):
                skill = _local_skill(folder)
                if skill is None or skill.refusal is not None:
                    raise _MovedError
                _keep_local(account, stage / "old", skill)
        except (_MovedError, OSError):
            logger.warning("Skill sync: a work folder still holds a skill")
            continue
        shutil.rmtree(stage, ignore_errors=True)


def _same_key(
    groups: Sequence[tuple[str, str, dict[str, LocalSkill], list[dict[str, str]]]], key: str
) -> list[LocalSkill]:
    """Find the skills of one name in the plugins.

    Args:
        groups: The answer of :func:`_plugin_skills`.
        key: The skill's name key.

    Returns:
        The skill of each plugin that has one.
    """
    return [skills[key] for _id, _name, skills, _servers in groups if key in skills]


def _sync(engine: Engine, username: str, state: Mapping[str, Any]) -> _Run | None:
    """Run one pass.

    Args:
        engine: The local database.
        username: The local user.
        state: The state at the start.

    Returns:
        The finished run, or ``None`` when the sync turned off.

    Raises:
        DomainError: When the link or the server fails.
        _RefusedError: When the skills folder is missing.
    """
    _clear_leftovers()
    account = _read_account(engine, username)
    if account.account != state["account"]:
        # The link answers for another account now, so it no longer proves whose copies these are.
        with _state_lock:
            if (_load(engine, username) or {}).get("key") == state["key"]:
                _write_json(_base() / "state.json", {})
        return None
    run = _Run(engine, username, state, account)
    pairs: dict[str, Any] = state["pairs"]
    if account.skills and not pairs and not os.path.lexists(run.root):
        run.root.mkdir(parents=True)
    folder = _folder_id(run.root)
    local = local_skills()
    choice = state["choice"]
    groups = _plugin_skills(choice)
    run.drop_outdated(
        [*(local or {}).items(), *(item for _id, _name, skills, _servers in groups for item in skills.items())]
    )
    # A folder that is gone or not readable is not "the user deleted every skill".
    if (local is None and (pairs or os.path.lexists(run.root))) or _folder_id(run.root) != folder:
        raise _RefusedError("folder")
    local = local or {}
    run.claim_sent({*local, *pairs})
    known = state.get("folder")
    lost = not _same_folder(known, folder) or _lost_all(pairs, local)
    if lost:
        # Another folder is in its place, for example an empty disk or the one that a restore made, or
        # something emptied it. That is no safe sign of a deletion, so both sides join as in a first sync.
        pairs = {}
    if lost or known != folder:
        with run.state() as current:
            current.update(folder=folder, pairs=pairs)
    _clear_stages(run.root, account.account)
    steps = []
    for key in sorted({*local, *account.skills, *pairs}):
        mine, theirs, pair = local.get(key), account.skills.get(key), pairs.get(key)
        if not _covers(choice, key):
            continue
        if _came_from_plugin(run.from_plugins.get(key), theirs):
            if mine is not None and mine.refusal != "other":
                run.skipped.append({"name": mine.name, "reason": "taken"})
            continue
        # Another Mac, or this one before the sync was off, sent the same files from the same plugin.
        if mine is None and pair is None and theirs and theirs.digest in {s.digest for s in _same_key(groups, key)}:
            continue
        if mine is not None and mine.refusal is not None:
            if mine.refusal != "other" or theirs or pair:
                run.skipped.append({"name": mine.name, "reason": mine.refusal})
            continue
        if theirs is not None and (key in _NOT_OURS or not is_skill_name(theirs.name)):
            run.skipped.append({"name": theirs.name, "reason": "refused"})
            continue
        action = decide(
            mine,
            theirs,
            pair,
            offset=account.offset,
            now=time.time(),
            deleted_at=account.deletions.get(pair["id"]) if pair else None,
        )
        if theirs is not None and not theirs.enabled:
            if mine is not None:
                run.skipped.append({"name": theirs.name, "reason": "web_off"})
            elif action == "pull":
                run.skipped.append({"name": theirs.name, "reason": "off"})
                continue
        steps.append((action, key, mine, theirs, pair))
    plans = _plan_plugins(groups, {*local, *pairs}, account.skills, run.from_plugins)
    equal = [(key, theirs) for action, key, _mine, theirs, _pair in steps if action in {"none", "pair"} and theirs]
    if equal:
        # One write for all of them: a write for each one makes a pass over many skills slow.
        with run.state() as current:
            for key, theirs in equal:
                run.set_pair(current, key, theirs.id, theirs.digest)
    # Deletions make room in the account for the additions.
    for step in sorted(
        (step for step in steps if step[0] not in {"none", "pair"}), key=lambda step: not step[0].startswith("delete")
    ):
        run.step(*step)
    for plan in plans:
        run.send_plugin(plan)
    return run


def sync_skills(engine: Engine, username: str, *, min_interval: float = 0.0) -> None:
    """Sync the skills with the linked account, if the user turned the sync on. Never raises.

    It works on the skills folder of Windows. With the engine in WSL, the chats and the Settings pages use the Linux
    folder, so the sync waits, and its switch stays as it is.

    Args:
        engine: The local database.
        username: The local user.
        min_interval: Do nothing when the last run started less than this many seconds ago.
    """
    global _last_run
    if not settings.local_mode or wsl_engine.is_on() or _load(engine, username) is None:
        return
    # A run that the user started waits for its turn; a repeated one does not.
    if not _run_lock.acquire(blocking=not min_interval):
        return
    try:
        state = _load(engine, username)
        if state is None or (min_interval and time.monotonic() - _last_run < min_interval):
            return
        _last_run = time.monotonic()
        report: dict[str, Any]
        try:
            run = _sync(engine, username, state)
            if run is None:
                return
            report = {
                "error": None,
                "synced_at": datetime.now(UTC).isoformat(),
                "waiting": run.waiting,
                "skipped": run.skipped,
                "plugins": run.plugins,
            }
        except _RefusedError as exc:
            report = {"error": str(exc)}
        except DomainError as exc:
            logger.warning("Skill sync stopped (%s)", exc.code)
            report = {"error": "offline" if exc.code == "hosted_link.unreachable" else "failed"}
        except _StoppedError:
            raise
        except Exception as exc:
            # The text of an unexpected error can hold a file's name or text.
            logger.error("Skill sync failed (%s)", type(exc).__name__)  # noqa: TRY400
            report = {"error": "failed"}
        with _state(engine, username, state["key"]) as current:
            current.update(report)
    except _StoppedError:
        logger.info("Skill sync turned off during a run")
    except Exception as exc:
        # For example the disk is full, so the state cannot hold the error.
        logger.error("Skill sync failed (%s)", type(exc).__name__)  # noqa: TRY400
    finally:
        _run_lock.release()


def preview(engine: Engine, username: str, kind: Kind | None = None, name: str | None = None) -> dict[str, Any]:
    """List what a switch sends, before the user turns it on.

    Args:
        engine: The local database.
        username: The local user.
        kind: What the switch covers. Without it, the answer covers all while the sync is off, and only the
            plugins that are on while it is on.
        name: The skill's folder name or the plugin's id, for a switch of one.

    Returns:
        ``send`` with each skill's ``name``, ``digest`` and ``secret``, and ``skipped`` with a ``reason``: both for the
        user's own skills that this switch adds. ``plugins`` has the same two lists for each plugin, and
        ``servers``: its web servers that can be in the account; the settings add them there.
    """
    account = _read_account(engine, username)
    state = _load(engine, username)
    before = state["choice"] if state else _chosen(None, "all", None, on=False)
    after = before if state and kind is None else _chosen(before, kind or "all", name, on=True)
    local = local_skills() or {}
    records = state["from_plugins"] if state else _kept_records(account.account)
    if kind is not None:
        records = _send_again(records, kind, name)
    agreed = state["agreed"]["mac"] if state else {}
    now = time.time()
    fresh = {key: skill for key, skill in local.items() if _covers(after, key) and not _covers(before, key)}
    taken = {key for key in fresh if _came_from_plugin(records.get(key), account.skills.get(key))}
    send = [
        {"name": _visible(skill.name), "digest": skill.digest, "secret": skill.secret}
        for key, skill in fresh.items()
        if skill.refusal is None
        and key not in taken
        and decide(skill, account.skills.get(key), None, offset=account.offset, now=now) == "push"
    ]
    own = {*local, *(state["pairs"] if state else {})}
    plans = _plan_plugins(_plugin_skills(after), own, account.skills, records)
    return {
        "send": send,
        "skipped": [
            {"name": _visible(skill.name), "reason": "taken" if key in taken else skill.refusal}
            for key, skill in fresh.items()
            if key in taken or skill.refusal not in {None, "other"}
        ],
        "plugins": [
            {
                "id": plan.id,
                "name": plan.name,
                "servers": plan.servers,
                "send": [
                    {"name": _visible(skill.name), "digest": skill.digest, "secret": skill.secret}
                    for skill in (plan.skills[key] for key in plan.send if agreed.get(key) != plan.skills[key].digest)
                ],
                "skipped": [
                    {"name": _visible(plan.skills[key].name), "reason": reason} for key, reason in plan.skipped.items()
                ],
            }
            for plan in plans
            if kind != "skill" and (kind != "plugin" or plan.id == name)
        ],
    }


def _kept_records(account: str, name: str = "from_plugins") -> dict[str, dict[str, Any]]:
    """Read which hosted skills came from a plugin before the sync was off.

    Args:
        account: The linked account.
        name: The field of the state, ``sending`` for the uploads without an answer.

    Returns:
        The records, or an empty map for another account.
    """
    try:
        state = json.loads((_base() / "state.json").read_text(encoding="utf-8"))
        records = state[name] if state["account"] == account else {}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {}
    return records if isinstance(records, dict) else {}


def _send_again(records: Mapping[str, dict[str, Any]], kind: Kind, name: str | None) -> dict[str, dict[str, Any]]:
    """Let a plugin that the user switches on send again what they deleted in the account.

    Args:
        records: The entries of ``from_plugins``.
        kind: What the switch covers.
        name: The plugin's id, for a switch of one.

    Returns:
        The records, with a mark on each one of a plugin that the switch covers.
    """
    return {
        key: {**record, "again": True} if kind != "skill" and (kind != "plugin" or record["plugin"] == name) else record
        for key, record in records.items()
    }


def turn_on(engine: Engine, username: str, approved: Sequence[Mapping[str, str]] = ()) -> None:
    """Turn the sync on for the linked account, or approve versions that wait while it is on.

    Args:
        engine: The local database.
        username: The local user.
        approved: The rows of ``waiting`` in :func:`status` that the user agreed to. Another row does not count.

    Raises:
        DomainError: When the Mac has no link, or the server cannot be reached. 409 for an approval while the
            sync is off, because an approval must not turn it on.
    """
    with _state_lock:
        state = _load(engine, username)
        if state is not None:
            for row in approved:
                for waiting in state["waiting"]:
                    shown = (_visible(waiting["name"]), waiting["digest"], waiting["side"])
                    if (row["name"], row["digest"], row["side"]) == shown:
                        state["agreed"][waiting["side"]][_name_key(waiting["name"])] = waiting["digest"]
            _write_json(_base() / "state.json", state)
            return
    if approved:
        raise DomainError("agent.skill.sync_off", status=409)
    switch(engine, username, "all", None, on=True)


def switch(
    engine: Engine,
    username: str,
    kind: Kind,
    name: str | None,
    *,
    on: bool,
    approved: Sequence[Mapping[str, str]] = (),
) -> None:
    """Switch all skills, all plugins, one skill or one plugin. The skills of both sides stay.

    Args:
        engine: The local database.
        username: The local user.
        kind: What the switch covers.
        name: The skill's folder name or the plugin's id, for a switch of one.
        on: The new position.
        approved: The plugin skills in the answer of :func:`preview` that the user agreed to send. A row counts only
            for the same files. One that seems to hold a secret needs its own approval through :func:`turn_on`.

    Raises:
        DomainError: When the sync is off and the Mac has no link, or the server cannot be reached.
    """
    state = _load(engine, username)
    if state is None and not on:
        return
    link = None if state else _linked_account(engine, username)
    agreed = {(row["name"], row["digest"]) for row in approved if row["side"] == "mac"}
    choice = _chosen(state["choice"] if state else None, kind, name, on=on)
    shown = (
        skill
        for _id, _name, skills, _servers in (_plugin_skills(choice) if agreed else [])
        for skill in skills.values()
    )
    consent = {
        _name_key(skill.name): skill.digest
        for skill in shown
        if not skill.secret and (_visible(skill.name), skill.digest) in agreed
    }
    with _state_lock:
        current: dict[str, Any] | None = _load(engine, username)
        if current is None:
            if link is None:
                # Another window turned the sync off in this moment.
                return
            account, stamp = link
            current = {
                "account": account.account,
                "link": stamp,
                "root": str(skills_root()),
                "pairs": {},
                "agreed": {"mac": {}, "web": {}},
                "sent": {},
                "from_plugins": _kept_records(account.account),
                "error": None,
                "synced_at": None,
                "waiting": [],
                "skipped": [],
                "plugins": {},
                "sending": _kept_records(account.account, "sending"),
                "choice": None,
            }
        current["choice"] = _chosen(current["choice"], kind, name, on=on)
        # A skill that the user took out is not a deletion on any side, also when no run comes before it is on again.
        # The record of what this Mac sent stays true.
        for key in [key for key in current["pairs"] if not _covers(current["choice"], key)]:
            for records in (current["pairs"], *current["agreed"].values()):
                records.pop(key, None)
        if on:
            current["from_plugins"] = _send_again(current["from_plugins"], kind, name)
        if not (current["choice"]["all"] or current["choice"]["all_plugins"]) and not any(
            (*current["choice"]["skills"].values(), *current["choice"]["plugins"].values())
        ):
            turn_off(engine, username)
            return
        # A new key stops a run that started with the old choice.
        current["key"] = uuid4().hex
        current["agreed"]["mac"].update(consent)
        _write_json(_base() / "state.json", current)


def turn_off(engine: Engine, username: str) -> None:
    """Turn the sync of a user off. The skills of both sides and the kept copies stay.

    Args:
        engine: The local database.
        username: The local user. The sync of another user of this Mac goes on.
    """
    if not settings.local_state_dir:
        return
    with _state_lock:
        last = _last_link()
        if last is not None and last[0] == _link_stamp(engine, username):
            # The hosted skills that came from a plugin must not come back as the user's own after a new start.
            kept = {name: rows for name in ("from_plugins", "sending") if (rows := _kept_records(last[1], name))}
            _write_json(_base() / "state.json", {"link": last[0], "account": last[1], **kept})


def _held_digest(local: Mapping[str, LocalSkill], name: Any) -> str | None:
    """Tell what a version would replace on this Mac.

    Args:
        local: The skills on the Mac.
        name: The skill's name.

    Returns:
        The digest of the files on this Mac, an empty text without the skill, or ``None`` when an entry is in the way.
    """
    held = local.get(_name_key(str(name)))
    return "" if held is None else held.digest if held.refusal is None else None


def status(engine: Engine, username: str) -> dict[str, Any]:
    """Describe the sync for the settings.

    Args:
        engine: The local database.
        username: The local user.

    Returns:
        The switch and the kept copies of the linked account, and while the sync is on the last sync and the skills
        that wait or cannot sync, the ``choice`` of :func:`_chosen`, and in ``plugins`` how many skills of each plugin
        the last sync found and brought. While it is off, ``copies_hidden`` says that this Mac holds copies, but that no
        link proves whose they are. A version that needs an approval has its ``source`` and, in ``replaces``, the
        answer of :func:`_held_digest` at this moment. Each name is in the form of :func:`_visible`.
    """
    state = _load(engine, username)
    account = state["account"] if state else _copies_owner(engine, username)
    shown = ("synced_at", "error", "waiting", "skipped", "choice", "plugins")
    fields = {name: state[name] for name in shown} if state else {}
    copies = [
        {
            **{name: copy.get(name) for name in ("id", "name", "side", "digest", "kept_at")},
            "trusted": copy.get("trusted") is True,
            "source": copy.get("source", "unknown"),
        }
        for copy in (_copies(account) if account else [])
    ]
    waiting, skipped = fields.get("waiting", []), fields.get("skipped", [])
    foreign = [row for row in waiting if row["side"] == "web"] + [row for row in copies if not row["trusted"]]
    # Only these rows need the folder, and most states have none.
    local = (local_skills() or {}) if foreign else {}
    for row in foreign:
        row["replaces"] = _held_digest(local, row["name"])
    for row in (*waiting, *skipped, *copies):
        row["name"] = _visible(str(row["name"]))
    if state is None:
        return {"on": False, "copies": copies, "copies_hidden": account is None and _holds_copies()}
    return {"on": True, "syncing": _run_lock.locked(), "copies": copies, **fields}


def _hides(char: str) -> bool:
    """Say if a character has no shape of its own, or changes the order of others.

    Args:
        char: One character.

    Returns:
        True for a character that the user cannot see.
    """
    return unicodedata.category(char) in _HIDDEN_CATEGORIES or _BLANK.match(char) is not None


def _show(match: re.Match[str]) -> str:
    """Show one match of ``_SPECIAL``.

    Args:
        match: A character outside of plain ASCII, or a run of joiners.

    Returns:
        The match when the user can see it or its effect, or each character as ``\\u{...}``.
    """
    found, start, end = match[0], match.start(), match.end()
    # Only the neighbors. A slice up to them would copy the text for each match.
    before, after = match.string[max(start - 1, 0) : start], match.string[end : end + 1]
    if found[0] in _JOINERS:
        plain = len(found) == 1 and before != "" and not before.isspace() and not _hides(before)
        # An emoji such as the heart on fire needs both, between two pictures.
        emoji = found == "\ufe0f\u200d" and all(char and unicodedata.category(char) == "So" for char in (before, after))
        if plain or emoji:
            return found
    elif not _hides(found):
        return found
    return "".join(f"\\u{{{ord(char):x}}}" for char in found)


def _visible(text: str) -> str:
    """Show the characters that hide or reorder text, because another device wrote it.

    Args:
        text: A file's text or path.

    Returns:
        The text, with each such character as ``\\u{...}``.
    """
    return _SPECIAL.sub(_show, text.replace("\r\n", "\n"))


def _shown_text(data: bytes, left: int = _SHOWN_TOTAL) -> tuple[str | None, bool]:
    """Return the text of a file for the user.

    Args:
        data: The file.
        left: How many characters the answer may still hold.

    Returns:
        The text, or ``None`` for binary data or when nothing fits, and if the text is cut. A shell runs a
        script that holds a wrong byte, so such a file still shows its text, with the byte as ``\\x..``.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        plain = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", data.decode("utf-8", errors="ignore"))
        if not data.startswith(b"#!") and len(plain.encode()) * 2 <= len(data):
            return None, False
        text = data.decode("utf-8", errors="backslashreplace")
    part = text[: min(_SHOWN_MAX, left)]
    shown = _visible(part)
    cut = len(part) < len(text) or len(shown) > left
    return shown[:left] or (None if cut else ""), cut


def version_files(engine: Engine, username: str, version_id: str, digest: str) -> dict[str, Any]:
    """Compare a version that needs an approval with this Mac, without a change on any side.

    Args:
        engine: The local database.
        username: The local user.
        version_id: The ``id`` of a version of the web in ``waiting``, or of a kept copy.
        digest: The digest that the user would approve. The answer is always about these exact files.

    Returns:
        ``replaces`` as in :func:`status`, and ``files`` with each file that is added, changed or removed: its
        ``path``, its ``change``, its ``text``, ``cut`` when that is not the whole text, and ``runs`` when the file can
        run on this Mac. After the limit of the whole answer a file has no text, but it stays in the list.

    Raises:
        DomainError: 404 without the version. 409 when the sync is off, or the files are no longer these.
    """
    state = _load(engine, username)
    account = state["account"] if state else _copies_owner(engine, username)
    waiting = next(
        (row for row in (state["waiting"] if state else ()) if (row.get("id"), row["digest"]) == (version_id, digest)),
        None,
    )
    copies = _copies(account) if account else []
    version = waiting or next(
        (copy for copy in copies if (copy["id"], copy.get("digest")) == (version_id, digest)), None
    )
    if version is None or account is None:
        # A version of the web is only known while the sync is on.
        raise (
            DomainError("agent.skill.not_found", status=404)
            if state
            else DomainError("agent.skill.sync_off", status=409)
        )
    runs: frozenset[str] = frozenset()
    try:
        if state and waiting:
            run = _Run(engine, username, state, _Account(state["account"], {}, {}, 0.0))
            files = run.download(HostedSkill(version_id, version["name"], digest, 0.0, enabled=True, writer=None))
        else:
            listed = _walk(_copies_folder(account) / version_id / "files")[0]
            files, runs = _read(listed), _executable(listed)
            if _checked(version["name"], files).digest != digest:
                raise _MovedError
        held = (local_skills() or {}).get(_name_key(version["name"]))
        readable = held is not None and held.refusal is None
        listed = _walk(skills_root() / held.name)[0] if held is not None and readable else []
        old = {_composed(path): data for path, data in _read(listed)}
        runs |= _executable(listed)
    except _StoppedError as exc:
        raise DomainError("agent.skill.sync_off", status=409) from exc
    except (_MovedError, _RefusedError, OSError) as exc:
        raise DomainError("agent.skill.changed", status=409) from exc
    new = {_composed(path): data for path, data in files}
    # The same rule as for the files that the sync writes.
    runs |= {path for path, data in new.items() if data.startswith(b"#!")}
    changed = {path: data for path, data in new.items() if old.get(path) != data}
    shown: dict[str, tuple[str | None, bool]] = {}
    left = _SHOWN_TOTAL
    # Big data must not use the limit up before the instructions and the programs.
    for path in sorted(changed, key=lambda path: (path != SKILL_FILE, path not in runs, len(changed[path]), path)):
        shown[path] = _shown_text(changed[path], left)
        left -= len(shown[path][0] or "")
    rows = []
    for path in sorted({*changed, *(old.keys() - new.keys())}):
        data = changed.get(path)
        text, cut = shown.get(path, (None, False))
        rows.append(
            {
                "path": _visible(path),
                "change": "removed" if data is None else "changed" if path in old else "added",
                "text": text,
                "cut": cut,
                "runs": data is not None and path in runs,
            }
        )
    return {"replaces": "" if held is None else held.digest if readable else None, "files": rows}


def restore(engine: Engine, username: str, copy_id: str, approved: str | None = None) -> None:
    """Put a kept copy back into the skills folder. The version that it replaces becomes a copy.

    Args:
        engine: The local database.
        username: The local user.
        copy_id: The copy's id.
        approved: The digest of the files that the user agreed to add to this Mac. Only a copy of a version that
            came from another device needs it.

    Raises:
        DomainError: 404 without the copy. 409 without the approval, or when the folder changed or cannot be
            replaced.
    """
    root = skills_root()
    with _run_lock:
        state = _load(engine, username)
        account = state["account"] if state else _copies_owner(engine, username)
        copy = next((copy for copy in (_copies(account) if account else []) if copy["id"] == copy_id), None)
        if account is None or copy is None:
            raise DomainError("agent.skill.not_found", status=404)
        key = _name_key(copy["name"])

        def pairs() -> AbstractContextManager[dict[str, Any]]:
            """Open the state for a change.

            Returns:
                The state, or an empty one that nobody keeps while the sync is off.
            """
            return _state(engine, username, state["key"]) if state else nullcontext({"pairs": {}})

        try:
            _clear_leftovers()
            _clear_stages(root, account)
            listed = _walk(_copies_folder(account) / copy_id / "files")[0]
            files = _read(listed)
            if copy.get("trusted") is not True and approved != _checked(copy["name"], files).digest:
                raise _MovedError
            held = local_skills() or {}
            local = held.get(key)
            if local is not None:
                if local.refusal is not None:
                    raise DomainError("agent.skill.folder_blocked", status=409, name=_visible(local.name))
                _keep_local(account, root, local)
            # Without the pair, a stop between the two renames does not read as a deletion.
            with pairs() as current:
                # The restored skill must not make the loss of all skills look like single deletions.
                if _lost_all(current["pairs"], held):
                    current["pairs"].clear()
                pair = current["pairs"].pop(key, None)
            try:
                with pairs() as current:
                    _place(account, root, copy["name"], files, local, keep=True, executable=_executable(listed))
                    # With the pair, the restored files are the Mac's change, and no clock decides.
                    if pair is not None and pair["digest"] != copy.get("digest"):
                        current["pairs"][key] = pair
            except (_MovedError, _RefusedError, OSError):
                # Nothing changed on this Mac, so the pair still says what the account did.
                if pair is not None and (local is None or os.path.lexists(root / local.name)):
                    with pairs() as current:
                        current["pairs"][key] = pair
                raise
        except (_MovedError, _StoppedError, _RefusedError, OSError) as exc:
            raise DomainError("agent.skill.changed", status=409) from exc


class SkillsSyncTimer:
    """Background thread that syncs the skills every minute while the Mac app runs."""

    def __init__(self, engine: Engine) -> None:
        """Bind the timer.

        Args:
            engine: The local database.
        """
        self._engine = engine
        # The form of ``POST /auth/local-login``, which makes this account.
        self._username = settings.local_user_email.strip().lower()
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, name="skills-sync", daemon=True)

    def start(self) -> None:
        """Start the thread."""
        self._thread.start()

    def stop(self) -> None:
        """Stop the thread. A run that a stop cuts continues at the next start."""
        self._stop_event.set()
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        """Sync until stopped."""
        while not self._stop_event.wait(SYNC_INTERVAL_SECONDS):
            sync_skills(self._engine, self._username, min_interval=SYNC_INTERVAL_SECONDS / 2)
