"""Keep the user's provider choices for the Mac app's composer: added and removed agents, and labels.

Ported in part from T3 Code (MIT, T3 Tools Inc.): T3 keeps one ``providerInstances`` entry per
provider with ``enabled`` and ``displayName``, shows a built-in CLI only where its binary is
found, and lists an ACP registry agent only after the user adds it through Add provider. Skynet
keeps one entry per provider (no second instance of the same CLI), and only a removed registry
agent is hidden: a CLI has no off switch. The entries are in
``<local_state_dir>/chat-providers/providers.json``. The file holds no secrets.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from core.platform_compat import IS_WINDOWS

CHOICES_FILE = "providers.json"
LABEL_MAX_LENGTH = 64

# The routes save on worker threads, so two saves can overlap; each one rewrites the whole file.
_write_lock = threading.Lock()

# T3 offers a terminal sign-in only for Claude Code and Codex (resolveOnboardingProviderLoginCommand).
LOGIN_COMMANDS = {"claude-code": "claude auth login", "codex-cli": "codex login"}

# Each vendor's own macOS install command; Add provider runs it in a terminal when the user presses Enter.
INSTALL_COMMANDS = {
    "claude-code": "curl -fsSL https://claude.ai/install.sh | bash",
    "codex-cli": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",
    "antigravity": "curl -fsSL https://antigravity.google/cli/install.sh | bash",
    "copilot": "curl -fsSL https://gh.io/copilot-install | bash",
    "opencode": "curl -fsSL https://opencode.ai/v2/install | bash",
    "kiro": "curl -fsSL https://cli.kiro.dev/install | bash",
    "pi": "curl -fsSL https://pi.dev/install.sh | sh",
    "muse": "curl -fsSL https://dev.meta.ai/install.sh | bash",
    "fx": "curl -fsSL https://fx.sh/setup.sh | bash",
}
if IS_WINDOWS:
    # The PowerShell or package manager command of each vendor. fx has no Windows version.
    INSTALL_COMMANDS = {
        "claude-code": "irm https://claude.ai/install.ps1 | iex",
        "codex-cli": "irm https://chatgpt.com/codex/install.ps1 | iex",
        "antigravity": "irm https://antigravity.google/cli/install.ps1 | iex",
        "copilot": "winget install GitHub.Copilot",
        "opencode": "npm install -g @opencode/cli",
        "kiro": "irm https://cli.kiro.dev/install.ps1 | iex",
        "pi": "irm https://pi.dev/install.ps1 | iex",
        "muse": "irm https://dev.meta.ai/install.ps1 | iex",
    }

# Each built-in CLI's docs, linked from Add provider.
INSTALL_URLS = {
    "claude-code": "https://docs.anthropic.com/en/docs/claude-code/setup",
    "codex-cli": "https://github.com/openai/codex",
    "antigravity": "https://antigravity.google",
    "copilot": "https://github.com/github/copilot-cli",
    "opencode": "https://opencode.ai",
    "kiro": "https://kiro.dev",
    "pi": "https://pi.dev",
    "muse": "https://dev.meta.ai/docs/muse-code",
    "fx": "https://fx.sh/docs",
}


# The registry agents that sell their own plan or model use (checked 2026-12-25). The setup
# screens offer only these: a harness on the user's other plans or API keys adds nothing there.
OWN_PLAN_AGENT_IDS = frozenset(
    {
        "amp-acp",
        "auggie",
        "autohand",
        "bob",
        "cline",
        "codebuddy-code",
        "cortex-code",
        "cursor",
        "devin",
        "dimcode",
        "factory-droid",
        "gitlab-duo",
        "glm-acp-agent",
        "junie",
        "kilo",
        "kimchi",
        "kimi-code",
        "minimax-code",
        "mistral-vibe",
        "nova",
        "poolside",
        "qoder",
        "qwen-code",
        "stakpak",
    }
)
_NO_PLAN_CLIS = frozenset({"pi", "fx"})


@dataclass(frozen=True)
class ProviderChoice:
    """One provider's saved choice.

    Attributes:
        enabled: Whether the composer shows the provider: false only once the user removed it.
        label: The user's name for it, or ``None`` for the provider's own name.
        removed: Whether the user removed a registry agent. The mark keeps an installed agent
            out of the composer, which would list it again without a choice.
    """

    enabled: bool = True
    label: str | None = None
    removed: bool = False


def choices_path(state_dir: str) -> Path:
    """Return the choices file in the Mac app's state folder.

    Args:
        state_dir: The Mac app's state folder.

    Returns:
        ``<state_dir>/chat-providers/providers.json``.
    """
    return Path(state_dir) / "chat-providers" / CHOICES_FILE


def load(path: Path | None) -> dict[str, ProviderChoice]:
    """Read the saved choices; a missing or broken file reads as no choices.

    Args:
        path: The choices file, or ``None`` outside the Mac app.

    Returns:
        The choices by provider id.
    """
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        return {}
    found: dict[str, ProviderChoice] = {}
    for provider_id, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        label = entry.get("label")
        found[str(provider_id)] = ProviderChoice(
            enabled=entry.get("removed") is not True,
            label=label if isinstance(label, str) and label.strip() else None,
            removed=entry.get("removed") is True,
        )
    return found


def _save(path: Path, choices: dict[str, ProviderChoice]) -> None:
    """Write the choices through a temporary file, so a crash never leaves half a file.

    Args:
        path: The choices file.
        choices: The choices by provider id.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"providers": {key: asdict(choice) for key, choice in choices.items()}}
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(body))
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def clean_label(label: str | None) -> str | None:
    """Trim a label; a blank one means the provider's own name.

    Args:
        label: The label the user typed.

    Returns:
        The trimmed label, or ``None`` when it is blank.

    Raises:
        ValueError: When the label is longer than ``LABEL_MAX_LENGTH``.
    """
    text = (label or "").strip()
    if len(text) > LABEL_MAX_LENGTH:
        raise ValueError(f"The label must be {LABEL_MAX_LENGTH} characters or fewer.")
    return text or None


def save_choice(path: Path, provider_id: str, choice: ProviderChoice) -> dict[str, ProviderChoice]:
    """Save one provider's choice and keep the others.

    Args:
        path: The choices file.
        provider_id: The provider.
        choice: The new choice.

    Returns:
        All the choices after the write.
    """
    with _write_lock:
        choices = load(path)
        choices[provider_id] = choice
        _save(path, choices)
    return choices


def remove_choice(path: Path, provider_id: str) -> dict[str, ProviderChoice]:
    """Forget one provider's choice, so it goes back to its default.

    Args:
        path: The choices file.
        provider_id: The provider.

    Returns:
        All the choices after the write.
    """
    with _write_lock:
        choices = load(path)
        if choices.pop(provider_id, None) is not None:
            _save(path, choices)
    return choices


def shows(choice: ProviderChoice | None, *, registry_agent: bool, installed: bool) -> bool:
    """Tell whether the composer lists a provider, by T3's rule.

    A built-in CLI always shows (its rows still need its binary).
    A registry agent shows once the user adds it, or when Skynet already installed it on an
    earlier turn, so a saved pick keeps working.

    Args:
        choice: The saved choice, or ``None``.
        registry_agent: Whether the provider is an ACP registry agent.
        installed: Whether Skynet installed a registry agent, in any version.

    Returns:
        Whether the provider shows.
    """
    if choice is not None:
        return not choice.removed
    return not registry_agent or installed


def own_plan(provider_id: str) -> bool:
    """Tell whether a provider sells its own plan or model use.

    Args:
        provider_id: The provider id, such as ``muse`` or ``acp:factory-droid``.

    Returns:
        Whether it does; a CLI that only uses the user's other plans or API keys does not.
    """
    if provider_id.startswith("acp:"):
        return provider_id.removeprefix("acp:") in OWN_PLAN_AGENT_IDS
    return provider_id not in _NO_PLAN_CLIS


def matches(agent: dict[str, Any], query: str) -> bool:
    """Tell whether a registry agent matches a search, as T3's registry search does.

    Args:
        agent: The registry agent.
        query: The search text.

    Returns:
        Whether every word appears in the agent's id, name or description.
    """
    text = " ".join(str(agent.get(key) or "") for key in ("id", "name", "description")).lower()
    return all(word in text for word in query.lower().split())
