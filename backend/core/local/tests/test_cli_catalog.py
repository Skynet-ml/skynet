"""Tests for the coding CLI model catalog."""

from __future__ import annotations

import json
import re

import pytest

from core.local.cli_catalog import (
    CLI_EFFORTS,
    CLI_FAST,
    CLI_LABELS,
    CLI_MODELS,
    MAX_MODEL_NAME_LENGTH,
    MODEL_NAME_PATTERN,
    cli_efforts,
    cli_fast,
    cli_model_arg,
    codex_picker_label,
    current_cli_slug,
    parse_agy_models,
    parse_codex_models,
    static_cli_models,
)

# Trimmed from codex 0.177.4 ``debug models``.
CODEX_MODELS_JSON = json.dumps(
    {
        "models": [
            {"slug": "gpt-6.3-astra", "visibility": "list", "display_name": "GPT-6.3-Astra"},
            {"slug": "gpt-6-sol", "visibility": "list", "display_name": "  GPT-6-Sol  "},
            {"slug": "gpt-reserve", "visibility": "hide", "display_name": "Reserve"},
            {"slug": "Bad Name; rm", "visibility": "list", "display_name": "Bad"},
            {"slug": "gpt-no-label", "visibility": "list"},
        ]
    }
)

# Trimmed from agy 1.5.25 ``models``.
AGY_MODELS_TEXT = (
    "Fetching available models...\n"
    "gemini-4-neon-high\tGemini 4 Neon (High)\n"
    "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n"
    "claude-opus-5-5-low\tClaude Opus 5.5 (Low)\n"
    "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
    "gemini-4-orchestrator\tOrchestrator\n"
)


def test_cli_model_arg_maps_slug_to_cli_name() -> None:
    """Each CLI gets its own ``--model`` name for a catalog slug."""
    assert cli_model_arg("claude", "anthropic/claude-sonnet-4.6") == "claude-sonnet-4-6"
    assert cli_model_arg("claude", "anthropic/claude-haiku-5.5") == "claude-haiku-5-5"
    assert cli_model_arg("codex", "openai/gpt-6-sol") == "gpt-6-sol"


def test_cli_model_arg_rejects_unmapped_slug() -> None:
    """A slug the CLI does not serve raises instead of guessing a name."""
    with pytest.raises(ValueError, match="no model"):
        cli_model_arg("codex", "anthropic/claude-sonnet-4.6")
    with pytest.raises(ValueError, match="Unknown CLI"):
        cli_model_arg("gemini", "google/gemini-3.5-flash")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unknown CLI"):
        cli_model_arg("droid", "anthropic/claude-haiku-4.5")  # type: ignore[arg-type]


def test_every_cli_has_models() -> None:
    """The catalog covers the three CLIs, and Droid is not one."""
    assert set(CLI_MODELS) == {"codex", "claude", "antigravity"}
    assert all(CLI_MODELS[cli] for cli in CLI_MODELS)


def test_every_cli_model_has_an_effort_row() -> None:
    """Every slug a CLI runs has its own effort levels, in ladder order, from the known ladder."""
    ladder = ["low", "medium", "high", "xhigh", "max"]
    for cli, models in CLI_MODELS.items():
        assert set(CLI_EFFORTS[cli]) == set(models)
        for levels in CLI_EFFORTS[cli].values():
            assert levels
            assert list(levels) == [level for level in ladder if level in levels]


@pytest.mark.parametrize(
    ("cli", "slug", "levels"),
    [
        ("claude", "anthropic/claude-opus-5.5", ("low", "medium", "high", "xhigh", "max")),
        ("claude", "anthropic/claude-haiku-5.5", ("low", "medium", "high", "xhigh", "max")),
        ("claude", "anthropic/claude-opus-4.6", ("low", "medium", "high", "max")),
        ("claude", "anthropic/claude-sonnet-4.6", ("low", "medium", "high", "max")),
        ("claude", "anthropic/claude-opus-4.5", ("low", "medium", "high")),
        ("claude", "anthropic/claude-sonnet-4.5", ()),
        ("claude", "anthropic/claude-haiku-4.5", ()),
        ("codex", "openai/gpt-6.1-sol", ("low", "medium", "high", "xhigh", "max")),
        ("codex", "openai/gpt-5.6-luna", ("low", "medium", "high", "xhigh", "max")),
        ("codex", "openai/gpt-6-luna", ("low", "medium", "high", "xhigh", "max")),
        ("claude", "anthropic/claude-opus-4.7", ("low", "medium", "high", "xhigh", "max")),
        ("claude", "anthropic/claude-unknown", ()),
        ("antigravity", "google/gemini-4-neon", ("low", "medium", "high", "xhigh")),
        ("antigravity", "google/gemini-4-carbon", ("low", "medium", "high")),
        ("antigravity", "anthropic/claude-opus-5.5", ("low", "medium", "high")),
        ("antigravity", "google/gemini-3.8-flash", ()),
        ("droid", "anthropic/claude-opus-5.5", ()),
    ],
)
def test_cli_efforts_gives_the_levels_the_cli_takes(cli: str, slug: str, levels: tuple[str, ...]) -> None:
    """Older Claude models take fewer levels, and an unknown CLI or slug takes none.

    Args:
        cli: The CLI.
        slug: The catalog slug.
        levels: The levels the CLI takes for it.
    """
    assert cli_efforts(cli, slug) == levels


def test_no_cli_model_offers_a_retired_level() -> None:
    """Ultra and ultracode only add subagents, so no CLI model lists them."""
    for cli in CLI_EFFORTS:
        for slug, levels in CLI_EFFORTS[cli].items():
            assert not {"ultra", "ultracode"} & set(levels), slug


@pytest.mark.parametrize(
    ("cli", "slug", "fast"),
    [
        ("claude", "anthropic/claude-opus-5.5", True),
        ("claude", "anthropic/claude-opus-4.8", True),
        ("claude", "anthropic/claude-opus-4.7", False),
        ("claude", "anthropic/claude-sonnet-5.5", False),
        ("codex", "openai/gpt-6.1-sol", True),
        ("codex", "openai/gpt-5.6-luna", True),
        ("codex", "openai/gpt-unknown", False),
        ("antigravity", "google/gemini-4-neon", False),
        ("droid", "anthropic/claude-opus-5.5", False),
    ],
)
def test_cli_fast_names_the_models_with_fast_mode(cli: str, slug: str, fast: bool) -> None:
    """Fast mode is on every Codex model and on Claude's Opus 4.8 and Opus 5 models only.

    Args:
        cli: The CLI.
        slug: The catalog slug.
        fast: Whether the model takes fast mode on ``cli``.
    """
    assert cli_fast(cli, slug) is fast


def test_every_fast_model_is_a_cli_model() -> None:
    """The fast table names only slugs the CLI runs."""
    for cli, slugs in CLI_FAST.items():
        assert slugs <= set(CLI_MODELS[cli])


@pytest.mark.parametrize("slug", ["anthropic/claude-sonnet-4.5", "anthropic/claude-haiku-4.5"])
def test_a_removed_cli_model_runs_the_default(slug: str) -> None:
    """A stored pick of a removed Claude slug runs the CLI's default model."""
    default = next(iter(CLI_MODELS["claude"]))
    assert current_cli_slug("claude", slug) == default
    assert cli_model_arg("claude", slug) == CLI_MODELS["claude"][default]
    assert current_cli_slug("claude", "anthropic/claude-unknown-1") is None
    with pytest.raises(ValueError):
        cli_model_arg("claude", "anthropic/claude-unknown-1")


@pytest.mark.parametrize(
    ("slug", "model_arg"),
    [
        ("google/gemini-4-neon", "gemini-4-neon"),
        ("google/gemini-4-carbon", "gemini-4-carbon"),
        ("google/gemini-4-hydrogen", "gemini-4-hydrogen"),
        ("anthropic/claude-opus-5.5", "claude-opus-5-5"),
        ("anthropic/claude-sonnet-5.5", "claude-sonnet-5-5"),
    ],
)
def test_antigravity_runs_the_gemini_model_without_an_effort_suffix(slug: str, model_arg: str) -> None:
    """agy takes the ``agy models`` family name; the effort goes in its own ``--effort`` flag.

    Args:
        slug: The catalog slug.
        model_arg: The ``--model`` value agy takes.
    """
    assert cli_model_arg("antigravity", slug) == model_arg


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("GPT-6.3-Astra", "GPT-6.3 Astra"),
        ("gpt-6-sol", "GPT-6 Sol"),
        ("gpt-oss-big", "GPT-Oss-Big"),
        ("Codex Mini", "Codex Mini"),
    ],
)
def test_codex_picker_label_matches_the_codex_app(name: str, label: str) -> None:
    """A ``gpt-<digit>`` name keeps ``GPT-`` and joins its later parts with spaces.

    Args:
        name: The ``display_name`` that Codex lists.
        label: The name that the Codex app shows.
    """
    assert codex_picker_label(name) == label


def test_parse_codex_models_keeps_listed_safe_models_in_order() -> None:
    """Hidden models and unsafe names are dropped; a model with no name shows its slug."""
    assert parse_codex_models(CODEX_MODELS_JSON) == [
        ("gpt-6.3-astra", "GPT-6.3 Astra"),
        ("gpt-6-sol", "GPT-6 Sol"),
        ("gpt-no-label", "gpt-no-label"),
    ]


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"models": 3}'])
def test_parse_codex_models_reads_bad_output_as_empty(text: str) -> None:
    """Output that is not the expected JSON lists no models.

    Args:
        text: The command output.
    """
    assert parse_codex_models(text) == []


def test_parse_agy_models_lists_each_family_once_without_the_effort() -> None:
    """Each family gets one row with its label and no effort suffix; rows with no effort are skipped."""
    assert parse_agy_models(AGY_MODELS_TEXT) == [
        ("gemini-4-neon", "Gemini 4 Neon"),
        ("claude-opus-5-5", "Claude Opus 5.5"),
    ]


def test_static_cli_models_list_every_cli_model_in_picker_order() -> None:
    """The fallback list names each catalog model once, with the CLI's own argument and label."""
    for cli, labels in CLI_LABELS.items():
        assert set(labels) == set(CLI_MODELS[cli])
        assert static_cli_models(cli) == [(CLI_MODELS[cli][slug], label) for slug, label in labels.items()]
    assert static_cli_models("claude")[0] == ("claude-opus-5-5", "Opus 5.5")
    assert static_cli_models("codex")[0] == ("gpt-6.1-sol", "GPT-6.1 Sol")
    # The proposer accepts only a name that passes this check, so every listed model must pass it.
    for cli in CLI_LABELS:
        for arg, _label in static_cli_models(cli):
            assert re.fullmatch(MODEL_NAME_PATTERN, arg)
            assert len(arg) <= MAX_MODEL_NAME_LENGTH
