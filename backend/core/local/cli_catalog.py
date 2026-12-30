"""Catalog of the coding CLIs local mode can run model calls through.

A slug is the OpenRouter catalog slug the wizard already shows (for example
``anthropic/claude-sonnet-4.6``). ``CLI_MODELS`` maps each slug to the
``--model`` argument that CLI accepts. ``CLI_LABELS`` and the parsers give
the model names that each CLI's own picker shows (SKY-1190).
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal, NamedTuple

CliProvider = Literal["codex", "claude", "antigravity"]

# The chat provider that runs each CLI, so a sign-out of the CLI also ends the processes that its chats keep.
CLI_PROVIDER_IDS: dict[CliProvider, str] = {
    "codex": "codex-cli",
    "claude": "claude-code",
    "antigravity": "antigravity",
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
        "anthropic/claude-opus-5.6": "claude-opus-5-6",
        "anthropic/claude-opus-5.5": "claude-opus-5-5",
        "anthropic/claude-fable-5.2": "claude-fable-5-2",
        "anthropic/claude-fable-5.1": "claude-fable-5-1",
        "anthropic/claude-fable-5": "claude-fable-5",
        "anthropic/claude-opus-5": "claude-opus-5",
        "anthropic/claude-opus-4.8": "claude-opus-4-8",
        "anthropic/claude-opus-4.7": "claude-opus-4-7",
        "anthropic/claude-opus-4.6": "claude-opus-4-6",
        "anthropic/claude-opus-4.5": "claude-opus-4-5-20251101",
        "anthropic/claude-sonnet-5.6": "claude-sonnet-5-6",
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

# The name and order of each model in the CLI's own picker. It is only the
# fallback for a CLI that cannot list its models at that moment: each picker
# reads the list from the CLI itself, so a new model needs no change here.
CLI_LABELS: dict[CliProvider, dict[str, str]] = {
    "codex": {
        "openai/gpt-6.1-sol": "GPT-6.1 Sol",
        "openai/gpt-6-sol": "GPT-6 Sol",
        "openai/gpt-6-astra": "GPT-6 Astra",
        "openai/gpt-6-luna": "GPT-6 Luna",
        "openai/gpt-5.6-sol": "GPT-5.6 Sol",
        "openai/gpt-5.6-terra": "GPT-5.6 Terra",
        "openai/gpt-5.6-luna": "GPT-5.6 Luna",
    },
    "claude": {
        "anthropic/claude-opus-5.6": "Opus 5.6",
        "anthropic/claude-fable-5.2": "Fable 5.2",
        "anthropic/claude-sonnet-5.6": "Sonnet 5.6",
        "anthropic/claude-haiku-5.5": "Haiku 5.5",
        "anthropic/claude-opus-5.5": "Opus 5.5",
        "anthropic/claude-sonnet-5.5": "Sonnet 5.5",
        "anthropic/claude-fable-5.1": "Fable 5.1",
        "anthropic/claude-sonnet-5": "Sonnet 5",
        "anthropic/claude-opus-5": "Opus 5",
        "anthropic/claude-fable-5": "Fable 5",
        "anthropic/claude-opus-4.8": "Opus 4.8",
        "anthropic/claude-opus-4.7": "Opus 4.7",
        "anthropic/claude-opus-4.6": "Opus 4.6",
        "anthropic/claude-sonnet-4.6": "Sonnet 4.6",
        "anthropic/claude-opus-4.5": "Opus 4.5",
    },
    "antigravity": {
        "google/gemini-4-neon": "Gemini 4 Neon",
        "google/gemini-4-carbon": "Gemini 4 Carbon",
        "google/gemini-4-hydrogen": "Gemini 4 Hydrogen",
        "anthropic/claude-opus-5.5": "Claude Opus 5.5",
        "anthropic/claude-sonnet-5.5": "Claude Sonnet 5.5",
    },
}

# A model name goes to ``--model`` as one argument; this keeps a strange name
# from a CLI's list out of it.
MODEL_NAME_PATTERN = r"^[a-z0-9][a-z0-9.\-]*$"
_MODEL_NAME_RE = re.compile(MODEL_NAME_PATTERN)
# One ``agy models`` row: ``<family>-<effort>\t<label>``. The orchestrator rows
# have no effort suffix, so they do not match.
_AGY_ROW_RE = re.compile(r"^([a-z0-9][a-z0-9.\-]*?)-(low|medium|high|xhigh|max)\t([^\n]*)$", re.MULTILINE)
# The effort that agy adds to each label, as in ``Gemini 4 Neon (High)``.
_AGY_EFFORT_LABEL_RE = re.compile(r"\s*\([^()]*\)\s*$")
# ``claude-opus-5-6`` or ``claude-haiku-4-5-20251001``: the family, the version and an optional date.
_CLAUDE_ID_RE = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?")
# The levels ``claude --effort`` takes, in order.
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# A label goes to the UI as text; this keeps a strange one out of it.
MAX_MODEL_NAME_LENGTH = 80

# Slugs removed from CLI_MODELS. Saved prefs, stored conversations and run
# configs may still name one; it runs on the CLI's default model instead of
# failing.
REMOVED_CLI_MODELS: dict[CliProvider, frozenset[str]] = {
    "codex": frozenset(),
    "claude": frozenset({"anthropic/claude-sonnet-4.5", "anthropic/claude-haiku-4.5"}),
    "antigravity": frozenset(),
}

# Codex's ``ultra`` and Claude Code's ``ultrathink`` and ``ultracode``, which no hosted model takes.
# The model router runs one at the model's top level, so an old stored pick does
# not fail. A local CLI gets only a level that it offers.
RetiredEffort = Literal["ultra", "ultrathink", "ultracode"]
# The slugs that take fast mode when the CLI does not say so itself. Every
# Codex model lists the ``priority`` ("Fast") service tier. The Claude rows are
# the models with a ``fast_mode`` entry in Claude Code's own model catalog;
# Claude Code checks the account itself. agy has no fast mode.
CLI_FAST: dict[CliProvider, frozenset[str]] = {
    "codex": frozenset(CLI_MODELS["codex"]),
    "claude": frozenset({"anthropic/claude-fable-5.2", "anthropic/claude-opus-5.5", "anthropic/claude-opus-5"}),
    "antigravity": frozenset(),
}


def cli_fast(cli: str, slug: str) -> bool:
    """Return whether ``cli`` takes fast mode for a catalog slug.

    Args:
        cli: The CLI that runs the call.
        slug: OpenRouter catalog slug, such as ``anthropic/claude-opus-5.5``.

    Returns:
        ``True`` when the model takes fast mode on ``cli``.
    """
    return slug in CLI_FAST.get(cli, frozenset())  # type: ignore[call-overload]


def current_cli_slug(cli: CliProvider, slug: str) -> str | None:
    """Return the slug ``cli`` runs for a stored slug, mapping a removed one to the default.

    Args:
        cli: The CLI that runs the call.
        slug: OpenRouter catalog slug from a request or a stored config.

    Returns:
        ``slug`` when ``cli`` runs it; the CLI's default (first) model when
        the slug was removed from ``CLI_MODELS``; ``None`` for any other slug.
    """
    models = CLI_MODELS.get(cli, {})
    if slug in models:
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
    current = current_cli_slug(cli, slug)
    if current is None:
        raise ValueError(f"{cli} has no model for {slug!r}")
    return models[current]


def static_cli_models(cli: CliProvider) -> list[tuple[str, str]]:
    """Return the CLI's models from ``CLI_LABELS``, in its picker order.

    Args:
        cli: The CLI.

    Returns:
        ``(--model argument, label)`` pairs.
    """
    return [(CLI_MODELS[cli][slug], label) for slug, label in CLI_LABELS[cli].items()]


def _clean_label(value: object) -> str:
    """Return a CLI's model name as safe display text.

    Args:
        value: The name the CLI gave.

    Returns:
        The trimmed name; empty for a missing, blank, overlong or unprintable name.
    """
    if not isinstance(value, str):
        return ""
    label = " ".join(value.split())
    return label if len(label) <= MAX_MODEL_NAME_LENGTH and label.isprintable() else ""


def _codex_word_part(part: str, index: int) -> str:
    """Return one hyphen part of a Codex model name in the Codex app's case.

    Args:
        part: The part.
        index: The part's position in its word.

    Returns:
        ``GPT`` and ``OAI`` in capitals; a later part with a capital first letter.
    """
    if part.lower() in ("gpt", "oai"):
        return part.upper()
    return part[:1].upper() + part[1:] if index > 0 else part


def codex_picker_label(name: str) -> str:
    """Return a Codex ``display_name`` the way the Codex app's model picker shows it.

    The Codex app splits a ``gpt-<digit>`` name at each hyphen, joins the parts
    with spaces and keeps the hyphen after ``GPT``: ``GPT-6.3-Astra`` becomes
    ``GPT-6.3 Astra``. Other ``gpt`` names keep their hyphens.

    Args:
        name: The ``display_name`` from ``codex debug models``.

    Returns:
        The name as the Codex app shows it; a name that does not start with ``gpt`` is unchanged.
    """
    if not name.lower().startswith("gpt"):
        return name
    joiner = " " if re.match(r"gpt-\d", name, re.IGNORECASE) else "-"
    words = [
        re.sub(r"^GPT (?=\d)", "GPT-", joiner.join(_codex_word_part(part, i) for i, part in enumerate(word.split("-"))))
        for word in name.split(" ")
    ]
    return " ".join(words)


def parse_codex_models(text: str) -> list[tuple[str, str]]:
    """Read the models that ``codex debug models`` shows in its picker.

    Args:
        text: The command's JSON output.

    Returns:
        ``(--model argument, label)`` pairs in the CLI's order; empty for
        output that is not the expected JSON. Hidden models and unsafe names
        are left out.
    """
    try:
        document = json.loads(text)
    except ValueError:
        return []
    rows = document.get("models") if isinstance(document, dict) else None
    listed: list[tuple[str, str]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("visibility") != "list":
            continue
        name = row.get("slug")
        if not isinstance(name, str) or len(name) > MAX_MODEL_NAME_LENGTH or not _MODEL_NAME_RE.fullmatch(name):
            continue
        listed.append((name, codex_picker_label(_clean_label(row.get("display_name"))) or name))
    return listed


def parse_agy_models(text: str) -> list[tuple[str, str]]:
    """Read the model families that ``agy models`` lists.

    agy lists one row for each family and effort. The harness runs a family
    with agy's default effort, so the list has one row for each family.

    Args:
        text: The command's output.

    Returns:
        ``(--model argument, label)`` pairs in the CLI's order.
    """
    labels: dict[str, str] = {}
    for family, _level, label in _AGY_ROW_RE.findall(text):
        if len(family) <= MAX_MODEL_NAME_LENGTH:
            labels.setdefault(family, _clean_label(_AGY_EFFORT_LABEL_RE.sub("", label)) or family)
    return list(labels.items())


class ClaudeModel(NamedTuple):
    """One model that Claude Code says it offers."""

    id: str
    label: str
    efforts: tuple[str, ...]
    fast: bool


# The one message that makes Claude Code name its models: the Agent SDK's ``supportedModels()`` sends it too.
# It holds no prompt, so it starts no model call.
CLAUDE_INITIALIZE = json.dumps(
    {"type": "control_request", "request_id": "models", "request": {"subtype": "initialize"}}, separators=(",", ":")
)
# No session file, no MCP server and no hook starts for a list read.
CLAUDE_LIST_ARGS = (
    "-p",
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--verbose",
    "--no-session-persistence",
    "--strict-mcp-config",
    "--settings",
    '{"disableAllHooks":true}',
)


def _claude_model(name: object, label: object, efforts: object, fast: bool) -> ClaudeModel | None:
    """Build one Claude model from the values that the CLI gave.

    Args:
        name: The model id; a ``[1m]`` context suffix is dropped.
        label: The CLI's own name, used when the id has an unknown form.
        efforts: The CLI's effort levels.
        fast: Whether the model takes fast mode.

    Returns:
        The model; ``None`` for an alias such as ``opus`` and for an unsafe name.
    """
    if not isinstance(name, str):
        return None
    name = name.removesuffix("[1m]")
    if name.isalpha() or len(name) > MAX_MODEL_NAME_LENGTH or not _MODEL_NAME_RE.fullmatch(name):
        return None
    if known := _CLAUDE_ID_RE.fullmatch(name):
        family, major, minor = known.groups()
        shown = f"{family.capitalize()} {major}" + (f".{minor}" if minor else "")
    else:
        shown = _clean_label(label) or name
    levels = efforts if isinstance(efforts, list) else []
    return ClaudeModel(name, shown, tuple(level for level in CLAUDE_EFFORTS if level in levels), fast)


def _first_of_each(models: list[ClaudeModel | None]) -> list[ClaudeModel]:
    """Keep the first row of each model, because an alias row can repeat one.

    Args:
        models: The rows, with ``None`` for a row to skip.

    Returns:
        One row for each model id, in the given order.
    """
    rows: dict[str, ClaudeModel] = {}
    for model in models:
        if model is not None:
            rows.setdefault(model.id, model)
    return list(rows.values())


def parse_claude_models(text: str) -> list[ClaudeModel]:
    """Read the models from Claude Code's answer to ``CLAUDE_INITIALIZE``.

    Args:
        text: The CLI's ``stream-json`` output.

    Returns:
        The models in the CLI's picker order, so its default is first; empty
        when the output has no such answer.
    """
    for line in text.splitlines():
        try:
            message: Any = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or message.get("type") != "control_response":
            continue
        outer = message.get("response")
        answer = outer.get("response") if isinstance(outer, dict) else None
        rows = answer.get("models") if isinstance(answer, dict) else None
        return _first_of_each(
            [
                _claude_model(
                    row.get("resolvedModel") or row.get("value"),
                    row.get("displayName"),
                    row.get("supportedEffortLevels"),
                    row.get("supportsFastMode") is True,
                )
                for row in (rows if isinstance(rows, list) else [])
                if isinstance(row, dict)
            ]
        )
    return []


def parse_claude_catalog(text: str) -> tuple[list[ClaudeModel], frozenset[str]]:
    """Read the model catalog file that Claude Code keeps in its cache folder.

    Args:
        text: The file's JSON.

    Returns:
        The models that the account can pick, and the ids that the catalog
        turns off; both empty for a file with another shape.
    """
    try:
        document: Any = json.loads(text)
        rows = document["catalog"]["config"]["models"]
    except (ValueError, KeyError, TypeError):
        return [], frozenset()
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    listed: list[ClaudeModel | None] = []
    for row in rows:
        runtime = row.get("runtime")
        efforts = runtime.get("effort_levels") if isinstance(runtime, dict) else None
        if not row.get("disabled"):
            listed.append(_claude_model(row.get("id"), row.get("name"), efforts, bool(row.get("fast_mode"))))
    return _first_of_each(listed), frozenset(str(row.get("id")) for row in rows if row.get("disabled"))


def claude_list_pairs(text: str) -> list[tuple[str, str]]:
    """Read Claude Code's answer as a run picker list.

    Args:
        text: The CLI's ``stream-json`` output.

    Returns:
        ``(--model argument, label)`` pairs: the CLI's own models, then the
        older ones that ``--model`` still takes; empty when the CLI listed none.
    """
    live = {model.id: model.label for model in parse_claude_models(text)}
    return list(({**live, **{k: v for k, v in static_cli_models("claude") if k not in live}}).items()) if live else []
