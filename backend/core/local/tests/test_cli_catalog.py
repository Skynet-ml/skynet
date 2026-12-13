"""Tests for the subscription model catalog and its model-id parser."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core import config
from core.local import cli_catalog
from core.local.cli_catalog import (
    CLI_EFFORTS,
    CLI_FAST,
    CLI_LABELS,
    CLI_MODELS,
    MIN_VERSIONS,
    ListedModel,
    cli_efforts,
    cli_fast,
    cli_label,
    cli_model_arg,
    codex_picker_label,
    current_cli_slug,
    listed_models,
    parse_agy_models,
    parse_codex_models,
    parse_subscription_model_id,
    set_listed_models,
)

# Trimmed from codex 0.177.4 `debug models`.
CODEX_MODELS_JSON = json.dumps(
    {
        "models": [
            {
                "slug": "gpt-6.3-astra",
                "display_name": "GPT-6.3-Astra",
                "visibility": "list",
                "supported_reasoning_levels": [{"effort": "low"}, {"effort": "xhigh"}, {"effort": "ultra"}],
                "additional_speed_tiers": ["fast", "ultrafast"],
            },
            {
                "slug": "gpt-6-sol",
                "display_name": "GPT-6-Sol\n" + "x" * 90,
                "visibility": "list",
                "supported_reasoning_levels": [{"effort": "high"}],
            },
            {"slug": "gpt-reserve", "visibility": "hide", "supported_reasoning_levels": []},
            {"slug": "Bad Name; rm", "visibility": "list"},
        ]
    }
)

# Trimmed from agy 1.5.25 `models`.
AGY_MODELS_TEXT = (
    "Fetching available models...\n"
    "gemini-4-neon-high\tGemini 4 Neon (High)\n"
    "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n"
    "claude-opus-5-5-low\tClaude Opus 5.5 (Low)\n"
    "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
    "gemini-4-orchestrator\tOrchestrator\n"
)


@pytest.fixture(autouse=True)
def _no_listed_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test with no listed models, and leave none behind.

    Args:
        monkeypatch: Pytest fixture that keeps the saved lists of this machine out.
    """
    monkeypatch.setattr(cli_catalog, "_LISTED", {})
    monkeypatch.setattr(cli_catalog, "_listed_loaded", True)


def test_parse_codex_models_keeps_listed_models_with_known_efforts() -> None:
    """Hidden models, unsafe names and unknown effort levels are dropped."""
    listed = parse_codex_models(CODEX_MODELS_JSON)

    assert listed == {
        "openai/gpt-6.3-astra": ListedModel(
            arg="gpt-6.3-astra", efforts=("low", "xhigh"), fast=True, label="GPT-6.3 Astra"
        ),
        # An overlong name shows no label rather than a cut one.
        "openai/gpt-6-sol": ListedModel(arg="gpt-6-sol", efforts=("high",), fast=False),
    }


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"models": 3}'])
def test_parse_codex_models_reads_bad_output_as_empty(text: str) -> None:
    """Output that is not the expected JSON lists no models.

    Args:
        text: CLI output that is not a usable model list.
    """
    assert parse_codex_models(text) == {}


def test_parse_agy_models_groups_efforts_by_family() -> None:
    """Each family gets its catalog slug and efforts; rows with no effort are skipped."""
    listed = parse_agy_models(AGY_MODELS_TEXT)

    assert listed == {
        "google/gemini-4-neon": ListedModel(
            arg="gemini-4-neon", efforts=("high", "xhigh"), fast=False, label="Gemini 4 Neon"
        ),
        "anthropic/claude-opus-5.5": ListedModel(
            arg="claude-opus-5-5", efforts=("low", "high"), fast=False, label="Claude Opus 5.5"
        ),
    }


def test_every_cli_model_has_the_name_its_cli_shows() -> None:
    """Each static slug has a label, and the label table names only static slugs."""
    for cli, models in CLI_MODELS.items():
        assert set(CLI_LABELS[cli]) == set(models)
    assert cli_label("claude", "anthropic/claude-opus-5.5") == "Opus 5.5"
    assert cli_label("antigravity", "anthropic/claude-opus-5.5") == "Claude Opus 5.5"
    assert cli_label("codex", "openai/unknown") == ""


def test_a_listed_model_shows_the_name_its_cli_gave() -> None:
    """A listed model takes the CLI's own name, also through the saved file."""
    set_listed_models("codex", parse_codex_models(CODEX_MODELS_JSON))

    assert cli_label("codex", "openai/gpt-6.3-astra") == "GPT-6.3 Astra"
    assert cli_label("codex", "openai/gpt-6-sol") == "GPT-6 Sol"


@pytest.mark.parametrize(
    ("display_name", "shown"),
    [
        # The names ``codex debug models`` gave (0.177.4) and the Codex app showed.
        ("GPT-6.3-Astra", "GPT-6.3 Astra"),
        ("GPT-6.2-Sol", "GPT-6.2 Sol"),
        ("GPT-6.1 Terra", "GPT-6.1 Terra"),
        ("GPT-6-Luna", "GPT-6 Luna"),
        ("GPT-5.6-Luna", "GPT-5.6 Luna"),
        ("GPT-Reserve", "GPT-Reserve"),
        ("gpt-6-sol", "GPT-6 Sol"),
        ("Codex Auto Review", "Codex Auto Review"),
        ("", ""),
    ],
)
def test_a_codex_name_shows_as_the_codex_app_shows_it(display_name: str, shown: str) -> None:
    """Codex names follow the Codex app's composer rule, not the raw ``display_name``.

    Args:
        display_name: The name ``codex debug models`` gave.
        shown: The name the Codex app shows.
    """
    assert codex_picker_label(display_name) == shown


def test_listed_model_runs_like_a_catalog_model() -> None:
    """A model the CLI listed is accepted, with its own argument, efforts and fast mode."""
    set_listed_models("codex", parse_codex_models(CODEX_MODELS_JSON))

    assert current_cli_slug("codex", "openai/gpt-6.3-astra") == "openai/gpt-6.3-astra"
    assert cli_model_arg("codex", "openai/gpt-6.3-astra") == "gpt-6.3-astra"
    assert cli_efforts("codex", "openai/gpt-6.3-astra") == ("low", "xhigh")
    assert cli_fast("codex", "openai/gpt-6.3-astra") is True
    # The static table keeps its own entry for a slug it names.
    assert cli_efforts("codex", "openai/gpt-6-sol") == CLI_EFFORTS["codex"]["openai/gpt-6-sol"]
    assert cli_fast("codex", "openai/gpt-6-sol") is True
    assert cli_label("codex", "openai/gpt-6-sol") == CLI_LABELS["codex"]["openai/gpt-6-sol"]


def test_unlisted_model_is_still_refused() -> None:
    """A slug that neither the table nor the CLI names still has no model."""
    assert current_cli_slug("codex", "openai/gpt-6.3-astra") is None
    with pytest.raises(ValueError, match="no model"):
        cli_model_arg("codex", "openai/gpt-6.3-astra")


@pytest.mark.parametrize(
    ("model_id", "expected"),
    [
        ("subscription/claude/anthropic/claude-sonnet-4.6", ("claude", "anthropic/claude-sonnet-4.6")),
        ("subscription/codex/openai/gpt-6-sol", ("codex", "openai/gpt-6-sol")),
        ("subscription/codex/openai/gpt-6-sol/", ("codex", "openai/gpt-6-sol")),
        ("subscription/antigravity/google/gemini-4-neon", ("antigravity", "google/gemini-4-neon")),
    ],
)
def test_parse_subscription_model_id_splits_cli_and_slug(model_id: str, expected: tuple[str, str]) -> None:
    """A well-formed id gives its CLI and catalog slug.

    Args:
        model_id: The wire model id.
        expected: The ``(cli, slug)`` pair it must give.
    """
    assert parse_subscription_model_id(model_id) == expected


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic/claude-sonnet-4.6",
        "openrouter/subscription/claude/anthropic/claude-sonnet-4.6",
        "subscription/gemini/google/gemini-3.5-flash",
        "subscription/droid/z-ai/glm-5.3",
        "subscription/claude",
        "subscription/claude/",
        "",
    ],
)
def test_parse_subscription_model_id_rejects_other_ids(model_id: str) -> None:
    """An id without the prefix, a known CLI and a slug gives ``None``.

    Args:
        model_id: The wire model id.
    """
    assert parse_subscription_model_id(model_id) is None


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


def test_every_cli_has_models_and_a_minimum_version() -> None:
    """The catalog and the version table cover the same three CLIs, and Droid is not one."""
    assert set(CLI_MODELS) == set(MIN_VERSIONS) == {"codex", "claude", "antigravity"}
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


def test_saved_lists_load_in_a_process_that_never_probed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run's spawned child, or a restarted backend, runs the models the last probe saved.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    set_listed_models("codex", parse_codex_models(CODEX_MODELS_JSON), str(tmp_path))
    assert (tmp_path / cli_catalog.LISTED_MODELS_FILENAME).exists()

    monkeypatch.setattr(cli_catalog, "_LISTED", {})
    monkeypatch.setattr(cli_catalog, "_listed_loaded", False)
    monkeypatch.setattr(config.settings, "local_state_dir", str(tmp_path))

    assert cli_model_arg("codex", "openai/gpt-6.3-astra") == "gpt-6.3-astra"
    assert cli_efforts("codex", "openai/gpt-6.3-astra") == ("low", "xhigh")
    assert cli_fast("codex", "openai/gpt-6.3-astra") is True
    assert cli_label("codex", "openai/gpt-6.3-astra") == "GPT-6.3 Astra"


def test_a_fresh_interpreter_reads_the_saved_lists(tmp_path: Path) -> None:
    """A new Python process, like the run child that ``spawn`` starts, sees the saved models.

    Args:
        tmp_path: Temporary directory for the test files.
    """
    set_listed_models("codex", parse_codex_models(CODEX_MODELS_JSON), str(tmp_path))
    env = {**os.environ, "SKYNET_LOCAL_STATE_DIR": str(tmp_path), "APP_LOCAL_STATE_DIR": str(tmp_path)}
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from core.local.cli_catalog import cli_model_arg; print(cli_model_arg('codex', 'openai/gpt-6.3-astra'))",
        ],
        cwd=Path(cli_catalog.__file__).parents[2],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "gpt-6.3-astra"


def test_saved_lists_drop_malformed_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved entry with an unsafe name or a bad field drops; a static slug keeps its table entry.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    (tmp_path / cli_catalog.LISTED_MODELS_FILENAME).write_text(
        json.dumps(
            {
                "codex": {
                    "openai/gpt-ok": {"arg": "gpt-ok", "efforts": ["high", "turbo"], "fast": False, "label": 7},
                    "openai/gpt-bad": {"arg": "gpt bad; rm", "efforts": [], "fast": False},
                    "openai/gpt-nofast": {"arg": "gpt-nofast", "efforts": [], "fast": "yes"},
                    "openai/gpt-6-sol": {"arg": "other", "efforts": [], "fast": False},
                },
                "unknown-cli": {"x/y": {"arg": "y", "efforts": [], "fast": False}},
            }
        )
    )
    monkeypatch.setattr(cli_catalog, "_LISTED", {})
    monkeypatch.setattr(cli_catalog, "_listed_loaded", False)
    monkeypatch.setattr(config.settings, "local_state_dir", str(tmp_path))

    assert listed_models("codex") == {
        "openai/gpt-ok": ListedModel(arg="gpt-ok", efforts=("high",), fast=False),
        "openai/gpt-6-sol": ListedModel(arg="other", efforts=(), fast=False),
    }
    assert cli_model_arg("codex", "openai/gpt-6-sol") == CLI_MODELS["codex"]["openai/gpt-6-sol"]
    assert listed_models("unknown-cli") == {}


def test_a_new_order_alone_is_saved_and_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A list that only changes its order is saved, and loads in that order.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    first = ListedModel(arg="gpt-a", efforts=(), fast=False)
    second = ListedModel(arg="gpt-b", efforts=(), fast=False)
    set_listed_models("codex", {"openai/gpt-a": first, "openai/gpt-b": second}, str(tmp_path))
    set_listed_models("codex", {"openai/gpt-b": second, "openai/gpt-a": first}, str(tmp_path))
    monkeypatch.setattr(cli_catalog, "_LISTED", {})
    monkeypatch.setattr(cli_catalog, "_listed_loaded", False)
    monkeypatch.setattr(config.settings, "local_state_dir", str(tmp_path))

    assert list(listed_models("codex")) == ["openai/gpt-b", "openai/gpt-a"]


def test_an_old_saved_codex_name_loads_as_the_codex_app_shows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file saved before the naming rule shows Codex names the new way; other CLIs keep theirs.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    (tmp_path / cli_catalog.LISTED_MODELS_FILENAME).write_text(
        json.dumps(
            {
                "codex": {
                    "openai/gpt-6.3-astra": {
                        "arg": "gpt-6.3-astra",
                        "efforts": [],
                        "fast": False,
                        "label": "GPT-6.3-Astra",
                    }
                },
                "antigravity": {"google/gpt-9-x": {"arg": "gpt-9-x", "efforts": [], "fast": False, "label": "GPT-9-X"}},
            }
        )
    )
    monkeypatch.setattr(cli_catalog, "_LISTED", {})
    monkeypatch.setattr(cli_catalog, "_listed_loaded", False)
    monkeypatch.setattr(config.settings, "local_state_dir", str(tmp_path))

    assert listed_models("codex")["openai/gpt-6.3-astra"].label == "GPT-6.3 Astra"
    assert listed_models("antigravity")["google/gpt-9-x"].label == "GPT-9-X"


def test_a_malformed_saved_file_loads_no_lists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken file gives only the static models, with no error.

    Args:
        tmp_path: Temporary directory for the test files.
        monkeypatch: Pytest fixture that patches the code under test.
    """
    (tmp_path / cli_catalog.LISTED_MODELS_FILENAME).write_text("{not json")
    monkeypatch.setattr(cli_catalog, "_LISTED", {})
    monkeypatch.setattr(cli_catalog, "_listed_loaded", False)
    monkeypatch.setattr(config.settings, "local_state_dir", str(tmp_path))

    assert listed_models("codex") == {}
    assert current_cli_slug("codex", "openai/gpt-6.3-astra") is None
