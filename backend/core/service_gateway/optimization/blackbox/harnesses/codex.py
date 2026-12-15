"""Codex CLI harness (``@openai/codex``).

The harness has two modes. The gateway mode sends every model call through
Skynet's metered gateway. The subscription mode (SKY-1218) is for the Mac
app: Codex signs in with the user's ChatGPT login from its login folder
(``core.local.cli_login_folders``), which the run mounts at ``/home/user``.
That mode has no gateway provider and no key.
"""

from __future__ import annotations

import json
import shlex
from urllib.parse import quote

from .....config import with_legacy_env
from .....exceptions import ServiceError
from .....models.blackbox import BLACKBOX_HARNESS_CODEX
from ..harness_bridge import parse_codex_output
from . import HarnessSpec, register
from .base import (
    _GUARD_CODEX_COPY,
    _PROMPT_ARG,
    ANSWER_FILE,
    CLI_MODEL_ARG,
    ENV_ANSWER_FILE,
    ENV_API_KEY,
    ENV_MODEL,
    ENV_PROMPT_FILE,
    PROMPT_FILE,
    PROVIDER,
    GatewayConfig,
    HarnessLaunch,
    _base_env,
    _npm_install,
)

CODEX_VERSION = "0.153.0"
# The named ``ReasoningEffort`` levels that Codex 0.153.0 sends unchanged
# (codex-rs/protocol/src/openai_models.rs). ``ultra`` and ``persistent`` are
# left out: ``reasoning_effort_for_request`` in codex-rs/core/src/client.rs
# swaps them for another level or for ``disabled``.
CODEX_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# Codex 0.153.0 waits 30 s for an MCP server to start and list its tools. The
# relay adds a hop to the parent, so each server gets more time.
_MCP_STARTUP_TIMEOUT_SEC = 60
# ``cli_login_folders.GUEST_HOME``, where the run mounts the login-folder copy.
# A copy, not an import: that module pulls in the sandbox providers, which
# the harness registry must not load. A test keeps the two equal.
GUEST_HOME = "/home/user"
# The login folder's own Codex home. Its ``config.toml`` keeps the file
# credential store that the sign-in wrote, so the run passes its settings as
# ``-c`` overrides, which win over every config layer.
CODEX_LOGIN_HOME = f"{GUEST_HOME}/.codex"
# The sign-in installed ``codex`` here; a subscription run uses that binary.
CODEX_LOGIN_BIN_DIR = f"{GUEST_HOME}/.local/bin"
_MISSING_LOGIN_BINARY = (
    "Codex is not in the sandbox. Sign in to Codex in the Mac app, so the run can mount your login folder."
)


def _codex_launch(
    model: str,
    gateway: GatewayConfig,
    *,
    reasoning_effort: str | None = None,
    mcp_servers: tuple[str, ...] = (),
    subscription: bool = False,
) -> HarnessLaunch:
    """Build the launch for Codex CLI (``@openai/codex``).

    Args:
        model: Target model id.
        gateway: Gateway URL and key.
        reasoning_effort: The user's effort for the model, or ``None`` for Codex's default.
        mcp_servers: The ``[proposer]`` MCP server names. Each gets the gateway's
            ``/mcp/<name>`` url, which the box's proxy relays with its own token,
            so Codex never holds the real url or a secret (SKY-610).
        subscription: Sign in with the ChatGPT login in the mounted login folder,
            not through the gateway; see :func:`_codex_subscription_launch`.

    Returns:
        The launch.

    Raises:
        ServiceError: When ``reasoning_effort`` is not in :data:`CODEX_EFFORTS`,
            or a subscription launch names MCP servers.
    """
    if reasoning_effort and reasoning_effort not in CODEX_EFFORTS:
        raise ServiceError(
            f"The Codex harness does not support the effort level {reasoning_effort!r}. "
            f"Supported levels: {', '.join(CODEX_EFFORTS)}."
        )
    if subscription:
        return _codex_subscription_launch(model, reasoning_effort=reasoning_effort, mcp_servers=mcp_servers)
    # The gateway prices only function and custom tools; without these settings
    # Codex also sends tool_search and web_search tools, and the gateway rejects them.
    # The retries stay 0 for metering (SKY-1170, from b4be35aee, PR #401). The gateway
    # meters each physical attempt and must see no hidden retries. A Codex retry after
    # a dropped stream or a timeout sends a second paid request while the first can
    # still run and bill, and a retry of a 424 "usage_pending" cannot pass.
    config_toml = (
        f"model = {json.dumps(model)}\n"
        f'model_provider = "{PROVIDER}"\n'
        + (f"model_reasoning_effort = {json.dumps(reasoning_effort)}\n" if reasoning_effort else "")
        + 'web_search = "disabled"\n'
        "\n"
        f"[model_providers.{PROVIDER}]\n"
        'name = "Model gateway"\n'
        f"base_url = {json.dumps(gateway.url)}\n"
        f'env_key = "{ENV_API_KEY}"\n'
        'wire_api = "responses"\n'
        "request_max_retries = 0\n"
        "stream_max_retries = 0\n"
        "supports_websockets = false\n"
        "\n"
        "[features]\n"
        "multi_agent = false\n"
    )
    for name in mcp_servers:
        url = f"{gateway.url}/mcp/{quote(name, safe='')}"
        # ``required`` makes ``codex exec`` exit with an error when the server
        # does not start, so a run never goes on without the server's tools.
        config_toml += (
            f"\n[mcp_servers.{json.dumps(name)}]\n"
            f"url = {json.dumps(url)}\n"
            "required = true\n"
            f"startup_timeout_sec = {_MCP_STARTUP_TIMEOUT_SEC}\n"
        )
    return HarnessLaunch(
        instructions_file="AGENTS.md",
        install_command=_npm_install("codex", "@openai/codex", CODEX_VERSION),
        files={".app/codex/config.toml": config_toml},
        run_command=(
            f"{_GUARD_CODEX_COPY}"
            # Codex skips a new hooks.json hook until it is trusted, so the guard
            # needs the trust flag; without the guard no repository hook gets it.
            'CODEX_HOME="$APP_HARNESS_DIR/.app/codex" codex exec --skip-git-repo-check '
            # The sandbox run still sent web_search with only the config setting
            # (SKY-529 check 8); a -c override wins over every config layer.
            "-c 'web_search=\"disabled\"' -c features.multi_agent=false "
            "${APP_GUARD_CODEX:+--dangerously-bypass-hook-trust} "
            f"--dangerously-bypass-approvals-and-sandbox --json {_PROMPT_ARG}"
        ),
        env=_base_env(model, gateway),
        parse_output=parse_codex_output,
    )


def _codex_subscription_launch(
    model: str, *, reasoning_effort: str | None, mcp_servers: tuple[str, ...]
) -> HarnessLaunch:
    """Build the Codex launch that uses the ChatGPT login in the mounted login folder (SKY-1218).

    ``CODEX_HOME`` is the login folder's ``.codex``. The run mounts a private
    copy of the master folder there, and deletes the copy when the sandbox
    ends, so the refusal hook that the guard copies in never reaches the
    master. The launch runs the ``codex`` that the sign-in installed in that
    copy, and installs nothing. It has no gateway provider, and its env has no gateway
    key and no OpenAI key: ``forced_login_method`` makes Codex use the
    ChatGPT login only.

    Args:
        model: The run's model id. The launch passes it only as ``ASCENT_MODEL``: it is the run's routed
            optimization model, which a ChatGPT plan does not offer. Codex runs the proposer's picked
            ``APP_CLI_MODEL``, or its own default model with no pick (SKY-1190).
        reasoning_effort: The checked effort level, or ``None`` for Codex's default.
        mcp_servers: Must be empty. The MCP relay is a gateway path, and this mode has no gateway.

    Returns:
        The launch.

    Raises:
        ServiceError: When ``mcp_servers`` is not empty.
    """
    if mcp_servers:
        raise ServiceError(
            "The Codex harness cannot load [proposer] mcp servers with a ChatGPT subscription. "
            "Remove [proposer] mcp from ascent.toml, or use a managed or BYOK model."
        )
    overrides = [
        'forced_login_method="chatgpt"',
        'web_search="disabled"',
        "features.multi_agent=false",
    ]
    if reasoning_effort:
        overrides.append(f"model_reasoning_effort={json.dumps(reasoning_effort)}")
    flags = " ".join(f"-c {shlex.quote(item)}" for item in overrides)
    return HarnessLaunch(
        instructions_file="AGENTS.md",
        install_command=(
            f"[ -x {CODEX_LOGIN_BIN_DIR}/codex ] || {{ echo {shlex.quote(_MISSING_LOGIN_BINARY)} >&2; exit 1; }}"
        ),
        run_command=(
            f'[ -z "$APP_GUARD_CODEX" ] || cp "$APP_GUARD_CODEX" {CODEX_LOGIN_HOME}/hooks.json || exit 1; '
            # The login copy's bin folder goes last on PATH, so it never shadows the box's own commands.
            f'CODEX_HOME={CODEX_LOGIN_HOME} PATH="$PATH:{CODEX_LOGIN_BIN_DIR}" '
            f"{CODEX_LOGIN_BIN_DIR}/codex exec --skip-git-repo-check {flags} {CLI_MODEL_ARG} "
            "${APP_GUARD_CODEX:+--dangerously-bypass-hook-trust} "
            f"--dangerously-bypass-approvals-and-sandbox --json {_PROMPT_ARG}"
        ),
        env=with_legacy_env(
            {
                ENV_MODEL: model,
                ENV_PROMPT_FILE: PROMPT_FILE,
                ENV_ANSWER_FILE: ANSWER_FILE,
                "CI": "1",
                "NO_COLOR": "1",
            }
        ),
        parse_output=parse_codex_output,
    )


SPEC = register(
    HarnessSpec(
        id=BLACKBOX_HARNESS_CODEX,
        launch=_codex_launch,
        binary="codex",
        version=CODEX_VERSION,
        output_format="codex",
        position=20,
        supported_efforts=CODEX_EFFORTS,
    )
)
