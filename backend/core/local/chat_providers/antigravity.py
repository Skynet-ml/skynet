"""Run a Mac app chat on the Antigravity CLI (``agy acp``), as T3 Code does.

Ported from T3 Code ``apps/server/src/provider/antigravity/``:
``antigravityAuthSupport.ts`` (``buildAntigravityAcpSpawnInput``,
``antigravityEnvironment``, ``linkAntigravityUserConfig``) and
``AntigravityAcpSupport.ts`` (``antigravitySessionMeta``,
``antigravityPermissionMode``, ``antigravityPermissionDisposition``,
``isAntigravityT3McpRequest``, ``antigravitySteersWithPrompt``,
``buildAntigravityPrompt``) and ``AntigravityProtocol.ts`` (the
``update_steps`` plan, subagent titles, ``interaction_`` questions and the
Allow Always security warning).

agy runs with a private ``--gemini-dir`` profile so that the chat does not
change the user's own agy settings; the profile links the user's rules and
instructions from ``~/.gemini`` and names the user's skill folders in its own
``config/skills.json``. The profile also holds the chat's
own sign-in: ``AGY_ACP_FORCE_FILE_STORAGE`` makes agy keep it in a file there,
not in the user's keyring. T3 sets ``SSH_CONNECTION`` for that; Skynet does not.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from core.async_tasks import log_failure
from core.config import settings
from core.local import cli_settings, tool_images
from core.local.chat_providers import antigravity_sign_in, kept_clis
from core.local.chat_providers.acp import (
    _ELICITATION_METHODS,
    _EOF,
    AUTH_REQUIRED,
    AcpChatProvider,
    AcpError,
    AcpProviderFactory,
    Disposition,
    InputForm,
    _tool_output,
    acp_disposition,
    attachment_text,
    clip_output,
    plan_status,
    prompt_usage,
)
from core.local.chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
    Attachment,
    BackgroundEnded,
    ChatMode,
    InputOption,
    InputQuestion,
    McpEndpoint,
    Notice,
    PlanStep,
    ProviderEvent,
    ProviderModel,
    SessionConfig,
    SignedOutModels,
    SubagentOutcome,
    ToolFinished,
    ToolKind,
    TurnCompleted,
    UsageUpdated,
    UserInputRequested,
)
from core.local.cli_accounts import listing_env
from core.local.cli_commands import remember, version_stamp
from core.local.user_links import link as _link
from core.local.user_links import link_target as _link_target
from core.platform_compat import is_link

logger = logging.getLogger(__name__)

_APP_DATA_DIR = antigravity_sign_in.DATA_FOLDER
_REQUEST_SECONDS = 60.0
# The user signs in inside these requests; five minutes is also the limit of the sign-ins under Settings.
# It applies to each of the three requests of ``_OPENING``, so an opening can take 15 minutes at most.
_SIGN_IN_SECONDS = 300.0
_OPENING = frozenset({"initialize", "authenticate", "session/new"})
# T3 ANTIGRAVITY_LINKED_CONFIG_ENTRIES: what the private profile borrows from ~/.gemini.
_LINKED_DIRECTORIES = ("config/rules",)
# agy counts the length of these paths against its skill budget, and refuses reads through a link that leaves the
# profile. So the profile names the real folders, in this order.
_SKILL_DIRECTORIES = ("config/skills", "antigravity-cli/skills")
_SKILLS_FILE = "config/skills.json"
_SESSION_MODES = {
    ChatMode.SUPERVISED: "default",
    ChatMode.AUTO_ACCEPT_EDITS: "auto_edit",
    ChatMode.AUTO: "auto",
    ChatMode.FULL_ACCESS: "yolo",
}
_LINKED_FILES = ("AGENTS.md", "GEMINI.md", "config/mcp_config.json")
# T3 buildAntigravityAcpSpawnInput: variables that could pick another account or project than the saved sign-in.
_SIGN_IN_VARIABLES = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_CLOUD_LOCATION",
        "GOOGLE_CLOUD_QUOTA_PROJECT",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GCLOUD_PROJECT",
        "CLOUDSDK_CORE_PROJECT",
        "AGY_ACP_CCPA_PROJECT",
        "AGY_ACP_ENABLE_OAUTH",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
    }
)
_KEY_VARIABLES = {"gemini-api-key": "GEMINI_API_KEY", "agent-platform": "GOOGLE_API_KEY"}
_SCHEDULE_TITLES = frozenset({"Run schedule", "Running schedule"})
_EXIT_POLL_SECONDS = 5.0
# T3 ``AntigravityPromptFailure``: agy ends with code 2 when it cannot write its database, and only its log says why.
_STORAGE_EXIT_CODE = 2
_MAX_LOG_BYTES = 256 * 1024
_LOG_END_CHARS = 8192
_STORAGE_FULL = re.compile(
    r"^[EW]\d{4} .*\.go:\d+\] .*: (?:no space left on device|database or disk is full)$", re.MULTILINE
)
_STORAGE_FULL_TEXT = (
    "Antigravity could not save the turn because its disk or database was full. "
    "Check the free space on the machine that runs Skynet, then try again."
)
_END_OUTPUT_CHARS = 4000
# Tells the watcher that work after the turn asks the user something.
_ASKED = object()
_SUBAGENT_TITLES = frozenset(
    {
        "Running start_subagent",
        "Run start_subagent?",
        "Running invoke_subagent",
        "Run invoke_subagent?",
        "Run invoke_subagent",
    }
)
_SECURITY_WARNING_KEY = "agy.security.warning"
_WARNING_LIMIT = 512
_VERSION = re.compile(r"^(?:v|agy_acp_server_)?(\d+)\.(\d+)\.(\d+)")
# agy acp 1.5.0 steers a running turn with the next prompt; 1.4 queues it.
_PROMPT_STEERING_RELEASE = (1, 5, 0)
_IMAGE_TYPES = frozenset({"image/bmp", "image/jpeg", "image/png", "image/webp"})
_TEXT_TYPES = frozenset(
    {
        "application/json",
        "application/ld+json",
        "application/javascript",
        "application/typescript",
        "application/xml",
        "application/yaml",
        "application/x-yaml",
        "application/x-sh",
    }
)
_TEXT_SUFFIXES = frozenset(
    [
        ".txt",
        ".md",
        ".mdx",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".xml",
        ".csv",
        ".tsv",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".html",
        ".css",
        ".scss",
        ".less",
        ".py",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".swift",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".sh",
        ".bash",
        ".zsh",
        ".sql",
        ".graphql",
        ".svelte",
        ".vue",
        ".log",
        ".diff",
        ".patch",
        ".ini",
        ".conf",
    ]
)
_MAX_TEXT_ATTACHMENT_BYTES = 1024 * 1024
_MAX_TOTAL_ATTACHMENT_BYTES = 50 * 1024 * 1024


def _write(path: Path, text: str) -> None:
    """Replace a profile file in one step, so a link there is replaced and never written through.

    Args:
        path: The file.
        text: Its new content.
    """
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        Path(name).replace(path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _profile_dir(method: antigravity_sign_in.Method, account: str = "") -> Path:
    """Return the private agy profile folder, made with mode 0700.

    Args:
        method: The sign-in that the profile names; the key itself never goes into a file.
        account: The added account's folder, or ``""`` for the first account.

    Returns:
        The added account's folder, or ``<local_state_dir or temp>/chat-providers/antigravity``.
    """
    root = Path(settings.local_state_dir or tempfile.gettempdir())
    profile = Path(account) if account else root / "chat-providers" / "antigravity"
    for folder in (profile, profile / _APP_DATA_DIR):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
    # T3 writes the same file so agy signs in the way the user picked, without asking.
    gcp = {name: value for name, value in (("project", method.project), ("location", method.location)) if value}
    content = {"auth": {"type": method.kind}, **({"gcp": gcp} if gcp else {})}
    _write(profile / _APP_DATA_DIR / "settings.json", json.dumps(content))
    return profile


def _skills_json(user: Path, sources: Collection[Path]) -> str:
    """Build the profile's ``skills.json`` (T3 ``antigravityAuthSupport.ts``).

    Args:
        user: The user's ``~/.gemini``.
        sources: The user's skill folders and ``skills.json`` to name.

    Returns:
        The content, or ``""`` with no source.
    """
    inherits = [{"path": str(path)} for path in (user / _SKILLS_FILE,) if path in sources]
    entries = [{"path": str(path)} for path in (user / entry for entry in _SKILL_DIRECTORIES) if path in sources]
    content = {**({"inherits": inherits} if inherits else {}), **({"entries": entries} if entries else {})}
    return json.dumps(content, indent=2) + "\n" if content else ""


def _sync_skills(user: Path, profile: Path) -> bool:
    """Name the user's skill sources in the profile's own ``skills.json``.

    Args:
        user: The user's ``~/.gemini``.
        profile: The private profile folder.

    Returns:
        Whether the file is right; not when it is not Skynet's, or the write failed.
    """
    target = profile / _SKILLS_FILE
    folders = [user / entry for entry in _SKILL_DIRECTORIES]
    known = [user / _SKILLS_FILE, *folders]
    try:
        # Through a linked folder or an unknown link, a write would change a file that is not Skynet's.
        if is_link(target.parent):
            return False
        # Earlier versions linked the user's own file here.
        old_link = is_link(target)
        if old_link and _link_target(target) != known[0]:
            return False
        wanted = _skills_json(user, [path for path in known if (path.is_dir() if path in folders else path.is_file())])
        if not old_link and target.exists():
            text = target.read_text(encoding="utf-8")
            if text == wanted:
                return True
            if text.strip() and text != _skills_json(user, [path for path in known if json.dumps(str(path)) in text]):
                return False
        if wanted:
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _write(target, wanted)
        else:
            target.unlink(missing_ok=True)
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("could not write the agy profile's skills.json: %s", type(exc).__name__)
        return False
    return True


def _link_user_config(profile: Path) -> None:
    """Give the private profile the user's agy skills, rules and instructions.

    Args:
        profile: The private profile folder.
    """
    user = Path.home() / ".gemini"
    named = _sync_skills(user, profile)
    for entry in _SKILL_DIRECTORIES:
        source, target = user / entry, profile / entry
        if not named:
            _link(source, target, True)
            continue
        # The folder link of an earlier version would load each skill twice.
        with contextlib.suppress(OSError):
            if is_link(target) and _link_target(target) == source:
                target.unlink()
    for entry in _LINKED_DIRECTORIES:
        _link(user / entry, profile / entry, True)
    for entry in _LINKED_FILES:
        _link(user / entry, profile / entry, False)


def proxy_mcp_identity(tool_call: dict[str, Any]) -> tuple[str, str] | None:
    """Return the MCP server and tool of agy's ``call_mcp_tool`` proxy call (T3 ``extractMcpToolCallIdentity``).

    agy routes the proxy call by the exact server and tool in its rawInput, so they
    name the server with certainty. The ``Run mcp_<server>_<tool>`` title does not:
    a server named ``skynet_x`` with a tool ``y`` gives the same title as Skynet's ``x_y``.

    Args:
        tool_call: The tool call.

    Returns:
        The server and the tool, or ``None`` for any other call.
    """
    title = str(tool_call.get("title") or "").strip()
    raw = tool_call["rawInput"] if isinstance(tool_call.get("rawInput"), dict) else {}
    proxied = re.match(r"^MCP Tool ([A-Za-z0-9_]+)\??$", title)
    named = raw.get("ServerName")
    if proxied is None or not isinstance(named, str) or not named or raw.get("ToolName") != proxied.group(1):
        return None
    return named, proxied.group(1)


def is_skynet_mcp_request(params: dict[str, Any], server: str) -> bool:
    """Return whether a permission request surely calls a tool of Skynet's MCP server.

    T3's ``isAntigravityT3McpRequest`` also trusts the ``Run mcp_<server>_<tool>``
    title; Skynet does not, because another server's name can give the same title.

    Args:
        params: The ``session/request_permission`` params.
        server: Skynet's MCP server name.

    Returns:
        Whether the request is for Skynet's own MCP tool.
    """
    tool_call = params["toolCall"] if isinstance(params.get("toolCall"), dict) else {}
    found = proxy_mcp_identity(tool_call)
    return found is not None and found[0] == server


def _is_child_tool(call_id: str, session_id: str | None) -> bool:
    """Tell whether a tool call id is a child session's call that agy forwards (T3 ``antigravityChildToolSessionId``).

    Args:
        call_id: The tool call id.
        session_id: The parent session id.

    Returns:
        Whether the id is ``<other session uuid>:<id>``.
    """
    prefix, _, suffix = call_id.partition(":")
    if not suffix.strip():
        return False
    try:
        uuid.UUID(prefix)
    except ValueError:
        return False
    return prefix.lower() != (session_id or "").strip().lower()


def update_steps(raw_input: Any) -> tuple[PlanStep, ...] | None:
    """Read agy's ``update_steps`` checklist (T3 ``antigravityUpdateSteps``).

    Args:
        raw_input: The tool call's raw input.

    Returns:
        The steps, or ``None`` when the input has no step list.
    """
    if not isinstance(raw_input, dict) or not isinstance(raw_input.get("steps"), list):
        return None
    steps = []
    for step in raw_input["steps"]:
        if isinstance(step, dict) and isinstance(step.get("title"), str):
            status = step.get("status")
            steps.append(PlanStep(step["title"], plan_status("completed" if status == "done" else status)))
    return tuple(steps)


def security_warning(option: Any) -> str:
    """Read the warning agy puts on its Allow Always option (T3 ``antigravitySecurityWarning``).

    Args:
        option: The ``allow_always`` permission option.

    Returns:
        The warning, at most 512 characters, or ``""``.
    """
    meta = option.get("_meta") if isinstance(option, dict) else None
    warning = meta.get(_SECURITY_WARNING_KEY) if isinstance(meta, dict) else None
    if not isinstance(warning, dict):
        return ""
    message, title = warning.get("message"), warning.get("title")
    text = (message.strip() if isinstance(message, str) else "") or (title.strip() if isinstance(title, str) else "")
    return f"{text[: _WARNING_LIMIT - 3]}..." if len(text) > _WARNING_LIMIT else text


def user_question(params: dict[str, Any], options: list[Any]) -> InputForm | None:
    """Read a native agy question sent as a permission request (T3 ``extractAntigravityUserInputQuestion``).

    Args:
        params: The ``session/request_permission`` params.
        options: The request's options.

    Returns:
        The question, or ``None`` for an ordinary approval.
    """
    tool_call = params["toolCall"] if isinstance(params.get("toolCall"), dict) else {}
    call_id = str(tool_call.get("toolCallId") or "")
    if not call_id.startswith("interaction_") or not options:
        return None
    ids = [str(option.get("optionId") or "") if isinstance(option, dict) else "" for option in options]
    if not all(option_id.strip() for option_id in ids) or len(set(ids)) != len(ids):
        return None
    labels = [
        str(option.get("name") or "").strip() or option_id for option, option_id in zip(options, ids, strict=True)
    ]
    question = InputQuestion(
        call_id,
        str(tool_call.get("title") or "").strip(),
        "",
        tuple(InputOption(label, label) for label in labels),
    )

    def respond(answers: dict[str, list[str]]) -> dict[str, Any]:
        """Turn the picked label into the selected option (T3 ``makeAntigravityUserInputResponse``).

        Args:
            answers: Question id to the picked labels.

        Returns:
            The permission outcome; ``cancelled`` when the answer matches no single option.
        """
        value = (answers.get(call_id) or [None])[0]
        matches = [option_id for option_id, label in zip(ids, labels, strict=True) if label == value]
        option_id = value if value in ids else matches[0] if len(matches) == 1 else None
        if option_id is None:
            return {"outcome": {"outcome": "cancelled"}}
        return {"outcome": {"outcome": "selected", "optionId": option_id}}

    return InputForm((question,), respond)


def _is_text_file(item: Attachment, mime_type: str) -> bool:
    """Tell whether an attachment is text agy takes as an embedded resource.

    Args:
        item: The attachment.
        mime_type: Its lower-case MIME type.

    Returns:
        Whether it is a text file.
    """
    return mime_type.startswith("text/") or mime_type in _TEXT_TYPES or Path(item.name).suffix.lower() in _TEXT_SUFFIXES


def _decode_text(data: bytes) -> str | None:
    """Decode a text attachment the way T3 does.

    Args:
        data: The file bytes.

    Returns:
        The text, or ``None`` for binary data or another encoding.
    """
    encoding = "utf-16-le" if data[:2] == b"\xff\xfe" else "utf-16-be" if data[:2] == b"\xfe\xff" else "utf-8"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text


def _background_end(event: ToolFinished, title: str) -> BackgroundEnded:
    """Turn the end of handed-over work into its background end.

    Args:
        event: The tool's end.
        title: What the call runs.

    Returns:
        The background end.
    """
    return BackgroundEnded(
        event.call_id,
        "failed" if event.is_error else "completed",
        exit_code=event.exit_code,
        output=event.output[-_END_OUTPUT_CHARS:],
        title=title,
    )


def storage_was_full(log: Path) -> bool:
    """Tell whether a full disk ended agy (T3 ``diskFullBeforeExit``).

    A stack dump can follow the abort. When the log is on the full disk, the abort itself is missing.

    Args:
        log: The log of the ended process.

    Returns:
        Whether the last lines before the abort name a full disk or database.
    """
    try:
        with log.open("rb") as file:
            file.seek(max(0, log.stat().st_size - _MAX_LOG_BYTES))
            text = file.read(_MAX_LOG_BYTES).decode(errors="replace")
    except OSError:
        return False
    abort = text.rfind("\nSIGABRT: abort")
    end = abort if abort >= 0 else len(text)
    return _STORAGE_FULL.search(text[max(0, end - _LOG_END_CHARS) : end]) is not None


@dataclass(kw_only=True, eq=False)
class _KeptAntigravity(kept_clis.KeptCli):
    """An ``agy acp`` that stays up for the work its turn left running."""

    session: AntigravityChatProvider

    async def shut(self) -> None:
        """End the process."""
        await self.session.shut()

    async def stop_task(self, task_id: str) -> SubagentOutcome | None:
        """Stop nothing: agy has no request that ends one task.

        Args:
            task_id: The task.

        Returns:
            ``None``.
        """
        return None


class AntigravityChatProvider(AcpChatProvider):
    """One chat session on ``agy acp``."""

    provider_id = "antigravity"
    capabilities = AcpChatProvider.capabilities | {"auto_review", "background_work", "steer", "todo_list"}
    probes_model_efforts = True
    # T3 sessionModeForPolicy: agy's ``mode`` option carries the permission policy, so plan mode does not restore it.
    sets_policy_mode = True
    binary = "agy"
    resume_method = "resume"
    mcp_over_http = True
    # T3 AntigravityAdapter: agy takes HTTP MCP entries without advertising mcpCapabilities.http.
    accepts_unadvertised_http_mcp = True
    # agy's texts for a used-up plan. ``RATE_LIMIT_EXCEEDED`` and ``MODEL_CAPACITY_EXHAUSTED`` pass after a short time.
    limit_texts = (
        "QUOTA_EXHAUSTED",
        "individual quota reached",
        "Individual quota reached",
        "You have exhausted your quota on this model.",
    )
    opening_seconds = _SIGN_IN_SECONDS
    reopens = True

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session.

        Args:
            binary: The agy binary; ``None`` finds it on this host.
        """
        super().__init__(binary)
        self._method = antigravity_sign_in.sign_in_method()
        self.auth_method = self._method.kind
        self._profile = _profile_dir(self._method)
        # The added account's folder, or "" for the first account.
        self._account = ""
        self._mcp_name = ""
        # The log of this agy process.
        self._log: Path | None = None
        # Whether the chat can hear of work that ends after the turn.
        self._keeps = False
        # The open work that the turn's end leaves running, with its title.
        self._held: dict[str, str] = {}
        # The held work that the turn told the chat about.
        self._handed: dict[str, str] = {}
        self._parked = False
        self._on_background_end: Callable[[list[BackgroundEnded | Notice]], None] | None = None
        self._on_wake: Callable[[], asyncio.Task[None] | None] | None = None
        # The requests of work after the turn that wait for a wake turn: id, method and params.
        self._late: list[tuple[Any, str, dict[str, Any]]] = []
        # The kept session that this wake turn streams.
        self._woken: AntigravityChatProvider | None = None
        self._sign_outs = 0

    def use_account(self, account: str) -> None:
        """Run on an added account: its own profile and a Google sign-in, never the first account's key.

        Args:
            account: The account's folder, or ``""``, which changes nothing.
        """
        if account:
            self._account = account
            self._method = antigravity_sign_in.GOOGLE
            self.auth_method = self._method.kind
            self._profile = _profile_dir(self._method, account)

    def launch_args(self) -> list[str]:
        """Return the ``agy acp`` arguments with the private profile.

        Returns:
            The arguments.
        """
        _link_user_config(self._profile)
        log = ["--log-file", str(self._log)] if self._log is not None else []
        return ["acp", "--gemini-dir", str(self._profile), "--app-data-dir", _APP_DATA_DIR, *log]

    def launch_env(self) -> dict[str, str]:
        """Return the allow-listed environment with T3's agy variables, and the key when a key signs in.

        Returns:
            The environment.
        """
        env = {name: value for name, value in super().launch_env().items() if name not in _SIGN_IN_VARIABLES}
        env |= {
            "GEMINI_HOME": str(self._profile),
            "AGY_ACP_FORCE_FILE_STORAGE": "1",
            "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
        }
        if self._method.kind == "oauth-personal":
            # agy 1.5 ignores the variable above for a Google account, and a local run needs the token file.
            env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
        variable = _KEY_VARIABLES.get(self._method.kind)
        key = cli_settings.secret_for(self.provider_id, "apiKey") if variable else None
        if variable and key:
            env[variable] = key
        return env

    async def _start(self, cwd: Path, env: dict[str, str]) -> None:
        """Start agy, but not with a sign-in that cannot work yet.

        Args:
            cwd: The process's working folder.
            env: Extra environment variables.

        Raises:
            AcpError: When a value of the sign-in is missing, or as the base class does.
        """
        if (missing := self._method.missing()) is not None:
            raise AcpError(missing)
        # A full disk must not stop the start; agy then runs with its own log.
        with contextlib.suppress(OSError):
            handle, name = tempfile.mkstemp(prefix="skynet-agy-", suffix=".log")
            os.close(handle)
            self._log = Path(name)
        await super()._start(cwd, env)

    def _failure(self, reason: str) -> str:
        """Name a full disk as the cause when agy's log shows it.

        Args:
            reason: The failure.

        Returns:
            The text for the chat.
        """
        ended = self._proc is not None and self._proc.returncode == _STORAGE_EXIT_CODE
        if ended and self._log is not None and storage_was_full(self._log):
            return _STORAGE_FULL_TEXT
        return super()._failure(reason)

    def mcp_identity(self, tool: dict[str, Any]) -> tuple[str, str] | None:
        """Return the MCP server and tool from the ACP metadata, else from agy's proxy call.

        Args:
            tool: The tool call.

        Returns:
            The server and the tool, or ``None``.
        """
        return super().mcp_identity(tool) or proxy_mcp_identity(tool)

    def _mcp_servers(self, mcp: McpEndpoint) -> list[dict[str, Any]]:
        """Remember Skynet's MCP server name for the permission policy.

        Args:
            mcp: Skynet's MCP endpoint.

        Returns:
            The ``mcpServers`` list.
        """
        self._mcp_name = mcp.name
        return super()._mcp_servers(mcp)

    async def _open_session(self, config: SessionConfig) -> None:
        """Open the session, but start agy for a subagent only with proof of a sign-in.

        A user's own message may start agy signed out: the user then signs in. An added account signs in only under
        Settings, so nothing starts it signed out: the browser would not say which account it asks for.

        Args:
            config: The session config.

        Raises:
            AcpError: When agy must not start, or the session does not open.
        """
        if config.resume_id and not config.fork:
            rewound = config.rollback_turns > 0
            reason = kept_clis.LOST_CHAT_REWOUND if rewound else kept_clis.LOST_NEXT_MESSAGE
            await kept_clis.end_before_turn(config.resume_id, reason)
        self.use_account(kept_clis.account_folder(self.provider_id, config.env))
        self._sign_outs = kept_clis.login_count(self.provider_id, self._account)
        sign_in = antigravity_sign_in.sign_in(self._account)
        if self._account and not await asyncio.to_thread(antigravity_sign_in.signed_in, self._account):
            raise AcpError("This Antigravity account is signed out. Sign in under Settings > CLI providers")
        if not config.subagent:
            await super()._open_session(config)
            return
        self.opening_seconds = AcpChatProvider.opening_seconds
        async with sign_in.subagent_start:
            if not await asyncio.to_thread(antigravity_sign_in.signed_in, self._account):
                raise AcpError(
                    "Skynet did not start it, because it does not know that Antigravity is signed in. Use another "
                    "model. The user can pick an Antigravity model in the model menu to sign in"
                )
            await super()._open_session(config)

    async def _request(self, method: str, params: dict[str, Any], wait: float | None = _REQUEST_SECONDS) -> Any:
        """Send a request, and note what its answer shows about the sign-in.

        Args:
            method: The method.
            params: The params.
            wait: Seconds to wait, or ``None`` for no limit.

        Returns:
            The result.

        Raises:
            AcpError: As the base class does.
        """
        # The answers of an agy that signed in another way say nothing about the method of now.
        current = bool(self._account) or self._method == antigravity_sign_in.sign_in_method()
        sign_in = antigravity_sign_in.sign_in(self._account) if current else antigravity_sign_in.SignIn()
        try:
            result = await super()._request(method, params, wait)
        except AcpError as exc:
            if exc.code == AUTH_REQUIRED:
                sign_in.lost(signed_out=True)
                exc.signed_out = True
            # A resume that agy itself refuses only says that the old session is gone.
            elif method in _OPENING or (method == "session/resume" and exc.code is None):
                sign_in.lost(signed_out=False)
            raise
        except asyncio.CancelledError:
            if method in _OPENING:
                sign_in.lost(signed_out=False)
            raise
        if method in ("session/new", "session/resume"):
            sign_in.opened()
        return result

    async def interrupt(self) -> None:
        """Interrupt the turn, and end agy at once while it still opens, as a sign-in can wait for minutes."""
        if self._woken is not None:
            await self._woken.interrupt()
            return
        opening = not self._interrupting and not self._prompting
        await super().interrupt()
        if opening:
            await self.close()

    async def run_turn(self, config: SessionConfig, prompt: str) -> AsyncIterator[ProviderEvent]:
        """Run the turn, and hand the work that outlives it to the chat (T3 ``AntigravityAdapter``).

        Args:
            config: The session config.
            prompt: The user's message.

        Yields:
            The turn's events.
        """
        if config.wake:
            entry = kept_clis.kept.get(config.resume_id or "")
            if (
                not isinstance(entry, _KeptAntigravity)
                or not entry.woke
                or entry.loop is not asyncio.get_running_loop()
            ):
                error = "The background work ended."
                yield TurnCompleted(config.resume_id, "error", error, resume_failed=True)
                return
            del kept_clis.kept[str(config.resume_id)]
            kept_clis.release(entry)
            self._woken = entry.session
            turn = self._woken._stream(config, self._woken._late_turn(config, entry))
        else:
            turn = self._stream(config, cast(AsyncGenerator[ProviderEvent], super().run_turn(config, prompt)))
        async with contextlib.aclosing(turn) as events:
            async for event in events:
                yield event

    async def _stream(
        self, config: SessionConfig, turn: AsyncGenerator[ProviderEvent]
    ) -> AsyncGenerator[ProviderEvent]:
        """Pass a turn's events on, and hand over the work that goes on after it.

        Args:
            config: The session config.
            turn: The turn's events.

        Yields:
            The events.
        """
        self._keeps = config.keep_alive and config.on_background_end is not None and config.launcher is None
        self._on_background_end, self._on_wake = config.on_background_end, config.on_wake
        async with contextlib.aclosing(turn) as events:
            async for event in events:
                if isinstance(event, TurnCompleted) and event.stop_reason == "end_turn":
                    self._handed |= self._held
                    for call_id in self._held:
                        shown = self.normalize_tool(self._tools[(str(self._session_id), call_id)])
                        # agy cannot end one task, so the chat shows no Stop for it.
                        images = tool_images.part_images(shown.get("content"))
                        yield ToolFinished(
                            call_id, clip_output(_tool_output(shown)), background=True, stoppable=False, images=images
                        )
                yield event

    async def _late_turn(self, config: SessionConfig, entry: _KeptAntigravity) -> AsyncGenerator[ProviderEvent]:
        """Stream what this kept session does by itself, from the request that woke the chat (T3 ``awaitRequestTurn``).

        No prompt runs, so no answer ends the turn. As in T3, a usage update ends agy's own reply; a quiet
        time with nothing open ends it too.

        Args:
            config: The wake turn's config; its mode decides the requests that waited.
            entry: The kept process, out of ``kept``.

        Yields:
            The turn's events, ending with one ``TurnCompleted``.
        """
        self._mode, self._cwd = config.mode, config.cwd
        self._handed = {call: entry.titles.get(call, "") for call in entry.open_tasks}
        self._plan_turn, self._proposed, self._turn_text = False, False, []
        self._turn_tools, self._prompt_tasks = [], []
        self._parked, self._prompting, self._turn_ended = False, True, False
        self._used = self._context = None
        late, self._late = self._late, []
        try:
            for request in late:
                # An agy that died ends the turn below.
                with contextlib.suppress(AcpError):
                    await self._on_request(*request)
            while True:
                try:
                    async with asyncio.timeout(kept_clis.REPLY_SECONDS):
                        event = await self._events.get()
                except TimeoutError:
                    works = any(key[1] not in self._finished | self._plan_tools.keys() for key in self._turn_tools)
                    # A command can hold stdout open after agy died, and then no end of file comes.
                    if entry.proc.returncode is not None:
                        event = _EOF
                    else:
                        if not (works or self._waits()):
                            self._end_turn("end_turn")
                        continue
                if event is _EOF:
                    await self._wait_exit()
                    for closed in self._close_open_tools("failed"):
                        yield closed
                    # The watcher of a process that still exits must see the end too.
                    self._events.put_nowait(_EOF)
                    yield TurnCompleted(self._session_id, "error", self._failure("the agy CLI stopped"))
                    return
                if event is _ASKED:
                    continue
                if isinstance(event, ToolFinished) and event.call_id in self._handed:
                    event = _background_end(event, self._handed.pop(event.call_id))
                yield cast(ProviderEvent, event)
                if isinstance(event, TurnCompleted):
                    return
                if isinstance(event, UsageUpdated) and not (self._waits() or self._turn_ended):
                    self._end_turn("end_turn")
        finally:
            self._prompting = False
            for task in self._prompt_tasks:
                task.add_done_callback(log_failure)
                task.cancel()

    def _waits(self) -> bool:
        """Tell whether a wake turn waits for the user's answer or for the prompt of a steer.

        Returns:
            Whether it does.
        """
        return bool(self._pending or self._inputs) or any(not task.done() for task in self._prompt_tasks)

    async def _on_request(self, rpc_id: Any, method: str, params: dict[str, Any]) -> None:
        """Hold a request of work after the turn until a wake turn can show it (T3 ``awaitRequestTurn``).

        Args:
            rpc_id: The request id.
            method: The request method.
            params: Its params.
        """
        asks = method == "session/request_permission" or method in _ELICITATION_METHODS
        if asks and self._parked and self._on_wake is not None:
            self._late.append((rpc_id, method, params))
            self._events.put_nowait(_ASKED)
            return
        await super()._on_request(rpc_id, method, params)

    def _outlives_prompt(self, tool: dict[str, Any]) -> bool:
        """Tell whether agy goes on with an open tool after its prompt and reports the end (T3's rule).

        Args:
            tool: The shown tool call.

        Returns:
            Whether it does; not for a daemon, which has no end.
        """
        if tool.get("title") in _SCHEDULE_TITLES:
            return True
        raw = tool.get("rawInput")
        return tool.get("kind") == "execute" and not (isinstance(raw, dict) and raw.get("IsDaemon") is True)

    def _close_open_tools(self, status: Literal["completed", "failed", "interrupted"]) -> list[ToolFinished]:
        """End the turn's open tools, except the work that goes on after a completed prompt.

        Args:
            status: How the prompt ended.

        Returns:
            One ``ToolFinished`` for each open tool that ends with the prompt.
        """
        self._held = {}
        if status == "completed" and self._keeps and not self._pending and not self._inputs:
            for key in self._turn_tools:
                tool = self.normalize_tool(self._tools[key]) if key in self._tools else {}
                if key[1] not in self._finished and key[1] not in self._plan_tools and self._outlives_prompt(tool):
                    self._held[key[1]] = str(tool.get("title") or "")
        self._finished |= self._held.keys()
        closed = super()._close_open_tools(status)
        # Their own ends come later, from agy.
        self._finished -= self._held.keys()
        return closed

    def _park(self) -> bool:
        """Keep agy for the work that the turn handed over.

        Returns:
            Whether it stays up.
        """
        proc, session_id = self._proc, self._session_id
        signed_out = self._sign_outs != kept_clis.login_count(self.provider_id, self._account)
        # A turn that was cut with an open question leaves agy waiting for an answer that nobody can give.
        cut = self._interrupting or bool(self._pending or self._inputs)
        if proc is None or proc.returncode is not None or session_id is None or cut or signed_out:
            reason = kept_clis.LOST_SIGNED_OUT if signed_out else kept_clis.LOST_CLI_CLOSED
            if self._on_background_end is not None:
                self._on_background_end(
                    [BackgroundEnded(call, "lost", reason, title=title) for call, title in self._handed.items()]
                )
            return False
        entry = _KeptAntigravity(
            provider_id=self.provider_id,
            account=self._account,
            takes_turns=False,
            proc=proc,
            loop=asyncio.get_running_loop(),
            open_tasks=set(self._handed),
            task_calls={call: call for call in self._handed},
            titles=dict(self._handed),
            on_background_end=self._on_background_end,
            on_wake=self._on_wake,
            session=self,
        )
        entry.watcher = asyncio.create_task(self._watch(session_id, entry))
        entry.watcher.add_done_callback(log_failure)
        self._parked = True
        kept_clis.park(session_id, entry)
        return True

    async def _watch(self, session_id: str, entry: _KeptAntigravity) -> None:
        """Report the ends of a kept agy's work, and close agy after the last one.

        agy replies by itself to an end. No turn streams that reply; the end goes to the chat's next prompt.
        A request to the user starts a wake turn, which takes agy.

        Args:
            session_id: The kept session.
            entry: The kept process.
        """
        while entry.open_tasks:
            try:
                # Python 3.11's ``wait_for`` loses a cancel that comes together with an event.
                async with asyncio.timeout(_EXIT_POLL_SECONDS):
                    event = await self._events.get()
            except TimeoutError:
                # A command can hold stdout open after agy died, and then no end of file comes.
                if entry.proc.returncode is None:
                    continue
                event = _EOF
            if event is _EOF:
                break
            if event is _ASKED:
                entry.woke, entry.watcher = True, None
                kept_clis.set_limit(session_id, entry)
                entry.wake = entry.on_wake() if entry.on_wake is not None else None
                return
            if isinstance(event, ApprovalRequested):
                await self.respond(event.request_id, ApprovalDecision.DECLINE)
            elif isinstance(event, UserInputRequested):
                await self.respond_input(event.request_id, {})
            elif isinstance(event, ToolFinished) and event.call_id in entry.open_tasks:
                ended = _background_end(event, entry.titles.get(event.call_id, ""))
                if entry.on_background_end is not None:
                    entry.on_background_end([ended])
                entry.open_tasks.discard(event.call_id)
                del entry.task_calls[event.call_id]
        entry.watcher = None
        kept_clis.lose(session_id, entry, kept_clis.LOST_CLI_CLOSED)

    async def respond(self, request_id: str, decision: ApprovalDecision) -> None:
        """Answer an approval, in a wake turn on the kept session.

        Args:
            request_id: The event's request id.
            decision: The user's answer.
        """
        if self._woken is not None:
            await self._woken.respond(request_id, decision)
            return
        await super().respond(request_id, decision)

    async def respond_input(self, request_id: str, answers: dict[str, list[str]]) -> bool:
        """Answer a question, in a wake turn on the kept session.

        Args:
            request_id: The event's request id.
            answers: Question id to the picked labels or the typed text.

        Returns:
            Whether agy got the answers.
        """
        if self._woken is not None:
            return await self._woken.respond_input(request_id, answers)
        return await super().respond_input(request_id, answers)

    async def close(self) -> None:
        """End agy, or keep it for the work that the turn handed over. Safe to call twice."""
        if self._woken is not None:
            await self._woken.close()
            return
        if self._parked or (self._handed and self._park()):
            return
        self._handed = {}
        await self.shut()

    async def shut(self) -> None:
        """Kill agy's process group and delete its log. Safe to call twice."""
        await super().close()
        log, self._log = self._log, None
        if log is not None:
            with contextlib.suppress(OSError):
                log.unlink()

    def session_meta(self, config: SessionConfig) -> dict[str, Any] | None:
        """Append the system prompt when agy advertises it (T3 ``antigravitySessionMeta``).

        Args:
            config: The session config.

        Returns:
            The ``session/new`` meta, or ``None``.
        """
        capabilities = self._init.get("agentCapabilities")
        meta = capabilities.get("_meta") if isinstance(capabilities, dict) else None
        supported = isinstance(meta, dict) and meta.get("antigravity", {}).get("systemPrompt", {}).get("append") is True
        if not config.system_prompt or not supported:
            return None
        return {"antigravity": {"systemPrompt": {"append": config.system_prompt}}}

    def supported_modes(self) -> tuple[ChatMode, ...]:
        """Leave out Auto unless the session offers agy's native ``auto`` (T3 ``AntigravityProvider``).

        Returns:
            The modes.
        """
        option = next((o for o in self._config_options if isinstance(o, dict) and o.get("id") == "mode"), {})
        native_auto = any(isinstance(v, dict) and v.get("value") == "auto" for v in option.get("options") or [])
        return tuple(mode for mode in ChatMode if native_auto or mode is not ChatMode.AUTO)

    async def apply_mode(self, mode: ChatMode) -> None:
        """Set agy's ``mode`` option (T3 ``antigravityPermissionMode``).

        The agy CLI rejects ``yolo`` and ``auto_edit``, and a session without
        native Auto rejects ``auto``. Those stay in ``default``, where agy asks
        and the client policy answers from the chat mode.

        Args:
            mode: The chat mode.
        """
        if not await self._set_option_value("mode", _SESSION_MODES[mode]):
            await self._set_option_value("mode", "default")

    def disposition(self, mode: ChatMode, cwd: Path, params: dict[str, Any]) -> Disposition:
        """Decide a permission request (T3 ``antigravityPermissionDisposition``).

        Args:
            mode: The chat mode.
            cwd: The chat folder.
            params: The request params.

        Returns:
            ``allow``, ``ask`` or ``deny``.
        """
        # With no wake turn, nobody sees what agy starts by itself after the turn.
        if self._parked:
            return "deny"
        base = acp_disposition(mode, cwd, params)
        if base == "deny":
            return base
        if mode in (ChatMode.AUTO, ChatMode.AUTO_ACCEPT_EDITS) and is_skynet_mcp_request(params, self._mcp_name):
            return "allow"
        # agy's own auto mode already ran everything it trusts; what it still asks, the user answers.
        return "ask" if mode is ChatMode.AUTO else base

    def tool_kind(self, tool: dict[str, Any]) -> ToolKind:
        """Mark agy's subagent launches as subagent items (T3 ``ANTIGRAVITY_SUBAGENT_TITLES``).

        Args:
            tool: The shown tool call.

        Returns:
            The item type.
        """
        meta = tool.get("_meta")
        mcp = isinstance(meta, dict) and meta.get("is_mcp_tool_call") is True
        if tool.get("title") in _SUBAGENT_TITLES and tool.get("kind") in (None, "other") and not mcp:
            return "subagent"
        return super().tool_kind(tool)

    def tool_plan(self, tool: dict[str, Any]) -> tuple[PlanStep, ...] | None:
        """Show agy's ``update_steps`` tool as the plan (T3 ``makeAntigravityUpdateStepsPlans``).

        Args:
            tool: The tracked tool call.

        Returns:
            The steps, or ``None`` for another tool.
        """
        if _is_child_tool(str(tool.get("toolCallId") or ""), self._session_id):
            return None
        if tool.get("title") != "Run update_steps" or tool.get("kind") not in (None, "other"):
            return None
        return update_steps(tool.get("rawInput")) or ()

    def permission_question(self, params: dict[str, Any], options: list[Any]) -> InputForm | None:
        """Ask agy's native ``interaction_`` questions as questions, not approvals.

        Args:
            params: The ``session/request_permission`` params.
            options: The request's options.

        Returns:
            The question, or ``None``.
        """
        return user_question(params, options)

    def session_warning(self, options: list[Any]) -> str:
        """Put the Allow Always security warning on the allow-for-session answer.

        Args:
            options: The request's options.

        Returns:
            The warning, or ``""``.
        """
        always = next((o for o in options if isinstance(o, dict) and o.get("kind") == "allow_always"), None)
        return security_warning(always) if always is not None else ""

    def turn_usage(self, result: dict[str, Any]) -> UsageUpdated | None:
        """Read agy's per-prompt usage, whose cached reads are apart from the input tokens (T3 ``geminiPromptUsage``).

        Args:
            result: The ``session/prompt`` result.

        Returns:
            The usage, or ``None``.
        """
        return prompt_usage(result, True)

    def attachment_prompt(self, text: str, attachments: tuple[Attachment, ...]) -> list[dict[str, Any]]:
        """Add images, PDFs and text files as native blocks (T3 ``buildAntigravityPrompt``).

        Args:
            text: The user's message.
            attachments: The turn's files.

        Returns:
            The text block with the file paths, then the native blocks.
        """
        blocks = [attachment_text(text, attachments)]
        capabilities = self._prompt_capabilities()
        total = 0
        for item in attachments:
            mime_type = item.mime_type.split(";", 1)[0].strip().lower()
            image = mime_type in _IMAGE_TYPES and capabilities.get("image") is True
            pdf = mime_type == "application/pdf"
            text_file = not pdf and _is_text_file(item, mime_type)
            if not image and not ((pdf or text_file) and capabilities.get("embeddedContext") is True):
                continue
            size = item.path.stat().st_size
            limit = _MAX_TOTAL_ATTACHMENT_BYTES if image or pdf else _MAX_TEXT_ATTACHMENT_BYTES
            if size > limit or total + size > _MAX_TOTAL_ATTACHMENT_BYTES:
                if image:
                    raise OSError(f"the image {item.name} is too large for Antigravity")
                continue
            uri = item.path.resolve().as_uri()
            if pdf:
                total += size
                blocks.append(
                    {"type": "resource_link", "uri": uri, "name": item.name, "mimeType": mime_type, "size": size}
                )
                continue
            data = item.path.read_bytes()
            if image:
                total += len(data)
                blocks.append({"type": "image", "data": base64.b64encode(data).decode(), "mimeType": mime_type})
                continue
            decoded = _decode_text(data)
            if decoded is not None and len(data) <= limit:
                total += len(data)
                blocks.append({"type": "resource", "resource": {"uri": uri, "mimeType": mime_type, "text": decoded}})
        return blocks

    async def list_models(self, account_env: Mapping[str, str] | None = None) -> list[ProviderModel]:
        """Read the models, and keep the commands that the same session reported.

        Args:
            account_env: The variables of the account, or ``None`` for the first one.

        Returns:
            The models.
        """
        stamp = await asyncio.to_thread(version_stamp, PROVIDER, self._account)
        models = await super().list_models(account_env)
        if self._commands.rows:
            remember(PROVIDER, self._account, None, self._commands.rows, stamp)
        return models

    async def steer(self, text: str) -> bool:
        """Send the message as another prompt, which agy 1.5.0 and later read as a steer.

        Args:
            text: The message.

        Returns:
            Whether the running turn took it.
        """
        if self._woken is not None:
            return await self._woken.steer(text)
        agent = self._init.get("agentInfo")
        version = _VERSION.match(str(agent.get("version") or "").strip()) if isinstance(agent, dict) else None
        if version is None or tuple(int(part) for part in version.groups()) < _PROMPT_STEERING_RELEASE:
            return False
        return await self.steer_with_prompt(text)


class _AntigravityFactory(AcpProviderFactory):
    """The ``PROVIDER`` hooks, without the hook that starts the CLI for its commands."""

    # A signed-out ``agy acp`` opens a browser sign-in, so only a chat turn or a model listing that the user
    # started can report the commands.
    list_commands = None
    # ``agy`` also runs a command that it finds inside a prompt, so quoted messages need marks.
    commands_anywhere = True

    async def list_account_models(self, account: str | None) -> list[ProviderModel]:
        """Return the models that the sign-in of one account gives.

        Args:
            account: The account, or ``None`` for the default.

        Returns:
            The models. An added account with no sign-in gives ``SignedOutModels`` and starts nothing.
        """
        env = await asyncio.to_thread(listing_env, self.provider_id, account)
        folder = kept_clis.account_folder(self.provider_id, env)
        if folder and await asyncio.to_thread(antigravity_sign_in.token_file, Path(folder) / _APP_DATA_DIR) is None:
            return SignedOutModels()
        session = AntigravityChatProvider()
        session.use_account(folder)
        return await session.list_models()


PROVIDER = _AntigravityFactory(AntigravityChatProvider, "Antigravity")
