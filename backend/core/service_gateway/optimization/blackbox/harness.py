"""Harness catalog: how each coding agent is installed, pointed at the gateway and run.

A harness is the program that turns a model into a coding agent — Pi,
Codex, OpenCode, Prime Agent, or a user-supplied command. Every entry
knows the file its instructions live in (that file is the text under
optimization), how to install itself, the config that routes its model
calls to Skynet's gateway, the command that runs one case headlessly, and
how to read the agent's final answer and token usage out of its output.
Model routing is gateway-only: a sandbox sees the run's gateway key, never
a provider key. Each built-in CLI lives in its own :mod:`.harnesses` module;
this module keeps the MCP harness list and re-exports the old names.
"""

from __future__ import annotations

import json
import shlex
from pathlib import PurePosixPath

from ....config import with_legacy_env
from ....models.blackbox import (
    BLACKBOX_HARNESS_ANTIGRAVITY_SDK,
    BLACKBOX_HARNESS_CLINE,
    BLACKBOX_HARNESS_CODE_PUPPY,
    BLACKBOX_HARNESS_CODEX,
    BLACKBOX_HARNESS_DEERFLOW,
    BLACKBOX_HARNESS_EVE,
    BLACKBOX_HARNESS_FABRIC,
    BLACKBOX_HARNESS_GOOSE,
    BLACKBOX_HARNESS_GROK_BUILD,
    BLACKBOX_HARNESS_HERMES,
    BLACKBOX_HARNESS_KIMI_CODE,
    BLACKBOX_HARNESS_OPENCODE,
    BLACKBOX_HARNESS_OPENCODE_V2,
    BLACKBOX_HARNESS_OPENHANDS,
    BLACKBOX_HARNESS_OPENHANDS_SDK,
    BLACKBOX_HARNESS_QWEN_CODE,
)
from .harnesses import REGISTRY, HarnessSpec
from .harnesses.base import _GUARD_CODEX_COPY as _GUARD_CODEX_COPY
from .harnesses.base import _GUARD_PI_ARG as _GUARD_PI_ARG
from .harnesses.base import _PROMPT_ARG as _PROMPT_ARG
from .harnesses.base import ANSWER_FILE as ANSWER_FILE
from .harnesses.base import ENV_ANSWER_FILE as ENV_ANSWER_FILE
from .harnesses.base import ENV_API_KEY as ENV_API_KEY
from .harnesses.base import ENV_GATEWAY_URL as ENV_GATEWAY_URL
from .harnesses.base import ENV_HARNESS_DIR as ENV_HARNESS_DIR
from .harnesses.base import ENV_MODEL as ENV_MODEL
from .harnesses.base import ENV_PROMPT_FILE as ENV_PROMPT_FILE
from .harnesses.base import ENV_REASONING_EFFORT as ENV_REASONING_EFFORT
from .harnesses.base import PROMPT_FILE as PROMPT_FILE
from .harnesses.base import PROVIDER as PROVIDER
from .harnesses.base import GatewayConfig as GatewayConfig
from .harnesses.base import HarnessLaunch as HarnessLaunch
from .harnesses.base import OutputParser as OutputParser
from .harnesses.base import Usage as Usage
from .harnesses.base import _base_env as _base_env
from .harnesses.base import _npm_install as _npm_install
from .harnesses.base import _version_check as _version_check
from .harnesses.codex import CODEX_VERSION as CODEX_VERSION
from .harnesses.codex import _codex_launch as _codex_launch
from .harnesses.opencode import OPENCODE_VERSION as OPENCODE_VERSION
from .harnesses.opencode import _opencode_launch as _opencode_launch
from .harnesses.pi import _PI_PATH as _PI_PATH
from .harnesses.pi import _PI_PREFIX as _PI_PREFIX
from .harnesses.pi import _PI_THINKING_LEVELS as _PI_THINKING_LEVELS
from .harnesses.pi import PI_PACKAGE as PI_PACKAGE
from .harnesses.pi import PI_THINKING_LEVEL as PI_THINKING_LEVEL
from .harnesses.pi import PI_VERSION as PI_VERSION
from .harnesses.pi import _pi_install as _pi_install
from .harnesses.pi import _pi_launch as _pi_launch
from .harnesses.pi import _pi_models_json as _pi_models_json
from .harnesses.prime import _PRIME_AGENT_DIR as _PRIME_AGENT_DIR
from .harnesses.prime import PRIME_AGENT_IMAGE_KERNEL as PRIME_AGENT_IMAGE_KERNEL
from .harnesses.prime import PRIME_AGENT_TARBALL as PRIME_AGENT_TARBALL
from .harnesses.prime import PRIME_AGENT_VERSION as PRIME_AGENT_VERSION
from .harnesses.prime import _prime_agent_install as _prime_agent_install
from .harnesses.prime import _prime_agent_launch as _prime_agent_launch

# The catalog harnesses that load the [proposer] MCP servers from the relay
# urls in their generated config. Any other harness would run without the
# tools the file lists, so its launch stops (SKY-610, SKY-618, SKY-619, SKY-620, SKY-621).
MCP_HARNESSES = (
    BLACKBOX_HARNESS_CODEX,
    BLACKBOX_HARNESS_OPENCODE,
    BLACKBOX_HARNESS_OPENCODE_V2,
    BLACKBOX_HARNESS_QWEN_CODE,
    BLACKBOX_HARNESS_CLINE,
    BLACKBOX_HARNESS_KIMI_CODE,
    BLACKBOX_HARNESS_OPENHANDS,
    BLACKBOX_HARNESS_HERMES,
    BLACKBOX_HARNESS_GOOSE,
    BLACKBOX_HARNESS_OPENHANDS_SDK,
    BLACKBOX_HARNESS_ANTIGRAVITY_SDK,
    BLACKBOX_HARNESS_DEERFLOW,
    BLACKBOX_HARNESS_EVE,
    BLACKBOX_HARNESS_FABRIC,
    BLACKBOX_HARNESS_CODE_PUPPY,
    BLACKBOX_HARNESS_GROK_BUILD,
)


def harness_step_mcp_unsupported(name: str) -> str:
    """Explain that a harness proposer step cannot load the ``[proposer] mcp`` servers in v1 (SKY-1090).

    Args:
        name: The harness id, such as ``pi``.

    Returns:
        The message, which names the cause and the fix.
    """
    return (
        f"The {name} proposer harness runs as one sandbox step, and that step cannot load "
        "the [proposer] mcp servers yet. Remove [proposer] mcp from ascent.toml to run it."
    )


def reads_harness_dir(spec: HarnessSpec) -> bool:
    """Tell whether a harness launch reads its files from ``$APP_HARNESS_DIR``, so it can run as a harness step.

    The step writes the launch files under ``$APP_HARNESS_DIR`` (SKY-1090). A launch that still reads them from
    its working directory would start with no config, so every step of a paid run would fail. Each harness
    turns on here by itself when its launch moves to the folder.

    Args:
        spec: The registered harness.

    Returns:
        True when the launch's run command names ``$APP_HARNESS_DIR``.
    """
    launch = spec.launch("model", GatewayConfig(url="http://gateway.invalid", api_key="key"), reasoning_effort=None)
    return ENV_HARNESS_DIR in launch.run_command


def harness_step_unsupported(name: str) -> str:
    """Explain that a registered harness cannot run as a harness step yet (SKY-1090).

    Args:
        name: The harness id, such as ``aider``.

    Returns:
        The message, which names the cause and the fix.
    """
    ready = [spec_id for spec_id, spec in REGISTRY.items() if reads_harness_dir(spec)]
    return (
        f"The {name} proposer harness cannot run as a harness step yet, because it does not read its config "
        f"from ${ENV_HARNESS_DIR}. Use one of these harnesses: {', '.join(ready)}, or [proposer] entry in ascent.toml."
    )


# The slots that the step writer fills from the box environment. The launch gets the parent's gateway URL and
# key; the box reaches the model through its own proxy URL and key, and the step log must never hold a key.
_KEY_SLOT = f"@@{ENV_API_KEY}@@"
_URL_SLOT = f"@@{ENV_GATEWAY_URL}@@"
# The proposer step sets these itself, so the launch values (built for the per-case bridge) must not win.
_STEP_OWNED_ENV = frozenset(
    with_legacy_env(dict.fromkeys((ENV_MODEL, ENV_GATEWAY_URL, ENV_API_KEY, ENV_PROMPT_FILE, ENV_ANSWER_FILE), ""))
)


def build_launch(
    spec: HarnessSpec,
    model: str,
    gateway: GatewayConfig,
    effort: str | None,
    subscription_cli: str | None = None,
    mcp_servers: tuple[str, ...] = (),
) -> HarnessLaunch:
    """Build one harness launch for a proposer step.

    Args:
        spec: The registered harness.
        model: The model id. It stays as the run names it: the step exports the same id as ``ASCENT_MODEL``,
            which the harness config selects and the box's model proxy checks.
        gateway: The gateway URL and key that the launch config names.
        effort: The run's reasoning effort, or ``None`` for the harness default.
        subscription_cli: The proposer's CLI subscription, or ``None``. With ``codex``, the codex launch uses the
            box's login copy of the ChatGPT subscription instead of the gateway (SKY-1218).
        mcp_servers: MCP server names the box's relay serves at ``/v1/mcp/<name>``, such as the account's
            connectors (SKY-1236). Only a harness in :data:`MCP_HARNESSES` gets them; any other harness runs
            without them.

    Returns:
        The launch, with ``spec.protected_env`` on top of its env.

    Raises:
        ValueError: When ``subscription_cli`` is ``codex`` and the harness is not codex.
    """
    if subscription_cli == "codex":
        if spec.id != BLACKBOX_HARNESS_CODEX:
            raise ValueError(f"The codex subscription needs the codex harness, not {spec.id}.")
        launch = spec.launch(model, gateway, reasoning_effort=effort, subscription=True)
    elif mcp_servers and spec.id in MCP_HARNESSES:
        launch = spec.launch(model, gateway, reasoning_effort=effort, mcp_servers=mcp_servers)
    else:
        launch = spec.launch(model, gateway, reasoning_effort=effort)
    return HarnessLaunch(
        instructions_file=launch.instructions_file,
        run_command=launch.run_command,
        parse_output=launch.parse_output,
        install_command=launch.install_command,
        files=dict(launch.files),
        env={**launch.env, **spec.protected_env},
    )


def _with_relay_config(command: str, files: dict[str, str], gateway: GatewayConfig) -> str:
    """Return shell that writes the launch files under ``$APP_HARNESS_DIR`` and then runs ``command``.

    The gateway key and URL in the file text become slots, and the writer fills them from the box's
    ``ASCENT_MODEL_KEY`` and ``ASCENT_MODEL_URL`` at run time, so the files reach the box's model proxy and
    the script holds no key.

    Args:
        command: The harness command to run after the files exist.
        files: Launch files, keyed by paths relative to ``$APP_HARNESS_DIR``.
        gateway: The gateway URL and key that the file text names.

    Returns:
        The shell, or ``command`` alone when there are no files.

    Raises:
        ValueError: When a file path is absolute or leaves the harness folder.
    """
    if not files:
        return command
    slotted: dict[str, str] = {}
    for name, text in files.items():
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"Harness file '{name}' must be a relative path inside ${ENV_HARNESS_DIR}.")
        if gateway.api_key:
            text = text.replace(gateway.api_key, _KEY_SLOT)
        if gateway.url:
            text = text.replace(gateway.url, _URL_SLOT)
        slotted[name] = text
    writer = (
        "import json,os,pathlib,sys\n"
        f"root=pathlib.Path(os.environ[{ENV_HARNESS_DIR!r}])\n"
        "for name,text in json.loads(sys.argv[1]).items():\n"
        "    path=root/name\n"
        "    path.parent.mkdir(parents=True,exist_ok=True)\n"
        f"    text=text.replace({_KEY_SLOT!r},os.environ.get({ENV_API_KEY!r},''))"
        f".replace({_URL_SLOT!r},os.environ.get({ENV_GATEWAY_URL!r},''))\n"
        "    path.write_text(text,encoding='utf-8')\n"
    )
    # The writer is its own line, so its failure stops the script whatever operators the command uses.
    return f"python3 -I -c {shlex.quote(writer)} {shlex.quote(json.dumps(slotted))} || exit $?\n{command}"


# The output formats whose stream says why the model stopped. Pi gives ``stopReason`` on ``message_end`` and
# OpenCode gives the AI SDK finish ``reason`` on ``step_finish``. Codex has no stop reason; it fails the turn with
# an "Incomplete response" error that names ``max_output_tokens`` (SKY-1170, SKY-1222).
_CUT_FORMATS = frozenset({"pi", "opencode", "codex"})
CUT_REPLY = "The model's reply was cut at its output limit, so it is not a finished answer."
# Runs in the box on the harness's whole output, because the step result may keep only its end. It reads bytes
# and skips any line it cannot parse (bad UTF-8, deep nesting), so a harness that exited 0 is never failed by it.
_CUT_CHECK = f"""import json,sys
fmt=sys.argv[1]
cut=False
for line in sys.stdin.buffer:
    try:
        event=json.loads(line)
    except Exception:
        continue
    if not isinstance(event,dict):
        continue
    kind=event.get("type")
    if fmt=="pi" and kind=="message_end":
        message=event.get("message")
        if isinstance(message,dict) and message.get("role")=="assistant":
            cut=message.get("stopReason")=="length"
    elif fmt=="opencode" and kind=="step_finish":
        part=event.get("part")
        cut=isinstance(part,dict) and part.get("reason")=="length"
    elif fmt=="codex" and kind in ("turn.completed","turn.failed"):
        error=event.get("error")
        message=str(error.get("message") if isinstance(error,dict) else error or "")
        cut=kind=="turn.failed" and "max_output_tokens" in message
if cut:
    print({CUT_REPLY!r},file=sys.stderr)
    sys.exit(1)
"""


def step_limit_line(timeout_seconds: float) -> str:
    """Name the step's time limit in one prompt line, so the agent can plan to finish inside it (SKY-1222).

    Args:
        timeout_seconds: The step's time limit in seconds.

    Returns:
        The line, with a blank line before it.
    """
    return (
        f"\n\nStep limit: {max(0, int(timeout_seconds))} seconds. The step stops at this limit, so finish before it.\n"
    )


def _with_cut_check(command: str, output_format: str) -> str:
    """Return shell that runs ``command`` and fails when the model's output limit cut its last reply.

    The output still streams to stdout through ``tee``. The command runs in a subshell, so its own ``exit``
    still reaches the check, and its exit code stays the step's exit code when it fails.

    Args:
        command: The harness command.
        output_format: The harness output format.

    Returns:
        The shell, or ``command`` alone when the format does not say why the model stopped.
    """
    if output_format not in _CUT_FORMATS:
        return command
    return (
        "_app_reply=$(mktemp) && _app_status=$(mktemp) || exit 1\n"
        f'{{ (\n{command}\n); echo $? > "$_app_status"; }} | tee "$_app_reply"\n'
        '_app_code=$(cat "$_app_status")\n'
        '[ "$_app_code" = 0 ] || exit "${_app_code:-1}"\n'
        f'python3 -I -c {shlex.quote(_CUT_CHECK)} {shlex.quote(output_format)} < "$_app_reply"'
    )


def _escape(value: str) -> str:
    """Escape ``value`` for use inside a double-quoted shell word.

    Args:
        value: The raw text.

    Returns:
        The text with backslash, double quote, dollar and backtick escaped.
    """
    for char in ("\\", '"', "$", "`"):
        value = value.replace(char, "\\" + char)
    return value


def _env_value(value: str, gateway: GatewayConfig) -> str:
    """Quote one env value for ``export`` and point its gateway key and URL at the box variables.

    Args:
        value: The launch env value.
        gateway: The gateway URL and key that the value may name.

    Returns:
        A double-quoted shell word.
    """
    value = _escape(value)
    if gateway.api_key:
        value = value.replace(_escape(gateway.api_key), f"${{{ENV_API_KEY}}}")
    if gateway.url:
        value = value.replace(_escape(gateway.url), f"${{{ENV_GATEWAY_URL}}}")
    return f'"{value}"'


def harness_entry(
    spec: HarnessSpec,
    model: str,
    gateway: GatewayConfig,
    effort: str | None,
    subscription_cli: str | None = None,
    mcp_servers: tuple[str, ...] = (),
    timeout_seconds: float | None = None,
) -> str:
    """Turn a registered harness into the shell entry of one proposer step (SKY-1090).

    ``loop_tools.FileProposer`` runs the entry as one committed ``run_command`` step in the repository root.
    The step sets ``APP_HARNESS_DIR`` (a folder under the step's lab folder, so no config enters the tree),
    ``ASCENT_TASK`` (the task file), ``ASCENT_MODEL`` and, in a protected box, ``ASCENT_MODEL_KEY`` through the
    step env. The entry then does this, in order:

    1. Stops when ``APP_HARNESS_DIR`` is not set.
    2. Keeps the box's ``ASCENT_MODEL_URL`` (the guest model proxy) or falls back to ``gateway.url``.
    3. Exports the launch env, with the gateway key and URL replaced by ``$ASCENT_MODEL_KEY`` and
       ``$ASCENT_MODEL_URL``. The variables that the step owns are not exported.
    4. Runs the install command and stops on its failure.
    5. Adds the step's time limit to the task file, when the step has one (SKY-1222).
    6. Writes the launch files under ``$APP_HARNESS_DIR`` with the box URL and key, then runs ``run_command``.
    7. Fails when the model's output limit cut the last reply, for the formats that say so (SKY-1222).

    The step log keeps the script, so the script never holds ``gateway.api_key``.

    Args:
        spec: The registered harness.
        model: The model id.
        gateway: The gateway URL and key that the launch names. Only the URL can appear in the script.
        effort: The run's reasoning effort, or ``None`` for the harness default.
        subscription_cli: The proposer's CLI subscription, or ``None``; see :func:`build_launch`.
        mcp_servers: MCP server names the box's relay serves; see :func:`build_launch`.
        timeout_seconds: The step's time limit in seconds, or ``None`` to add no limit line to the task.

    Returns:
        The shell script.

    Raises:
        ValueError: When the gateway key would appear in the script, or a launch file path leaves the folder.
    """
    launch = build_launch(spec, model, gateway, effort, subscription_cli, mcp_servers)
    lines = [
        f': "${{{ENV_HARNESS_DIR}:?the proposer step must set {ENV_HARNESS_DIR}}}"',
        f'export {ENV_GATEWAY_URL}="${{{ENV_GATEWAY_URL}:-{_escape(gateway.url)}}}"',
    ]
    lines += [
        f"export {name}={_env_value(value, gateway)}"
        for name, value in launch.env.items()
        if name not in _STEP_OWNED_ENV
    ]
    if launch.install_command:
        lines.append(f"{{ {launch.install_command}; }} || exit $?")
    if timeout_seconds is not None:
        lines.append(f'printf %s {shlex.quote(step_limit_line(timeout_seconds))} >> "${ENV_PROMPT_FILE}" || exit $?')
    lines.append(
        _with_cut_check(_with_relay_config(launch.run_command, dict(launch.files), gateway), spec.output_format)
    )
    script = "\n".join(lines) + "\n"
    if gateway.api_key and gateway.api_key in script:
        raise ValueError(f"The {spec.id} launch puts the gateway key in its command; it must read ${ENV_API_KEY}.")
    return script
