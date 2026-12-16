"""Antigravity CLI harness: the agy CLI of the user's own subscription, in a Mac app box (SKY-1217).

The box holds a private copy of the user's Antigravity login folder
(SKY-1215) at ``/home/user``, owned by the box user. The install there put ``agy`` in ``.local/bin``,
so this harness installs nothing. agy calls Google with that login, so the
launch has no gateway key and no gateway URL.
"""

from __future__ import annotations

import json
import shlex

from .....models.blackbox import BLACKBOX_HARNESS_ANTIGRAVITY_CLI
from ..harness_bridge import parse_plain_output
from . import HarnessSpec, register
from .base import (
    ANSWER_FILE,
    CLI_MODEL_ARG,
    ENV_ANSWER_FILE,
    ENV_HARNESS_DIR,
    ENV_PROMPT_FILE,
    PROMPT_FILE,
    GatewayConfig,
    HarnessLaunch,
)

HARNESS_ID = BLACKBOX_HARNESS_ANTIGRAVITY_CLI
# The login copy in the box; ``cli_login_folders.GUEST_HOME`` (SKY-1215).
LOGIN_HOME = "/home/user"
SETTINGS_FILE = "antigravity-cli/settings.json"
INPUT_FILE = "antigravity-cli/input.jsonl"
OUTPUT_FILE = "antigravity-cli/output.jsonl"
# The box is the sandbox, so agy runs every tool with no review.
_SETTINGS = {"agentMode": "", "disableSlashCommands": True, "permissions": {"allow": [], "ask": [], "deny": []}}
# agy reads the prompt as one stream-json user event on stdin; a ``-p`` argument would put the prompt in
# argv. json.dumps escapes the prompt for that line.
_EVENT_SCRIPT = (
    "import json, os, sys; "
    f'prompt = open(os.environ["{ENV_PROMPT_FILE}"], encoding="utf-8").read(); '
    'sys.stdout.write(json.dumps({"event": "user", "message": {"content": prompt}}) + "\\n")'
)
# The plain parser takes all of stdout as the answer, so the run prints only the response of agy's last
# ``result`` event. With no such event it prints the whole stream, so the session shows agy's error.
_RESULT_SCRIPT = (
    "import json, sys\n"
    "raw = open(sys.argv[1], encoding='utf-8', errors='replace').read()\n"
    "answer = None\n"
    "for line in raw.splitlines():\n"
    "    try:\n"
    "        event = json.loads(line)\n"
    "    except ValueError:\n"
    "        continue\n"
    "    if isinstance(event, dict) and event.get('event') == 'result' and isinstance(event.get('result'), dict):\n"
    "        answer = str(event['result'].get('response') or '')\n"
    "sys.stdout.write(raw if answer is None else answer)\n"
)
# HOME is the login copy. Its bin folder goes last on PATH, so it never shadows the box's own commands.
# The command keeps agy's exit status, so a failed turn still fails.
_RUN_COMMAND = (
    f'export HOME={LOGIN_HOME} PATH="$PATH:{LOGIN_HOME}/.local/bin" && '
    f'python3 -c {shlex.quote(_EVENT_SCRIPT)} > "${ENV_HARNESS_DIR}/{INPUT_FILE}" && '
    "{ agy --output-format stream-json --input-format stream-json"
    f' --settings "$(cat "${ENV_HARNESS_DIR}/{SETTINGS_FILE}")"'
    f" --disable-slash-commands --dangerously-skip-permissions {CLI_MODEL_ARG}"
    f' < "${ENV_HARNESS_DIR}/{INPUT_FILE}" > "${ENV_HARNESS_DIR}/{OUTPUT_FILE}"; status=$?; '
    f'python3 -c {shlex.quote(_RESULT_SCRIPT)} "${ENV_HARNESS_DIR}/{OUTPUT_FILE}"; exit $status; }}'
)


def _antigravity_cli_launch(
    model: str,
    gateway: GatewayConfig,
    *,
    reasoning_effort: str | None = None,
    mcp_servers: tuple[str, ...] = (),
) -> HarnessLaunch:
    """Build the launch that runs one agy turn with the box's mounted login.

    agy runs the proposer's picked ``APP_CLI_MODEL`` (SKY-1190), or its own
    default model with no pick, at its own default effort. The launch ignores
    the run's model, gateway and effort. It reads no ``[proposer] mcp`` servers.

    Args:
        model: The run's model id; not used.
        gateway: The run's gateway; not used, so the launch holds no key.
        reasoning_effort: The run's effort; not used.
        mcp_servers: Proposer MCP server names; not used.

    Returns:
        The launch.
    """
    return HarnessLaunch(
        instructions_file="AGENTS.md",
        files={SETTINGS_FILE: json.dumps(_SETTINGS) + "\n"},
        run_command=_RUN_COMMAND,
        env={ENV_PROMPT_FILE: PROMPT_FILE, ENV_ANSWER_FILE: ANSWER_FILE, "CI": "1", "NO_COLOR": "1"},
        parse_output=parse_plain_output,
    )


SPEC = register(
    HarnessSpec(
        id=HARNESS_ID,
        launch=_antigravity_cli_launch,
        binary="agy",
        # The login folder holds the release that the user installed; Skynet pins none.
        version="",
        output_format="plain",
        position=60,
    )
)
