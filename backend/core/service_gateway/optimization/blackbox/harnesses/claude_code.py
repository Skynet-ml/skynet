"""Claude Code harness (``claude -p``), for the Mac app only (SKY-1218).

Claude Code is closed source, so Skynet does not install it. The Mac app
mounts a private copy of the user's Claude login folder
(``core.local.cli_login_folders``, SKY-1215) at ``/home/user`` in the proposer
and candidate sandboxes, never in a metric sandbox. The copy holds the
``claude`` binary and the user's settings. The same path gives the sandbox
the user's setup-token as ``CLAUDE_CODE_OAUTH_TOKEN``, and Claude Code signs
in with only that token. The launch adds no gateway key and no token, and the
user's subscription pays for the model calls.
"""

from __future__ import annotations

import json
import shlex

from .....config import with_legacy_env
from .....exceptions import ServiceError
from .....models.blackbox import BLACKBOX_HARNESS_CLAUDE_CODE, CLAUDE_CODE_NO_EFFORT
from ..harness_bridge import parse_plain_output
from . import HarnessSpec, register
from .base import (
    _PROMPT_ARG,
    ANSWER_FILE,
    CLI_MODEL_ARG,
    ENV_ANSWER_FILE,
    ENV_HARNESS_DIR,
    ENV_MODEL,
    ENV_PROMPT_FILE,
    PROMPT_FILE,
    GatewayConfig,
    HarnessLaunch,
)

# ``cli_login_folders.GUEST_HOME``, where the run mounts the login-folder copy.
# A copy, not an import: that module pulls in the sandbox providers, which
# the harness registry must not load. A test keeps the two equal.
GUEST_HOME = "/home/user"
CLAUDE_BIN_DIR = f"{GUEST_HOME}/.local/bin"
# No pin: the binary is the one in the user's login folder, and Skynet does
# not ship it. The spec field is for the catalog only.
CLAUDE_CODE_VERSION = "login-folder"
# An empty server list with ``--strict-mcp-config``: the run loads no MCP
# server from the repository's ``.mcp.json`` or the user's settings.
MCP_CONFIG_FILE = ".app/claude/mcp.json"
_MISSING_BINARY = (
    "Claude Code is not in the sandbox. Sign in to Claude in the Mac app, so the run can mount your login folder."
)
# ``IS_SANDBOX`` lets ``--dangerously-skip-permissions`` run as root in the
# box. The other two stop the self-update and the telemetry calls.
_ENV = {
    "IS_SANDBOX": "1",
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
}
# Claude Code prefers these over the login-folder token. The run removes
# them, so it never bills a key or sends the token to another host. The
# token itself (``CLAUDE_CODE_OAUTH_TOKEN``) stays: it is the sign-in.
_LOGIN_OVERRIDES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)


def _claude_code_launch(
    model: str,
    gateway: GatewayConfig,
    *,
    reasoning_effort: str | None = None,
    mcp_servers: tuple[str, ...] = (),
) -> HarnessLaunch:
    """Build the launch for Claude Code with the user's Claude sign-in from the login-folder path.

    ``--setting-sources user`` reads settings only from the login folder, so
    a repository's ``.claude/settings.json`` cannot add hooks or change
    permissions. When the run hides scoring-side paths, ``APP_GUARD_CODEX``
    names the refusal hook file, which has the Claude Code hook format, and
    ``--settings`` loads it.

    Args:
        model: The run's model id. The launch passes it only as ``ASCENT_MODEL``: it is the run's routed
            optimization model, which a Claude plan does not offer. Claude Code runs the proposer's picked
            ``APP_CLI_MODEL``, or its own default model with no pick (SKY-1190).
        gateway: Not used. The model calls go to Anthropic on the user's subscription, not through the gateway.
        reasoning_effort: Must be empty. The harness declares no effort level.
        mcp_servers: Must be empty. The MCP relay is a gateway path, and this harness has no gateway.

    Returns:
        The launch.

    Raises:
        ServiceError: When an effort level or MCP servers are given.
    """
    del gateway
    if reasoning_effort:
        raise ServiceError(CLAUDE_CODE_NO_EFFORT)
    if mcp_servers:
        raise ServiceError(
            "The Claude Code harness cannot load [proposer] mcp servers. Remove [proposer] mcp from ascent.toml."
        )
    return HarnessLaunch(
        instructions_file="CLAUDE.md",
        install_command=f"[ -x {CLAUDE_BIN_DIR}/claude ] || {{ echo {shlex.quote(_MISSING_BINARY)} >&2; exit 1; }}",
        run_command=(
            # HOME is the login copy, as in the sign-in, so ``claude`` reads the
            # same ``.claude.json`` and ``.claude`` folder. Its bin folder goes last
            # on PATH, so it never shadows the box's own commands.
            f"env {' '.join(f'-u {name}' for name in _LOGIN_OVERRIDES)} "
            f'HOME={GUEST_HOME} PATH="$PATH:{CLAUDE_BIN_DIR}" '
            f"{CLAUDE_BIN_DIR}/claude -p --output-format text --setting-sources user "
            "--dangerously-skip-permissions --strict-mcp-config "
            f'--mcp-config "${ENV_HARNESS_DIR}/{MCP_CONFIG_FILE}" '
            # ``--setting-sources`` picks only among the settings files; the
            # ``--settings`` file is the separate "flag" source and always loads.
            '${APP_GUARD_CODEX:+--settings "$APP_GUARD_CODEX"} '
            f"{CLI_MODEL_ARG} "
            # ``--mcp-config`` takes many values, so ``--`` stops it from taking the prompt.
            f"-- {_PROMPT_ARG}"
        ),
        files={MCP_CONFIG_FILE: json.dumps({"mcpServers": {}})},
        env=with_legacy_env(
            {
                ENV_MODEL: model,
                ENV_PROMPT_FILE: PROMPT_FILE,
                ENV_ANSWER_FILE: ANSWER_FILE,
                "CI": "1",
                "NO_COLOR": "1",
                **_ENV,
            }
        ),
        parse_output=parse_plain_output,
    )


SPEC = register(
    HarnessSpec(
        id=BLACKBOX_HARNESS_CLAUDE_CODE,
        launch=_claude_code_launch,
        binary="claude",
        version=CLAUDE_CODE_VERSION,
        output_format="plain",
        position=25,
        supported_efforts=(),
    )
)
