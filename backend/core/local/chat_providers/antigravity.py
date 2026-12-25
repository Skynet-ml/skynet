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
change the user's own agy settings; the profile links the user's skills,
rules and instructions from ``~/.gemini``. The profile also holds the chat's
own sign-in: ``AGY_ACP_FORCE_FILE_STORAGE`` makes agy keep it in a file there,
not in the user's keyring. T3 sets ``SSH_CONNECTION`` for that; Skynet does not.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from core.config import settings
from core.local.chat_providers import antigravity_sign_in
from core.local.chat_providers.acp import (
    AUTH_REQUIRED,
    AcpChatProvider,
    AcpError,
    AcpProviderFactory,
    Disposition,
    InputForm,
    acp_disposition,
    attachment_text,
    plan_status,
    prompt_usage,
)
from core.local.chat_providers.base import (
    Attachment,
    ChatMode,
    InputOption,
    InputQuestion,
    McpEndpoint,
    PlanStep,
    ProviderModel,
    SessionConfig,
    ToolKind,
    UsageUpdated,
)
from core.local.cli_commands import remember, version_stamp

logger = logging.getLogger(__name__)

_APP_DATA_DIR = "antigravity-acp"
_REQUEST_SECONDS = 60.0
# The user signs in inside these requests; ten minutes is also the limit of the sign-ins under Settings.
# It applies to each of the three requests of ``_OPENING``, so an opening can take 30 minutes at most.
_SIGN_IN_SECONDS = 600.0
_OPENING = frozenset({"initialize", "authenticate", "session/new"})
# T3 ANTIGRAVITY_LINKED_CONFIG_ENTRIES: what the private profile borrows from ~/.gemini.
_LINKED_DIRECTORIES = ("config/skills", "antigravity-cli/skills", "config/rules")
_SESSION_MODES = {
    ChatMode.SUPERVISED: "default",
    ChatMode.AUTO_ACCEPT_EDITS: "auto_edit",
    ChatMode.AUTO: "auto",
    ChatMode.FULL_ACCESS: "yolo",
}
_LINKED_FILES = ("AGENTS.md", "GEMINI.md", "config/skills.json", "config/mcp_config.json")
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


def _profile_dir() -> Path:
    """Return the private agy profile folder, made with mode 0700.

    Returns:
        ``<local_state_dir or temp>/chat-providers/antigravity``.
    """
    root = Path(settings.local_state_dir or tempfile.gettempdir())
    profile = root / "chat-providers" / "antigravity"
    for folder in (profile, profile / _APP_DATA_DIR):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
    # T3 writes the same file so agy signs in with the user's Google account without asking.
    (profile / _APP_DATA_DIR / "settings.json").write_text(json.dumps({"auth": {"type": "oauth-personal"}}))
    return profile


def _link(source: Path, target: Path, directory: bool) -> None:
    """Point ``target`` at ``source``, or remove the link when the source is gone (T3 ``linkAntigravityUserConfig``).

    Args:
        source: The entry in ``~/.gemini``.
        target: The entry in the private profile.
        directory: Whether the entry is a folder.
    """
    try:
        exists = source.is_dir() if directory else source.is_file()
        if target.is_symlink():
            if exists and target.readlink() == source:
                return
            target.unlink()
        elif target.is_dir() and not any(target.iterdir()):
            target.rmdir()
        elif target.is_file() and target.stat().st_size == 0:
            target.unlink()
        if exists and not target.exists():
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.symlink_to(source, target_is_directory=directory)
    except OSError as exc:
        logger.warning("could not link the agy profile entry %s: %s", target.name, exc.strerror)


def _link_user_config(profile: Path) -> None:
    """Link the user's agy skills, rules and instructions into the private profile.

    Args:
        profile: The private profile folder.
    """
    user = Path.home() / ".gemini"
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


class AntigravityChatProvider(AcpChatProvider):
    """One chat session on ``agy acp``."""

    provider_id = "antigravity"
    capabilities = AcpChatProvider.capabilities | {"auto_review", "steer", "todo_list"}
    probes_model_efforts = True
    # T3 sessionModeForPolicy: agy's ``mode`` option carries the permission policy, so plan mode does not restore it.
    sets_policy_mode = True
    binary = "agy"
    resume_method = "resume"
    mcp_over_http = True
    # T3 AntigravityAdapter: agy takes HTTP MCP entries without advertising mcpCapabilities.http.
    accepts_unadvertised_http_mcp = True
    auth_method = "oauth-personal"
    opening_seconds = _SIGN_IN_SECONDS
    reopens = True

    def __init__(self, binary: str | None = None) -> None:
        """Prepare the session.

        Args:
            binary: The agy binary; ``None`` finds it on this host.
        """
        super().__init__(binary)
        self._profile = _profile_dir()
        self._mcp_name = ""

    def launch_args(self) -> list[str]:
        """Return the ``agy acp`` arguments with the private profile.

        Returns:
            The arguments.
        """
        _link_user_config(self._profile)
        return ["acp", "--gemini-dir", str(self._profile), "--app-data-dir", _APP_DATA_DIR]

    def launch_env(self) -> dict[str, str]:
        """Return the allow-listed environment with T3's agy variables.

        Returns:
            The environment.
        """
        return {
            **super().launch_env(),
            "GEMINI_HOME": str(self._profile),
            "AGY_ACP_FORCE_FILE_STORAGE": "1",
            "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
        }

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

        A user's own message may start agy signed out: the user then signs in.

        Args:
            config: The session config.

        Raises:
            AcpError: When agy must not start, or the session does not open.
        """
        sign_in = antigravity_sign_in.SIGN_IN
        if not config.subagent:
            await super()._open_session(config)
            return
        self.opening_seconds = AcpChatProvider.opening_seconds
        async with sign_in.subagent_start:
            if not sign_in.proven:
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
        sign_in = antigravity_sign_in.SIGN_IN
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
        opening = not self._interrupting and not self._prompting
        await super().interrupt()
        if opening:
            await self.close()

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

    async def list_models(self) -> list[ProviderModel]:
        """Read the models, and keep the commands that the same session reported.

        Returns:
            The models.
        """
        stamp = await asyncio.to_thread(version_stamp, PROVIDER)
        models = await super().list_models()
        if self._commands.rows:
            remember(PROVIDER, "", None, self._commands.rows, stamp)
        return models

    async def steer(self, text: str) -> bool:
        """Send the message as another prompt, which agy 1.5.0 and later read as a steer.

        Args:
            text: The message.

        Returns:
            Whether the running turn took it.
        """
        agent = self._init.get("agentInfo")
        version = _VERSION.match(str(agent.get("version") or "").strip()) if isinstance(agent, dict) else None
        if version is None or tuple(int(part) for part in version.groups()) < _PROMPT_STEERING_RELEASE:
            return False
        return self.steer_with_prompt(text)


class _AntigravityFactory(AcpProviderFactory):
    """The ``PROVIDER`` hooks, without the hook that starts the CLI for its commands."""

    # A signed-out ``agy acp`` opens a browser sign-in, so only a chat turn or a model listing that the user
    # started can report the commands.
    list_commands = None
    # ``agy`` also runs a command that it finds inside a prompt, so quoted messages need marks.
    commands_anywhere = True


PROVIDER = _AntigravityFactory(AntigravityChatProvider, "Antigravity")
