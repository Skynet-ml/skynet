"""Catalog of the coding CLIs local mode can run model calls through.

A subscription model is named on the wire as ``subscription/<cli>/<slug>``,
where ``<slug>`` is the OpenRouter catalog slug the wizard already shows (for
example ``subscription/claude/anthropic/claude-sonnet-4.6``). ``CLI_MODELS``
maps each slug to the ``--model`` argument that CLI accepts. A CLI update can
add a model before ``CLI_MODELS`` names it, so the probe also records the
models the CLI lists itself (:func:`set_listed_models`) and saves them in the
local state directory for the other processes.
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

from .. import config

logger = logging.getLogger(__name__)

CliProvider = Literal["codex", "claude", "antigravity"]

SUBSCRIPTION_MODEL_PREFIX = "subscription/"

# The desktop shell (SKY-116) keeps a copy of this table for its first-run
# check. Change both together.
MIN_VERSIONS: dict[CliProvider, str] = {
    "claude": "2.1.226",
    "codex": "0.160.0",
    # Checked against agy 1.5.25: inline ``--settings``, ``--input-format
    # stream-json``, ``--json-schema``, ``agy usage`` and PreToolUse hooks.
    "antigravity": "1.5.25",
}

# Model ids come from Codex's own model list (``codex debug models``) and the
# Claude API model ids that ``claude --model`` accepts. The Antigravity ids are
# the families in ``agy models`` (agy 1.5.25) without the effort suffix: agy
# takes ``--model <family> --effort <level>`` and rejects a level the family
# lacks. agy's orchestrator models have no OpenRouter slug, so they are left
# out. Every key is a slug in the public OpenRouter catalog.
CLI_MODELS: dict[CliProvider, dict[str, str]] = {
    "codex": {
        "openai/gpt-6.1-sol": "gpt-6.1-sol",
        "openai/gpt-6-sol": "gpt-6-sol",
        "openai/gpt-6-astra": "gpt-6-astra",
        "openai/gpt-6-luna": "gpt-6-luna",
        "openai/gpt-5.6-sol": "gpt-5.6-sol",
        "openai/gpt-5.6-terra": "gpt-5.6-terra",
        "openai/gpt-5.6-luna": "gpt-5.6-luna",
    },
    "claude": {
        "anthropic/claude-fable-5.1": "claude-fable-5-1",
        "anthropic/claude-fable-5": "claude-fable-5",
        "anthropic/claude-opus-5.5": "claude-opus-5-5",
        "anthropic/claude-opus-5": "claude-opus-5",
        "anthropic/claude-opus-4.8": "claude-opus-4-8",
        "anthropic/claude-opus-4.7": "claude-opus-4-7",
        "anthropic/claude-opus-4.6": "claude-opus-4-6",
        "anthropic/claude-opus-4.5": "claude-opus-4-5-20251101",
        "anthropic/claude-sonnet-5.5": "claude-sonnet-5-5",
        "anthropic/claude-sonnet-5": "claude-sonnet-5",
        "anthropic/claude-sonnet-4.6": "claude-sonnet-4-6",
        "anthropic/claude-haiku-5.5": "claude-haiku-5-5",
    },
    "antigravity": {
        "google/gemini-4-neon": "gemini-4-neon",
        "google/gemini-4-carbon": "gemini-4-carbon",
        "google/gemini-4-hydrogen": "gemini-4-hydrogen",
        "anthropic/claude-opus-5.5": "claude-opus-5-5",
        "anthropic/claude-sonnet-5.5": "claude-sonnet-5-5",
    },
}

# Slugs removed from CLI_MODELS. Saved prefs, stored conversations and run
# configs may still name one; it runs on the CLI's default model instead of
# failing with billing.subscription_unmapped_model.
REMOVED_CLI_MODELS: dict[CliProvider, frozenset[str]] = {
    "codex": frozenset(),
    "claude": frozenset({"anthropic/claude-sonnet-4.5", "anthropic/claude-haiku-4.5"}),
    "antigravity": frozenset(),
}

_FULL_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Retired levels: Codex's ``ultra`` and Claude Code's ``ultracode``. They only
# add subagents, which Skynet keeps off, so a stored or sent one runs at the
# model's top level instead.
RetiredEffort = Literal["ultra", "ultracode"]
# The effort levels each CLI takes for each slug in CLI_MODELS. Checked with
# no model call against Claude Code 2.1.316 (its shipped model catalog and
# effort gates) and codex-cli 0.163.0 (``codex debug models``). Claude Code
# ignores ``--effort`` for a model with no levels, and runs an unsupported
# xhigh or max at high. Recheck this table when a CLI updates.
CLI_EFFORTS: dict[CliProvider, dict[str, tuple[str, ...]]] = {
    "codex": {
        **dict.fromkeys(CLI_MODELS["codex"], _FULL_EFFORTS),
        "openai/gpt-6-luna": _FULL_EFFORTS,
        "openai/gpt-5.6-luna": _FULL_EFFORTS,
    },
    "claude": {
        **dict.fromkeys(CLI_MODELS["claude"], _FULL_EFFORTS),
        "anthropic/claude-opus-4.6": ("low", "medium", "high", "max"),
        "anthropic/claude-sonnet-4.6": ("low", "medium", "high", "max"),
        "anthropic/claude-opus-4.5": ("low", "medium", "high"),
    },
    # The suffixes ``agy models`` lists for each family (agy 1.5.25); agy
    # refuses any other ``--effort`` before the model runs.
    "antigravity": {
        "google/gemini-4-neon": ("low", "medium", "high", "xhigh"),
        "google/gemini-4-carbon": ("low", "medium", "high"),
        "google/gemini-4-hydrogen": ("low", "medium", "high", "xhigh"),
        "anthropic/claude-opus-5.5": ("low", "medium", "high"),
        "anthropic/claude-sonnet-5.5": ("low", "medium", "high"),
    },
}
# The slugs that take fast mode, from the same check. Every Codex model
# lists the ``priority`` ("Fast") service tier. Claude Code offers
# ``--fast-mode`` only on Opus 4.8 and Opus 5 models, and only to accounts
# with usage credits; Claude Code checks the account itself. agy has no fast mode.
CLI_FAST: dict[CliProvider, frozenset[str]] = {
    "codex": frozenset(CLI_MODELS["codex"]),
    "claude": frozenset({"anthropic/claude-opus-5.5", "anthropic/claude-opus-5", "anthropic/claude-opus-4.8"}),
    "antigravity": frozenset(),
}

_CLI_PROVIDERS: tuple[str, ...] = get_args(CliProvider)

# A model name goes to ``--model`` as one argument; this keeps a strange name
# from a CLI's list out of it.
_MODEL_NAME_RE = re.compile(r"[a-z0-9][a-z0-9.\-]*")
# One ``agy models`` row: ``<family>-<effort>\t<label>``. The orchestrator rows
# have no effort suffix, so they do not match.
_AGY_ROW_RE = re.compile(r"^([a-z0-9][a-z0-9.\-]*?)-(low|medium|high|xhigh|max)\t", re.MULTILINE)


@dataclass(frozen=True)
class ListedModel:
    """A model a CLI lists itself and ``CLI_MODELS`` does not name."""

    arg: str
    efforts: tuple[str, ...]
    fast: bool


LISTED_MODELS_FILENAME = "cli_models.json"

_LISTED: dict[str, dict[str, ListedModel]] = {}
# A run's spawned child and a restarted backend start with no lists and may
# never probe, so the first lookup in a process loads the lists the last probe
# saved. A writer replaces a CLI's whole dict, so a reader that holds one dict
# never sees half of an update.
_listed_lock = threading.Lock()
_listed_loaded = False


def listed_models_path(state_dir: str) -> Path | None:
    """Return the file that holds the saved model lists.

    Args:
        state_dir: The local state directory, or empty.

    Returns:
        ``<state_dir>/cli_models.json``, or ``None`` without a state directory.
    """
    return Path(state_dir) / LISTED_MODELS_FILENAME if state_dir else None


def _saved_model(row: object) -> ListedModel | None:
    """Read one saved model, checked like a model the CLI lists.

    Args:
        row: One entry of the saved file.

    Returns:
        The model, or ``None`` for a malformed entry or an unsafe name.
    """
    if not isinstance(row, dict):
        return None
    arg, efforts, fast = row.get("arg"), row.get("efforts"), row.get("fast")
    if not isinstance(arg, str) or not _MODEL_NAME_RE.fullmatch(arg):
        return None
    if not isinstance(efforts, list) or not isinstance(fast, bool):
        return None
    return ListedModel(arg=arg, efforts=tuple(level for level in _FULL_EFFORTS if level in efforts), fast=fast)


def _read_saved_lists(path: Path) -> dict[str, dict[str, ListedModel]]:
    """Read the saved model lists.

    Args:
        path: The saved file.

    Returns:
        The models of each CLI by catalog slug; empty for a missing or
        malformed file. Malformed entries are dropped.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict):
        return {}
    lists: dict[str, dict[str, ListedModel]] = {}
    for cli in _CLI_PROVIDERS:
        rows = document.get(cli)
        if not isinstance(rows, dict):
            continue
        found = {slug: _saved_model(row) for slug, row in rows.items() if slug not in CLI_MODELS.get(cli, {})}  # type: ignore[call-overload]
        lists[cli] = {slug: model for slug, model in found.items() if model is not None}
    return lists


def _save_lists(path: Path, lists: Mapping[str, Mapping[str, ListedModel]]) -> None:
    """Replace the saved model lists in one step, so a reader never sees half a file.

    Args:
        path: The saved file.
        lists: The models of each CLI by catalog slug.
    """
    document = {
        cli: {slug: {"arg": m.arg, "efforts": list(m.efforts), "fast": m.fast} for slug, m in models.items()}
        for cli, models in lists.items()
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            json.dump(document, handle)
        Path(handle.name).replace(path)
    except OSError:
        # Without the file, other processes run only the CLI_MODELS slugs.
        logger.warning("Could not save the CLI model lists to %s", path, exc_info=True)


def _lists() -> dict[str, dict[str, ListedModel]]:
    """Return the listed models of every CLI, loading the saved copy once per process.

    Returns:
        The live registry, by CLI and then by catalog slug.
    """
    global _listed_loaded
    if not _listed_loaded:
        with _listed_lock:
            if not _listed_loaded:
                path = listed_models_path(config.settings.local_state_dir)
                if path is not None:
                    for cli, found in _read_saved_lists(path).items():
                        _LISTED.setdefault(cli, found)
                _listed_loaded = True
    return _LISTED


def set_listed_models(cli: CliProvider, models: Mapping[str, ListedModel], state_dir: str = "") -> None:
    """Record the models a CLI lists itself, so they show and run like ``CLI_MODELS``.

    Args:
        cli: The CLI that listed the models.
        models: The listed models by catalog slug; empty when the CLI is
            missing or its list is unknown. ``CLI_MODELS`` keeps its own
            entry for a slug it names.
        state_dir: The local state directory. When set, a changed list is
            saved there for the other processes.
    """
    kept = {slug: model for slug, model in models.items() if slug not in CLI_MODELS[cli]}
    lists = _lists()
    with _listed_lock:
        if lists.get(cli) == kept:
            return
        lists[cli] = kept
        snapshot = {name: dict(found) for name, found in lists.items()}
    path = listed_models_path(state_dir)
    if path is not None:
        _save_lists(path, snapshot)


def listed_models(cli: str) -> dict[str, ListedModel]:
    """Return the models a CLI listed that ``CLI_MODELS`` does not name.

    Args:
        cli: The CLI to look up.

    Returns:
        The models by catalog slug; empty before the first probe.
    """
    return dict(_lists().get(cli, {}))


def parse_codex_models(text: str) -> dict[str, ListedModel]:
    """Read the models ``codex debug models`` offers in its picker.

    Args:
        text: The command's JSON output.

    Returns:
        The models by catalog slug (``openai/<name>``); empty for output that
        is not the expected JSON. Hidden models are left out.
    """
    try:
        document = json.loads(text)
    except ValueError:
        return {}
    rows = document.get("models") if isinstance(document, dict) else None
    listed: dict[str, ListedModel] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("visibility") != "list":
            continue
        name = row.get("slug")
        if not isinstance(name, str) or not _MODEL_NAME_RE.fullmatch(name):
            continue
        levels = {
            level.get("effort") for level in row.get("supported_reasoning_levels") or [] if isinstance(level, dict)
        }
        tiers = row.get("additional_speed_tiers") or []
        listed[f"openai/{name}"] = ListedModel(
            arg=name,
            efforts=tuple(level for level in _FULL_EFFORTS if level in levels),
            fast=isinstance(tiers, list) and "fast" in tiers,
        )
    return listed


def _agy_slug(family: str) -> str | None:
    """Return the catalog slug of an ``agy models`` family.

    Args:
        family: An agy model family, such as ``claude-opus-5-5``.

    Returns:
        The slug, such as ``anthropic/claude-opus-5.5``; ``None`` for a family
        of another maker.
    """
    if family.startswith("gemini-"):
        return f"google/{family}"
    if family.startswith("claude-"):
        return "anthropic/" + re.sub(r"-(\d+)-(\d+)$", r"-\1.\2", family)
    return None


def parse_agy_models(text: str) -> dict[str, ListedModel]:
    """Read the model families ``agy models`` lists, with the efforts of each.

    Args:
        text: The command's output.

    Returns:
        The families by catalog slug. agy has no fast mode.
    """
    levels: dict[str, set[str]] = {}
    for family, level in _AGY_ROW_RE.findall(text):
        levels.setdefault(family, set()).add(level)
    listed: dict[str, ListedModel] = {}
    for family, found in levels.items():
        slug = _agy_slug(family)
        if slug is not None:
            efforts = tuple(level for level in _FULL_EFFORTS if level in found)
            listed[slug] = ListedModel(arg=family, efforts=efforts, fast=False)
    return listed


def cli_efforts(cli: str, slug: str) -> tuple[str, ...]:
    """Return the effort levels ``cli`` takes for a catalog slug.

    Args:
        cli: The CLI that runs the call.
        slug: OpenRouter catalog slug, such as ``anthropic/claude-sonnet-4.6``.

    Returns:
        The levels, lowest first; empty for an unknown CLI or slug.
    """
    known = CLI_EFFORTS.get(cli, {}).get(slug)  # type: ignore[call-overload]
    if known is not None:
        return known
    listed = _lists().get(cli, {}).get(slug)
    return listed.efforts if listed is not None else ()


def cli_fast(cli: str, slug: str) -> bool:
    """Return whether ``cli`` takes fast mode for a catalog slug.

    Args:
        cli: The CLI that runs the call.
        slug: OpenRouter catalog slug, such as ``anthropic/claude-opus-5.5``.

    Returns:
        ``True`` when the model takes fast mode on ``cli``.
    """
    if slug in CLI_FAST.get(cli, frozenset()):  # type: ignore[call-overload]
        return True
    listed = _lists().get(cli, {}).get(slug)
    return listed is not None and listed.fast


def parse_subscription_model_id(model_id: str) -> tuple[CliProvider, str] | None:
    """Split a ``subscription/<cli>/<slug>`` model id into its CLI and slug.

    Args:
        model_id: A model id from a run payload, optionally ``openrouter/``-free.

    Returns:
        ``(cli, slug)`` when the id names a known CLI and a non-empty slug,
        else ``None``. The slug is not checked against ``CLI_MODELS``.
    """
    if not model_id.startswith(SUBSCRIPTION_MODEL_PREFIX):
        return None
    cli, _, slug = model_id.removeprefix(SUBSCRIPTION_MODEL_PREFIX).partition("/")
    slug = slug.strip("/")
    if cli not in _CLI_PROVIDERS or not slug:
        return None
    return cli, slug  # type: ignore[return-value]


def current_cli_slug(cli: CliProvider, slug: str) -> str | None:
    """Return the slug ``cli`` runs for a stored slug, mapping a removed one to the default.

    Args:
        cli: The CLI that runs the call.
        slug: OpenRouter catalog slug from a request or a stored config.

    Returns:
        ``slug`` when ``cli`` runs it (a ``CLI_MODELS`` slug, or one the CLI
        listed); the CLI's default (first) model when the slug was removed
        from ``CLI_MODELS``; ``None`` for any other slug.
    """
    return _current_slug(cli, slug, _lists().get(cli, {}))


def _current_slug(cli: CliProvider, slug: str, listed: Mapping[str, ListedModel]) -> str | None:
    """Return the slug ``cli`` runs for a stored slug, against one read of its listed models.

    Args:
        cli: The CLI that runs the call.
        slug: OpenRouter catalog slug from a request or a stored config.
        listed: The CLI's listed models, read once by the caller.

    Returns:
        The same result as :func:`current_cli_slug`.
    """
    models = CLI_MODELS.get(cli, {})
    if slug in models or slug in listed:
        return slug
    if slug in REMOVED_CLI_MODELS.get(cli, frozenset()):
        return next(iter(models))
    return None


def cli_model_arg(cli: CliProvider, slug: str, *, internal: bool = False) -> str:
    """Return the ``--model`` argument ``cli`` takes for a catalog slug.

    Args:
        cli: The CLI that runs the call.
        slug: OpenRouter catalog slug, such as ``anthropic/claude-sonnet-4.6``.
        internal: Allow the fixed thinking-label model for internal side calls.

    Returns:
        The CLI's own model name for that slug.

    Raises:
        ValueError: When ``cli`` is unknown or has no model for ``slug``.
    """
    models = CLI_MODELS.get(cli)
    if models is None:
        raise ValueError(f"Unknown CLI {cli!r}")
    if internal and cli == "claude" and slug == "anthropic/claude-haiku-4.5":
        return "claude-haiku-4-5"
    # One read: a probe may replace the list between two reads.
    listed = _lists().get(cli, {})
    current = _current_slug(cli, slug, listed)
    if current is None:
        raise ValueError(f"{cli} has no model for {slug!r}")
    return models[current] if current in models else listed[current].arg
