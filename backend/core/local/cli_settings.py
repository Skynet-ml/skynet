"""Keep the user's settings for each CLI of the Mac app, and check them before they are saved.

Ported in part from T3 Code (MIT, T3 Tools Inc.): T3 keeps a program path, environment variables
and a few vendor fields for each provider. Skynet keeps them in
``<local_state_dir>/chat-providers/settings.json``, and a secret field in the Keychain.

This is a leaf module: every CLI builder reads it, so it imports none of them.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..config import settings
from .keychain import SecretStore, secret_name

SETTINGS_FILE = "settings.json"
VALUE_MAX_LENGTH = 8192
ENV_MAX_COUNT = 64

# Claude Code's own limits for its auto-compact window, as T3 checks them.
AUTO_COMPACT_MIN = 100_000
AUTO_COMPACT_MAX = 1_000_000
# What Claude Code uses with no value, on its models with a 1M window. Older models use 200K.
AUTO_COMPACT_DEFAULT = 400_000

# The binary that each built-in CLI runs; ``find_cli`` looks up a saved program path by it.
PROGRAM_IDS = {
    "claude": "claude-code",
    "codex": "codex-cli",
    "agy": "antigravity",
    "copilot": "copilot",
    "opencode": "opencode",
    "kiro-cli": "kiro",
    "pi": "pi",
    "muse": "muse",
    "fx": "fx",
}

# The variable that names each vendor's own folder; the ``configFolder`` field sets it.
FOLDER_IDS = {"CLAUDE_CONFIG_DIR": "claude-code", "CODEX_HOME": "codex-cli"}

ANTIGRAVITY_SIGN_INS = ("oauth-personal", "oauth-business", "gemini-api-key", "agent-platform")

# Field kinds: ``toggle`` bool, ``number`` int, ``text`` str, ``path`` str, ``paths`` list[str],
# ``flags`` str as typed, ``choice`` one of ``options``, ``secret`` str kept in the Keychain.
# ``group: sign_in`` fields belong to the sign-in part of the tab, never to its settings.
FIELDS: dict[str, tuple[dict[str, Any], ...]] = {
    "claude-code": (
        {"key": "chrome", "kind": "toggle"},
        {
            "key": "autoCompactTokens",
            "kind": "number",
            "min": AUTO_COMPACT_MIN,
            "max": AUTO_COMPACT_MAX,
            "default": AUTO_COMPACT_DEFAULT,
        },
        {"key": "extraFolders", "kind": "paths"},
        {"key": "configFolder", "kind": "path"},
        {"key": "launchFlags", "kind": "flags"},
    ),
    "codex-cli": ({"key": "configFolder", "kind": "path"}, {"key": "launchFlags", "kind": "flags"}),
    "antigravity": (
        {"key": "signInType", "kind": "choice", "options": ANTIGRAVITY_SIGN_INS, "group": "sign_in"},
        {"key": "apiKey", "kind": "secret", "group": "sign_in"},
        {"key": "gcpProject", "kind": "text", "group": "sign_in"},
        {"key": "gcpLocation", "kind": "text", "group": "sign_in"},
    ),
    "opencode": ({"key": "serverUrl", "kind": "text"}, {"key": "serverPassword", "kind": "secret"}),
    "pi": ({"key": "launchFlags", "kind": "flags"},),
}
ACP_FIELDS: tuple[dict[str, Any], ...] = ({"key": "signInMethod", "kind": "text", "group": "sign_in"},)

_ENV_NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,127}")
# A key or token is a sign-in, so the user gives it in the CLI's own sign-in flow.
_CREDENTIAL_NAME = re.compile(
    r"API_?KEY|AUTH_?TOKEN|AUTH_?CONTENT|ACCESS_?TOKEN|OAUTH|BEARER|SECRET|PASSWORD|PASSWD|CREDENTIAL|CUSTOM_HEADERS|(^|_)(TOKEN|KEY|PAT)$"
)
_RESERVED_NAMES = frozenset(
    {
        "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "ZDOTDIR", "BASH_ENV", "ENV", "NODE_OPTIONS",
        "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "REMOTE_DB_URL", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
        "GEMINI_HOME", "GEMINI_DIR",
    }
)  # fmt: skip
_RESERVED_PREFIXES = ("APP_", "SKYNET_", "DYLD_", "LD_")

# Skynet sets these itself: they hold the wire format, the chat's session, its model and its permissions.
_CLAUDE_BLOCKED = frozenset(
    {
        "-p", "--print", "--input-format", "--output-format", "--verbose", "--include-partial-messages",
        "--permission-prompt-tool", "--sdk-url", "--await-claim", "--replay-user-messages", "-r", "--resume",
        "-c", "--continue", "--session-id", "--fork-session", "--resume-session-at", "--no-session-persistence",
        "--model", "--fallback-model", "--effort", "--thinking", "--max-thinking-tokens", "--permission-mode",
        "--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--settings", "--mcp-config",
        "--strict-mcp-config", "--allowedTools", "--allowed-tools", "--disallowedTools", "--disallowed-tools",
        "--tools", "--system-prompt", "--system-prompt-file", "--append-system-prompt",
        "--append-system-prompt-file", "--bare", "--chrome", "--no-chrome", "--add-dir", "-h", "--help", "-v",
        "--version",
    }
)  # fmt: skip
_CODEX_ALLOWED = frozenset({"-c", "--config", "--enable", "--disable", "--strict-config"})
_PI_BLOCKED = frozenset(
    {
        "-p", "--print", "--mode", "--session", "--session-id", "--session-dir", "--no-session", "--fork", "-c",
        "--continue", "-r", "--resume", "--provider", "--model", "--models", "--thinking", "--api-key", "-e",
        "--extension", "--export", "-h", "--help", "-v", "--version",
    }
)  # fmt: skip

# The routes save on worker threads, so two saves can overlap; each one rewrites the whole file.
_write_lock = threading.Lock()


class CliSettingsError(ValueError):
    """A setting that Skynet refuses, with a code that the screen turns into words."""

    def __init__(self, code: str, name: str = "") -> None:
        """Keep the code and the setting.

        Args:
            code: The reason: ``env_name``, ``env_credential``, ``env_reserved``, ``env_value``,
                ``env_count``, ``program``, ``folder``, ``number``, ``flags``, ``flag_blocked``,
                ``url``, ``choice``, ``value`` or ``field``; ``file`` when the saved settings do not read.
            name: The variable, flag or field, or the settings file.
        """
        super().__init__(f"{code}: {name}" if name else code)
        self.code = code
        self.name = name


@dataclass(frozen=True)
class CliSettings:
    """One CLI's saved settings.

    Attributes:
        program: The program that runs in place of the CLI that Skynet finds.
        env: The extra environment variables.
        values: The vendor fields by key, without the secret ones.
    """

    program: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    values: Mapping[str, Any] = field(default_factory=dict)


def fields_for(provider_id: str) -> tuple[dict[str, Any], ...]:
    """Return the vendor fields that a CLI has.

    Args:
        provider_id: The provider.

    Returns:
        The field descriptions, empty for a CLI with only the shared settings.
    """
    return ACP_FIELDS if provider_id.startswith("acp:") else FIELDS.get(provider_id, ())


def _path() -> Path | None:
    """Return the settings file.

    Returns:
        The file, or ``None`` outside the Mac app.
    """
    return Path(settings.local_state_dir) / "chat-providers" / SETTINGS_FILE if settings.local_state_dir else None


def _load() -> dict[str, dict[str, Any]]:
    """Read every CLI's saved settings; a missing or broken file reads as none.

    Returns:
        The raw entries by provider id.
    """
    path = _path()
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("providers") if isinstance(data, dict) else None
    return {str(k): v for k, v in entries.items() if isinstance(v, dict)} if isinstance(entries, dict) else {}


def _load_to_change() -> dict[str, dict[str, Any]]:
    """Read every CLI's saved settings for a write, which replaces the whole file.

    Returns:
        The raw entries by provider id; empty only when there is no file.

    Raises:
        CliSettingsError: When the file does not read as a whole, so a write would lose settings.
    """
    path = _path()
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise CliSettingsError("file", str(path)) from exc
    entries = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not all(isinstance(entry, dict) for entry in entries.values()):
        raise CliSettingsError("file", str(path))
    return entries


def _save(entries: dict[str, dict[str, Any]]) -> None:
    """Write the settings through a temporary file, so a crash never leaves half a file.

    Args:
        entries: The raw entries by provider id.
    """
    path = _path()
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"providers": entries}))
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def settings_for(provider_id: str) -> CliSettings:
    """Return one CLI's saved settings.

    Every value passes the save checks again, because another program can edit the file. A value
    that fails is left out, so it never reaches a CLI.

    Args:
        provider_id: The provider.

    Returns:
        The settings; empty when the user saved none.
    """
    entry = _load().get(provider_id)
    if entry is None:
        return CliSettings()
    env: dict[str, str] = {}
    raw_env = entry.get("env")
    for name, value in (raw_env if isinstance(raw_env, dict) else {}).items():
        try:
            env[name] = _check_env(name, value)
        except CliSettingsError:
            continue
    values: dict[str, Any] = {}
    raw_values = entry.get("values")
    for spec in fields_for(provider_id):
        value = raw_values.get(spec["key"]) if isinstance(raw_values, dict) else None
        if value is None or spec["kind"] == "secret":
            continue
        try:
            values[spec["key"]] = _check_value(provider_id, spec, value)
        except CliSettingsError:
            continue
    program = entry.get("program")
    return CliSettings(program=program if isinstance(program, str) and program else None, env=env, values=values)


def user_env(provider_id: str) -> dict[str, str]:
    """Return the environment variables that the user set for one CLI.

    A builder merges them first and its own variables after, so the user's never replace
    what Skynet needs to run the CLI.

    Args:
        provider_id: The provider.

    Returns:
        The variables by name.
    """
    return dict(settings_for(provider_id).env)


def value_for(provider_id: str, key: str) -> Any:
    """Return one saved vendor field.

    Args:
        provider_id: The provider.
        key: The field's key.

    Returns:
        The value, or ``None`` when the user did not set it.
    """
    return settings_for(provider_id).values.get(key)


def launch_flags(provider_id: str) -> list[str]:
    """Return the user's launch flags as arguments.

    Args:
        provider_id: The provider.

    Returns:
        The arguments; empty when the user set none.
    """
    return shlex.split(value_for(provider_id, "launchFlags") or "")


def program_for(binary: str) -> str | None:
    """Return the program that the user chose for a built-in CLI.

    Args:
        binary: The CLI's usual binary name, such as ``claude``.

    Returns:
        The program's path, or ``None`` when there is none or it no longer runs.
    """
    provider_id = PROGRAM_IDS.get(binary)
    return own_program(provider_id) if provider_id else None


def own_program(provider_id: str) -> str | None:
    """Return the program that the user chose for one CLI, also for an ACP registry agent.

    Args:
        provider_id: The provider.

    Returns:
        The program's path, or ``None`` when there is none or it no longer runs.
    """
    program = settings_for(provider_id).program
    return program if program and _runs(Path(program)) else None


def _runs(program: Path) -> bool:
    """Tell whether a path is a program that this user can run.

    Args:
        program: The path.

    Returns:
        Whether it is absolute, a file and executable.
    """
    return program.is_absolute() and program.is_file() and os.access(program, os.X_OK)


def _expand(text: str) -> Path:
    """Expand ``~`` in a path that the user typed.

    Args:
        text: The path.

    Returns:
        The path; unchanged when it names a user that does not exist.
    """
    path = Path(text.strip())
    try:
        return path.expanduser()
    except RuntimeError:
        return path


def folder_for(variable: str) -> str | None:
    """Return the vendor folder that the user chose.

    Args:
        variable: The vendor's folder variable, such as ``CODEX_HOME``.

    Returns:
        The folder, or ``None`` when the user set none.
    """
    provider_id = FOLDER_IDS.get(variable)
    return value_for(provider_id, "configFolder") if provider_id else None


def _account(provider_id: str, key: str) -> str:
    """Return the Keychain account of one secret field.

    Args:
        provider_id: The provider.
        key: The field's key.

    Returns:
        The account name.
    """
    return secret_name(f"{provider_id}|{key}", prefix="CLI_SETTING")


def secret_for(provider_id: str, key: str) -> str | None:
    """Read one secret field. Never return it to the screen or a log.

    Args:
        provider_id: The provider.
        key: The field's key.

    Returns:
        The secret, or ``None`` when the user saved none.
    """
    if not settings.local_state_dir or not has_secret(provider_id, key):
        return None
    return SecretStore(settings.local_state_dir).load(_account(provider_id, key))


def has_secret(provider_id: str, key: str) -> bool:
    """Tell whether a secret field is saved, without a Keychain read.

    Args:
        provider_id: The provider.
        key: The field's key.

    Returns:
        Whether it is saved.
    """
    names = _load().get(provider_id, {}).get("secrets")
    return isinstance(names, list) and key in names


def _check_env(name: Any, value: Any) -> str:
    """Check one environment variable.

    Args:
        name: The variable's name.
        value: The variable's value.

    Returns:
        The value.

    Raises:
        CliSettingsError: When Skynet refuses the name or the value.
    """
    if not isinstance(name, str) or not _ENV_NAME.fullmatch(name):
        raise CliSettingsError("env_name", str(name)[:128])
    upper = name.upper()
    if upper in _RESERVED_NAMES or upper.startswith(_RESERVED_PREFIXES):
        raise CliSettingsError("env_reserved", name)
    if _CREDENTIAL_NAME.search(upper):
        raise CliSettingsError("env_credential", name)
    if not isinstance(value, str) or len(value) > VALUE_MAX_LENGTH or "\0" in value:
        raise CliSettingsError("env_value", name)
    return value


def _check_flags(provider_id: str, text: str) -> str:
    """Check the launch flags of one CLI.

    Args:
        provider_id: The provider.
        text: The flags as the user typed them.

    Returns:
        The trimmed text.

    Raises:
        CliSettingsError: When the text does not parse, or has a flag that Skynet sets itself.
    """
    try:
        words = shlex.split(text)
    except ValueError as exc:
        raise CliSettingsError("flags", "launchFlags") from exc
    if words and not words[0].startswith("-"):
        raise CliSettingsError("flags", words[0][:128])
    for word in words:
        if word == "--":
            raise CliSettingsError("flag_blocked", word)
        if not word.startswith("-"):
            continue
        flag = word.split("=", 1)[0]
        # A short flag can carry its value in the same word, as in ``-cmodel=x``.
        short = flag[:2] if not flag.startswith("--") else flag
        if provider_id == "codex-cli":
            refused = flag not in _CODEX_ALLOWED and short not in _CODEX_ALLOWED
        else:
            blocked = _CLAUDE_BLOCKED if provider_id == "claude-code" else _PI_BLOCKED
            refused = flag in blocked or short in blocked
        if refused:
            raise CliSettingsError("flag_blocked", flag[:128])
    return text.strip()


def _check_value(provider_id: str, spec: Mapping[str, Any], value: Any) -> Any:
    """Check one vendor field.

    Args:
        provider_id: The provider.
        spec: The field's description.
        value: The new value.

    Returns:
        The value to save.

    Raises:
        CliSettingsError: When Skynet refuses the value.
    """
    key, kind = spec["key"], spec["kind"]
    if kind == "toggle":
        if not isinstance(value, bool):
            raise CliSettingsError("value", key)
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, int) or not spec["min"] <= value <= spec["max"]:
            raise CliSettingsError("number", key)
        return value
    if kind == "paths":
        if not isinstance(value, list):
            raise CliSettingsError("folder", key)
        return [_check_folder(item, key) for item in value]
    if not isinstance(value, str) or len(value) > VALUE_MAX_LENGTH or not value.isprintable():
        raise CliSettingsError("value", key)
    text = value.strip()
    if kind == "path":
        return _check_folder(text, key)
    if kind == "choice" and text not in spec["options"]:
        raise CliSettingsError("choice", key)
    if kind == "flags":
        return _check_flags(provider_id, text)
    if key == "serverUrl":
        try:
            parts = urlsplit(text)
            # ``urlsplit`` checks the port only on a read, and httpx refuses more hosts than it does.
            _ = parts.port, httpx.URL(text)
        except (ValueError, httpx.InvalidURL) as exc:
            raise CliSettingsError("url", key) from exc
        # A URL can carry a password, and this field is not kept in the Keychain.
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            raise CliSettingsError("url", key)
    return text


def _check_folder(value: Any, key: str) -> str:
    """Check that a folder is absolute.

    Args:
        value: The folder; ``~`` means the user's home.
        key: The field's key.

    Returns:
        The absolute folder.

    Raises:
        CliSettingsError: When it is not an absolute path.
    """
    folder = _expand(value) if isinstance(value, str) else Path()
    if not folder.is_absolute() or not str(folder).isprintable():
        raise CliSettingsError("folder", key)
    return str(folder)


def save_settings(provider_id: str, changes: Mapping[str, Any]) -> CliSettings:
    """Save the settings that changed, and keep the others.

    Args:
        provider_id: The provider.
        changes: ``program`` (text, or ``None`` to clear), ``env`` (the whole new set by name) and
            ``values`` (changed fields by key; ``None`` or blank text clears one).

    Returns:
        The settings after the write.

    Raises:
        CliSettingsError: When Skynet refuses one of them, or cannot read the file; then nothing is saved.
    """
    specs = {spec["key"]: spec for spec in fields_for(provider_id)}
    env: dict[str, str] | None = None
    if changes.get("env") is not None:
        if len(changes["env"]) > ENV_MAX_COUNT:
            raise CliSettingsError("env_count")
        env = {name: _check_env(name, value) for name, value in changes["env"].items()}
    program: str | None = None
    if changes.get("program"):
        program = str(_expand(str(changes["program"])))
        if not _runs(Path(program)):
            raise CliSettingsError("program", program[:256])
    checked: dict[str, Any] = {}
    for key, value in (changes.get("values") or {}).items():
        spec = specs.get(key)
        if spec is None:
            raise CliSettingsError("field", str(key)[:128])
        cleared = value is None or value == [] or (isinstance(value, str) and not value.strip())
        checked[key] = None if cleared else _check_value(provider_id, spec, value)
    with _write_lock:
        entries = _load_to_change()
        old = entries.get(provider_id, {})
        values = dict(old["values"]) if isinstance(old.get("values"), dict) else {}
        secrets = set(old["secrets"]) if isinstance(old.get("secrets"), list) else set()
        for key, value in checked.items():
            if specs[key]["kind"] == "secret":
                store = SecretStore(settings.local_state_dir)
                if value is None:
                    store.delete(_account(provider_id, key))
                    secrets.discard(key)
                else:
                    store.save(_account(provider_id, key), value)
                    secrets.add(key)
            elif value is None:
                values.pop(key, None)
            else:
                values[key] = value
        entries[provider_id] = {
            "program": program if "program" in changes else old.get("program"),
            "env": env if env is not None else old.get("env") or {},
            "values": values,
            "secrets": sorted(secrets),
        }
        _save(entries)
    return settings_for(provider_id)


def forget(provider_id: str) -> None:
    """Remove one CLI's settings and its secrets.

    Args:
        provider_id: The provider.

    Raises:
        CliSettingsError: When Skynet cannot read the file; then nothing is removed.
    """
    with _write_lock:
        entries = _load_to_change()
        entry = entries.pop(provider_id, None)
        if entry is None:
            return
        for key in entry.get("secrets") or []:
            SecretStore(settings.local_state_dir).delete(_account(provider_id, str(key)))
        _save(entries)
