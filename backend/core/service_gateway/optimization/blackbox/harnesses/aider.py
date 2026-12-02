"""Aider harness (``aider-chat``).

Adapted from Harbor 0.25.0 (Apache-2.0), agents/installed/aider.py: the
install through uv, the scripting-mode run and the workspace snapshot.
Skynet pins the release, points Aider at the model gateway through a config
file, and keeps its own plain transcript format.
"""

from __future__ import annotations

import json
import shlex

from ..harness_bridge import parse_plain_output
from . import HarnessSpec, register
from .base import (
    ENV_API_KEY,
    ENV_HARNESS_DIR,
    ENV_MODEL,
    ENV_PROMPT_FILE,
    GatewayConfig,
    HarnessLaunch,
    _base_env,
    _version_check,
)

AIDER_ID = "aider"
AIDER_PACKAGE = "aider-chat"
AIDER_VERSION = "0.86.2"
# The pinned uv release installs the pinned Aider; ``aider-chat`` needs Python < 3.13.
AIDER_UV_VERSION = "0.13.11"
AIDER_PYTHON = "3.12"
# Relative to the harness folder, which the step keeps out of every version (SKY-1099).
AIDER_CONFIG_FILE = "aider/aider.conf.yml"
# Aider runs on LiteLLM, which routes an ``openai/`` model to the OpenAI-style
# base URL in the config file; the gateway receives the id after the prefix.
_LITELLM_PREFIX = "openai/"
# ``uv tool install`` and the uv installer both put their binaries here.
_AIDER_PATH = 'export PATH="$HOME/.local/bin:$PATH"'
# Aider sees only files a git repository tracks, so a plain workspace is
# committed once before the run, as Harbor does. Harbor bounds ``git add``
# with ``timeout``; an image without coreutils' ``timeout`` runs it unbounded.
_SNAPSHOT_UNTRACKED_WORKSPACE = (
    "if command -v git >/dev/null 2>&1 "
    "&& ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then "
    "_aider_bound=; command -v timeout >/dev/null 2>&1 && _aider_bound='timeout 120'; "
    "{ git init -q && $_aider_bound git add -A "
    "&& git -c user.name=Agent -c user.email=agent@localhost "
    "commit -q --no-verify --allow-empty -m 'Task files before agent run'; } "
    "|| echo 'agent: could not snapshot the workspace for aider' >&2; "
    "fi; "
)
# Aider 0.86.2 reads these from the repository root in every run, and no
# option turns that off: ``.env`` (loaded over the environment, so it beats the
# config file and can replace the key or set ``AIDER_OPENAI_API_BASE``),
# ``.aider.conf.yml`` (a default config that ``--config`` does not replace),
# ``.aider.model.settings.yml`` (its ``extra_params`` can set ``api_base`` or
# headers) and ``.aider.model.metadata.json``. The run moves them into the
# harness folder and puts them back when Aider stops, also after a failure or a
# stop signal, so the version tree does not change (SKY-1099). The folder is
# emptied first, so a file left by a killed run never enters the repository.
# The other harnesses can edit these files, so the task text tells Aider which
# ones are hidden, and the restore names on stderr each file whose changes it
# drops. ``cmp`` can be missing from an image; then every dropped copy counts
# as changed. The warning never prints file contents: ``.env`` holds secrets.
AIDER_REPO_CONFIG_FILES = (".env", ".aider.conf.yml", ".aider.model.settings.yml", ".aider.model.metadata.json")
AIDER_TASK_FILE = "aider/task.md"
AIDER_HIDDEN_FILES_NOTE = (
    "Note: Skynet hides these repository files from you for this run:",
    "You cannot read them, and Skynet discards any change you make to them when the run ends.",
)
_HIDDEN_DIR = f'"${ENV_HARNESS_DIR}/aider/repo-files"'
_HIDE_REPO_CONFIG = (
    f"rm -rf {_HIDDEN_DIR} && mkdir -p {_HIDDEN_DIR} || exit 1; "
    "_aider_restore() { "
    f"for _f in {' '.join(AIDER_REPO_CONFIG_FILES)}; do "
    f'if [ -e {_HIDDEN_DIR}/"$_f" ] || [ -L {_HIDDEN_DIR}/"$_f" ]; then '
    'if { [ -e "./$_f" ] || [ -L "./$_f" ]; } '
    f'&& ! cmp -s {_HIDDEN_DIR}/"$_f" "./$_f" 2>/dev/null; then '
    'echo "aider: discarded the changes to $_f, which Skynet hides during the run" >&2; fi; '
    f'rm -rf "./$_f"; mv {_HIDDEN_DIR}/"$_f" "./$_f"; fi; done; }}; '
    "trap _aider_restore EXIT; trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM; "
    "_aider_hidden=; "
    f"for _f in {' '.join(AIDER_REPO_CONFIG_FILES)}; do "
    f'if [ -e "./$_f" ] || [ -L "./$_f" ]; then mv "./$_f" {_HIDDEN_DIR}/"$_f" || exit 1; '
    '_aider_hidden="$_aider_hidden $_f"; fi; done; '
    f'_aider_task="${ENV_PROMPT_FILE}"; '
    'if [ -n "$_aider_hidden" ]; then '
    f'_aider_task="${ENV_HARNESS_DIR}/{AIDER_TASK_FILE}"; '
    f"{{ printf '%s%s\\n%s\\n\\n' {shlex.quote(AIDER_HIDDEN_FILES_NOTE[0])} \"$_aider_hidden\" "
    f'{shlex.quote(AIDER_HIDDEN_FILES_NOTE[1])} && cat "${ENV_PROMPT_FILE}"; }} > "$_aider_task" || exit 1; fi; '
)
# Every Aider option also reads an ``AIDER_*`` variable, so these hold even
# when the run replaces the built-in command or config. A protected sandbox has
# no route to the internet: no analytics, update check, release notes or URL
# scraping, and LiteLLM keeps its bundled cost map instead of fetching one.
_PROTECTED_ENV = {
    "AIDER_ANALYTICS": "false",
    "AIDER_ANALYTICS_DISABLE": "true",
    "AIDER_CHECK_UPDATE": "false",
    "AIDER_SHOW_RELEASE_NOTES": "false",
    "AIDER_DETECT_URLS": "false",
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
}


def _aider_install() -> str:
    """Return the command that pins Aider to :data:`AIDER_VERSION` and logs the version that will run.

    Harbor runs Aider's own ``install.sh``, which always takes the latest
    release; this pins uv and the package instead.

    Returns:
        The shell command.
    """
    return (
        f"{_AIDER_PATH}; {_version_check('aider', AIDER_VERSION)} || "
        "{ { command -v uv >/dev/null 2>&1 || "
        f"curl -LsSf https://astral.sh/uv/{AIDER_UV_VERSION}/install.sh | sh; }} && "
        f"uv tool install --force --python {AIDER_PYTHON} {AIDER_PACKAGE}=={AIDER_VERSION} >/dev/null; }} "
        "&& aider --version"
    )


def _aider_config(gateway: GatewayConfig, reasoning_effort: str | None) -> str:
    """Build Aider's YAML config for a non-interactive run against the gateway.

    The gateway URL lives in this file rather than on the command line, so the
    step's file writer replaces it with ``$ASCENT_MODEL_URL``; the step does
    not change the run command. The key stays in the environment.

    Args:
        gateway: Gateway URL and key.
        reasoning_effort: The user's effort for the model, or ``None`` for Aider's default.

    Returns:
        The YAML text. Each value is JSON, which YAML reads as the same scalar.
    """
    settings: dict[str, object] = {
        "openai-api-base": gateway.url,
        "read": ["AGENTS.md"],
        "yes-always": True,
        "auto-commits": False,
        "gitignore": False,
        "pretty": False,
        "fancy-input": False,
        "show-model-warnings": False,
        "analytics": False,
        "analytics-disable": True,
        "check-update": False,
        "show-release-notes": False,
        "detect-urls": False,
        # A file Aider writes in the workspace joins the version patch, which
        # the parent scores and can open as a pull request. The histories hold
        # the prompt and replies, so they go nowhere.
        "chat-history-file": "/dev/null",
        "input-history-file": "/dev/null",
        "llm-history-file": "/dev/null",
        # The repo map writes its tags cache (``.aider.tags.cache.v4/``) at the
        # repository root, and Aider has no option to move it. Without the map,
        # the model asks Aider to add the files it needs to the chat.
        "map-tokens": 0,
    }
    if reasoning_effort:
        settings["reasoning-effort"] = reasoning_effort
        # Aider drops the effort for a model its metadata does not list; a
        # gateway model id is never in that list.
        settings["check-model-accepts-settings"] = False
    return "".join(f"{key}: {json.dumps(value)}\n" for key, value in settings.items())


def _aider_launch(model: str, gateway: GatewayConfig, *, reasoning_effort: str | None = None) -> HarnessLaunch:
    """Build the launch for Aider (:data:`AIDER_PACKAGE`, pinned to :data:`AIDER_VERSION`).

    Aider has no JSON event stream, so the bridge keeps its whole stdout as
    the answer.

    Args:
        model: Target model id.
        gateway: Gateway URL and key.
        reasoning_effort: The user's effort for the model, or ``None`` for Aider's default.

    Returns:
        The launch.
    """
    return HarnessLaunch(
        instructions_file="AGENTS.md",
        install_command=_aider_install(),
        files={AIDER_CONFIG_FILE: _aider_config(gateway, reasoning_effort)},
        run_command=(
            f"{_AIDER_PATH}; {_SNAPSHOT_UNTRACKED_WORKSPACE}"
            # The subshell scopes the restore trap to this run. Aider copies
            # ``--openai-api-key`` into the environment after it loads ``.env``.
            f"( {_HIDE_REPO_CONFIG}"
            f'OPENAI_API_KEY="${ENV_API_KEY}" aider --config "${ENV_HARNESS_DIR}/{AIDER_CONFIG_FILE}" '
            f'--openai-api-key "${ENV_API_KEY}" '
            f'--model "{_LITELLM_PREFIX}${ENV_MODEL}" --message-file "$_aider_task" )'
        ),
        env=_base_env(model, gateway),
        parse_output=parse_plain_output,
    )


SPEC = register(
    HarnessSpec(
        id=AIDER_ID,
        launch=_aider_launch,
        binary="aider",
        version=AIDER_VERSION,
        output_format="plain",
        protected_env=_PROTECTED_ENV,
        position=50,
    )
)
