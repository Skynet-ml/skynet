"""Validate upstream engine input shapes and proposer runtime serialization."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from core.models import blackbox as blackbox_models
from core.models.blackbox import (
    LOCAL_CLI_LOCAL_ONLY,
    REFLECTION_MODEL_REQUIRED,
    SHINKA_NEEDS_API_MODEL,
    STORED_PAYLOAD_CONTEXT,
    SUBSCRIPTION_MAX_PARALLEL_SESSIONS,
    TARGET_RETIRED,
    BlackboxProposer,
    BlackboxRepoSecret,
    BlackboxRepoSource,
    BlackboxRunRequest,
    BlackboxShinkaSettings,
    BlackboxTarget,
)
from core.models.common import SUBSCRIPTION_PROPOSER_ONLY, ModelConfig


def _payload(**overrides: Any) -> dict[str, Any]:
    """Build a deterministic single-GEPA repository request without executing code.

    Args:
        **overrides: Fields replacing the base request values.

    Returns:
        JSON-compatible input for request validation.
    """
    return _repo_request(**{"strategy": {"mode": "single", "engine": "gepa"}, **overrides})


def test_vercel_is_the_only_proposer_runtime() -> None:
    """Default new requests to the managed sandbox."""
    request = BlackboxRunRequest.model_validate(_payload())

    assert request.proposer_runtime == "vercel"


@pytest.mark.parametrize("engine", ["shinka_evolve", "autoresearch"])
@pytest.mark.parametrize("runtime", ["worker", "vercel"])
def test_native_engine_normalizes_legacy_runtime_without_requiring_agent_target(engine: str, runtime: str) -> None:
    """Run legacy and current inputs in Vercel while keeping evaluation independent.

    Args:
        engine: Native upstream optimizer.
        runtime: Current or retired execution value.
    """
    request = BlackboxRunRequest.model_validate(
        _payload(strategy={"mode": "single", "engine": engine}, proposer_runtime=runtime)
    )

    assert request.target.kind == "repo"
    assert request.model_dump(by_alias=True)["proposer_runtime"] == "vercel"


def test_unknown_proposer_runtime_is_rejected() -> None:
    """Reject an unsupported runtime rather than silently selecting it."""
    with pytest.raises(ValidationError, match="proposer_runtime"):
        BlackboxRunRequest.model_validate(_payload(proposer_runtime="local"))


@pytest.mark.parametrize(
    ("strategy", "supported"),
    [
        ({"mode": "single", "engine": "shinka_evolve"}, True),
        ({"mode": "single", "engine": "autoresearch"}, False),
        ({"mode": "single", "engine": "gepa"}, False),
        ({"mode": "single", "engine": "best_of_n"}, False),
        ({"mode": "auto"}, False),
    ],
)
def test_iteration_limit_requires_single_shinka_evolve(strategy: dict[str, str], supported: bool) -> None:
    """Reject iteration limits that the selected upstream recipe cannot honor.

    Args:
        strategy: Requested upstream recipe.
        supported: Whether the recipe honors an iteration cap.
    """
    payload = _payload(strategy=strategy, budget={"max_scorer_runs": 20, "max_iterations": 3})
    if supported:
        request = BlackboxRunRequest.model_validate(payload)
        assert request.budget.max_iterations == 3
    else:
        with pytest.raises(ValidationError, match="iteration limit is only supported by single ShinkaEvolve"):
            BlackboxRunRequest.model_validate(payload)

    payload["budget"]["max_iterations"] = None
    assert BlackboxRunRequest.model_validate(payload).budget.max_iterations is None


@pytest.mark.parametrize("value", [0.9, None])
def test_a_new_request_with_the_retired_stop_score_names_the_outcome_target(value: float | None) -> None:
    """A new request that still sends ``budget.stop_at_score``, even as null, gets an error naming the file key."""
    payload = _payload(budget={"max_scorer_runs": 20, "stop_at_score": value})

    with pytest.raises(ValidationError, match=r"\[outcome\] target in ascent\.toml"):
        BlackboxRunRequest.model_validate(payload)


def test_a_stored_payload_with_the_retired_stop_score_still_loads() -> None:
    """A stored run keeps its retired stop score privately; the public model and its dump have no such key."""
    payload = _payload(budget={"max_scorer_runs": 20, "stop_at_score": 0.9})

    request = BlackboxRunRequest.model_validate(payload, context=blackbox_models.STORED_PAYLOAD_CONTEXT)

    assert request.budget.max_scorer_runs == 20
    assert request.budget._legacy_stop_at_score == 0.9
    assert "stop_at_score" not in request.model_dump()["budget"]
    assert "stop_at_score" not in request.model_dump(mode="json")["budget"]


@pytest.mark.parametrize("value", [None, "0.9", True, float("nan"), float("inf")])
def test_a_stored_retired_stop_score_that_is_not_a_finite_number_gives_none(value: object) -> None:
    """A stored null or a value of another type loads with no legacy stop score and no crash."""
    payload = _payload(budget={"max_scorer_runs": 20, "stop_at_score": value})

    request = BlackboxRunRequest.model_validate(payload, context=blackbox_models.STORED_PAYLOAD_CONTEXT)

    assert request.budget._legacy_stop_at_score is None


def test_a_new_request_has_no_legacy_stop_score_and_the_schema_has_no_stop_score() -> None:
    """A new request has no legacy stop score, and no JSON schema names the retired key."""
    request = BlackboxRunRequest.model_validate(_payload(budget={"max_scorer_runs": 20}))

    assert request.budget._legacy_stop_at_score is None
    assert "stop_at_score" not in blackbox_models.BlackboxBudget.model_json_schema()["properties"]
    assert "stop_at_score" not in json.dumps(BlackboxRunRequest.model_json_schema())


def _repo_request(**overrides: object) -> dict:
    """Build a valid repository run payload, with ``overrides`` applied.

    Args:
        **overrides: Top-level request fields to replace.

    Returns:
        The request payload.
    """
    payload = {
        "recipe": "repo",
        "scorer": {"kind": "python", "metric_code": "def score(repo_path):\n    return 1.0\n"},
        "reflection_model_config": {"name": "gpt-4o"},
        "budget": {"max_evals": 10},
        "strategy": {"mode": "single", "engine": "autoresearch"},
        "target": {
            "kind": "repo",
            "repo": {"repository": "octo/hello", "branch": "main", "editable_paths": ["src/"]},
        },
    }
    payload.update(overrides)
    return payload


def test_repo_run_starts_from_the_empty_patch() -> None:
    """A repository run needs no seed or objective; its seed is the empty patch."""
    request = BlackboxRunRequest.model_validate(_repo_request())
    assert request.seed_candidate == ""
    assert request.target.repo is not None
    assert request.target.repo.editable_paths == ["src"]


def test_repo_run_refuses_a_task_model() -> None:
    """A repository run scores the checkout itself, so a task model has nothing to run (SKY-834)."""
    with pytest.raises(ValidationError, match="does not apply to a repository run"):
        BlackboxRunRequest.model_validate(_repo_request(task_model_config={"name": "gpt-4o-mini"}))


def test_repo_run_accepts_auto_mode() -> None:
    """Auto mode takes a repository: it is the default way to optimize one."""
    request = BlackboxRunRequest.model_validate(_repo_request(strategy={"mode": "auto"}))
    assert request.strategy.mode == "auto"


def test_repo_run_rejects_a_single_engine_that_does_not_edit_a_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """A single engine outside the repository set still fails validation.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(blackbox_models, "BLACKBOX_REPO_ENGINES", frozenset({"gepa"}))
    with pytest.raises(ValidationError, match="repository target"):
        BlackboxRunRequest.model_validate(_repo_request(strategy={"mode": "single", "engine": "best_of_n"}))


@pytest.mark.parametrize("engine", ["gepa", "best_of_n", "autoresearch", "shinka_evolve"])
def test_repo_run_accepts_every_checkout_editing_engine(engine: str) -> None:
    """Every single engine drives a coding agent through the checkout."""
    request = BlackboxRunRequest.model_validate(_repo_request(strategy={"mode": "single", "engine": engine}))
    assert request.strategy.engine == engine


@pytest.mark.parametrize("engine", ["meta_harness", "autosaddler"])
def test_a_removed_engine_gets_a_clear_error(engine: str) -> None:
    """A request that names a removed engine says the engine is gone and names the engines that stay (SKY-1105)."""
    with pytest.raises(ValidationError, match=r"engines are removed\. Choose GEPA, Best-of-N, AutoResearch"):
        BlackboxRunRequest.model_validate(_repo_request(strategy={"mode": "single", "engine": engine}))


def test_repo_run_rejects_a_multi_part_seed() -> None:
    """The starting point of a repository run is its commit, never named parts."""
    with pytest.raises(ValidationError, match="multi-part"):
        BlackboxRunRequest.model_validate(_repo_request(seed_candidate={"a": "b"}))


@pytest.mark.parametrize("path", ["/etc", "../up", "src/../../x", ".git", ".git/hooks", "", "a//b"])
def test_editable_paths_must_stay_inside_the_repository(path: str) -> None:
    """Absolute paths, parent walks, empty segments and .git are refused."""
    with pytest.raises(ValidationError):
        BlackboxRepoSource(repository="octo/hello", editable_paths=[path])


@pytest.mark.parametrize("drafts", [{"src": "x", "src/app.py": "y"}, {"a/b": "x", "a/b/c/d.py": "y"}])
def test_a_draft_file_under_another_draft_file_is_refused(drafts: dict[str, str]) -> None:
    """A path cannot be both a draft file and a folder of another, as the trusted parent cannot write both."""
    with pytest.raises(ValidationError, match="lies under another draft file"):
        BlackboxRepoSource(repository="octo/hello", editable_paths=["src"], draft_files=drafts)
    assert BlackboxRepoSource(
        repository="octo/hello", editable_paths=["src"], draft_files={"src/a.py": "x", "src/ab.py": "y"}
    ).draft_files


@pytest.mark.parametrize("text", ["", "  \n\t"])
def test_an_empty_ascent_toml_draft_is_refused(text: str) -> None:
    """An empty ascent.toml draft would replace the repository's file with one that names no run."""
    with pytest.raises(ValidationError, match=r"ascent\.toml is empty"):
        BlackboxRepoSource(repository="octo/hello", editable_paths=["src"], draft_files={"ascent.toml": text})
    assert BlackboxRepoSource(
        repository="octo/hello", editable_paths=["src"], draft_files={"README.md": ""}
    ).draft_files == {"README.md": ""}


@pytest.mark.parametrize(
    ("drafts", "sent", "stored"),
    [
        ({"ascent.toml": "version = 1\n"}, None, "setup_screen"),
        ({"ascent.toml": "version = 1\n"}, "repository", "setup_screen"),
        ({"ascent.toml": "version = 1\n"}, "mcp", "mcp"),
        ({}, None, "repository"),
        ({"README.md": "x"}, None, "repository"),
        ({}, "setup_screen", "repository"),
        ({}, "mcp", "repository"),
    ],
)
def test_the_run_records_where_its_contract_comes_from(drafts: dict[str, str], sent: str | None, stored: str) -> None:
    """The server decides the source: no draft contract is the repository's, and only MCP keeps ``mcp``."""
    source = BlackboxRepoSource(
        repository="octo/hello", editable_paths=["src"], draft_files=drafts, contract_source=sent
    )
    assert source.contract_source == stored


def test_a_stored_run_with_the_retired_draft_file_loads_as_one_with_no_draft_contract() -> None:
    """A run stored before SKY-746 can hold its draft under the old file name; it loads as a plain draft file."""
    retired = "optimize" + ".toml"  # Built from parts so the tree holds no retired name.
    source = BlackboxRepoSource.model_validate(
        {
            "repository": "octo/hello",
            "editable_paths": ["src"],
            "draft_files": {retired: "version = 1\n"},
            "contract_source": "setup_screen",
        }
    )
    assert source.contract_source == "repository"
    assert source.draft_files == {retired: "version = 1\n"}


def test_a_stored_record_with_no_contract_source_loads_as_repository() -> None:
    """A run stored before the field existed has no draft contract, so it reads as the repository's."""
    source = BlackboxRepoSource.model_validate({"repository": "octo/hello", "editable_paths": ["src"]})
    assert source.contract_source == "repository"


@pytest.mark.parametrize("base", ["main", "abc1234", "A" * 40])
def test_the_draft_base_must_be_a_full_commit_id(base: str) -> None:
    """The draft base pins a commit, so a branch name or a short or uppercase id is refused."""
    with pytest.raises(ValidationError):
        BlackboxRepoSource(repository="octo/hello", editable_paths=["src"], draft_base=base)
    pinned = BlackboxRepoSource(repository="octo/hello", editable_paths=["src"], draft_base="a" * 40)
    assert pinned.draft_base == "a" * 40
    assert BlackboxRepoSource(repository="octo/hello", editable_paths=["src"]).draft_base is None


def test_editable_paths_are_normalized_and_deduplicated() -> None:
    """Backslashes and trailing slashes normalize; duplicates collapse; ``.`` means everything."""
    source = BlackboxRepoSource(repository="octo/hello", editable_paths=["src\\lib/", "src/lib", "./"])
    assert source.editable_paths == ["src/lib", "."]


def test_repo_secret_needs_exactly_one_source() -> None:
    """A secret is either typed for this run or picked from the account."""
    with pytest.raises(ValidationError):
        BlackboxRepoSecret(name="TOKEN")
    with pytest.raises(ValidationError):
        BlackboxRepoSecret(name="TOKEN", value="v", saved_secret_id="abc")
    assert BlackboxRepoSecret(name="TOKEN", saved_secret_id="abc").value is None
    assert BlackboxRepoSecret(name="TOKEN", credential_ref="ref", credential_revision=1).value is None
    with pytest.raises(ValidationError):
        BlackboxRepoSecret(name="TOKEN", value="v", credential_ref="ref", credential_revision=1)


def test_repo_secret_names_are_unique() -> None:
    """Two secrets cannot set the same environment variable."""
    with pytest.raises(ValidationError, match="once"):
        BlackboxRepoSource(
            repository="octo/hello",
            editable_paths=["src"],
            secrets=[{"name": "T", "value": "a"}, {"name": "T", "value": "b"}],
        )


def test_repo_field_only_on_repository_targets() -> None:
    """A repo kind needs a repo, and other kinds cannot carry one."""
    with pytest.raises(ValidationError):
        BlackboxTarget(kind="repo")
    with pytest.raises(ValidationError):
        BlackboxTarget(kind="text", repo={"repository": "octo/hello", "editable_paths": ["src"]})


@pytest.mark.parametrize("repository", ["octo", "octo/hello/extra", "octo/hel lo", "https://github.com/octo/hello"])
def test_repository_must_be_owner_slash_name(repository: str) -> None:
    """Only the ``owner/name`` form is accepted."""
    with pytest.raises(ValidationError):
        BlackboxRepoSource(repository=repository, editable_paths=["src"])


def _local_source(path: str, **fields: Any) -> dict[str, Any]:
    """Build a local folder source.

    Args:
        path: The folder path.
        **fields: Extra source fields.

    Returns:
        The source data.
    """
    return {"provider": "local", "path": path, "editable_paths": ["."], **fields}


def test_a_local_source_names_itself_after_its_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """The server fills ``repository`` from the folder name and normalizes the path (SKY-990)."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    folder = tmp_path / "my app!"
    folder.mkdir()

    source = BlackboxRepoSource.model_validate(_local_source(f"{folder}/./", repository="evil/other"))

    assert source.repository == "local/my-app-"
    assert source.path == str(folder)


@pytest.mark.parametrize(
    ("fields", "local_mode", "message"),
    [
        ({"path": "relative/app"}, True, "absolute path"),
        ({"branch": "main"}, True, "no branch"),
        ({"path": "/no/such/folder/here"}, True, "does not exist"),
        ({}, False, "A local folder runs only on this computer."),
    ],
    ids=["relative-path", "branch", "missing-folder", "hosted-deployment"],
)
def test_a_local_source_is_refused_when_it_cannot_run_here(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, fields: dict[str, Any], local_mode: bool, message: str
) -> None:
    """A local source needs local mode and an existing absolute folder, and has no branch."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", local_mode)

    with pytest.raises(ValidationError, match=message):
        BlackboxRepoSource.model_validate({**_local_source(str(tmp_path)), **fields})


def test_a_linked_local_folder_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Staging never follows a linked root, so the request check refuses one too."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "alias").symlink_to(real)

    with pytest.raises(ValidationError, match="does not exist or is not a folder"):
        BlackboxRepoSource.model_validate(_local_source(str(tmp_path / "alias")))


def test_a_stored_local_run_loads_after_its_folder_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """History still loads on another deployment or after the folder moved."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", False)

    source = BlackboxRepoSource.model_validate(
        _local_source("/gone/app"), context=blackbox_models.STORED_PAYLOAD_CONTEXT
    )

    assert source.repository == "local/app"


def test_only_a_local_source_takes_a_path() -> None:
    """A hosted repository never reads a folder on this computer."""
    with pytest.raises(ValidationError, match="Only a local source takes a path"):
        BlackboxRepoSource(repository="octo/hello", editable_paths=["src"], path="/tmp")


@pytest.mark.parametrize(("provider", "allowed"), [(None, True), ("docker", True), ("vercel", False)])
def test_a_local_run_refuses_a_remote_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, provider: str | None, allowed: bool
) -> None:
    """A local folder never leaves this computer, so only the local Docker box runs it."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    request = _repo_request(target={"kind": "repo", "repo": _local_source(str(tmp_path))}, sandbox_provider=provider)

    if allowed:
        assert BlackboxRunRequest.model_validate(request).target.repo.provider == "local"  # type: ignore[union-attr]
    else:
        with pytest.raises(ValidationError, match=r"A local folder runs only on this computer\."):
            BlackboxRunRequest.model_validate(request)


def test_repo_run_needs_a_python_scorer() -> None:
    """A remote endpoint never sees the checkout, so a repository run is scored by Python code."""
    with pytest.raises(ValidationError, match="scored by Python code"):
        BlackboxRunRequest.model_validate(
            _repo_request(scorer={"kind": "remote", "url": "https://scorer.example.com/score"})
        )


def test_shinka_settings_default_to_upstream_values() -> None:
    """Fill every ShinkaEvolve knob from the upstream defaults, with duplicate rejection off."""
    settings = BlackboxShinkaSettings()

    assert settings.num_islands == 2
    assert settings.parent_selection == "weighted"
    assert settings.novelty is False
    assert settings.meta_notes is True
    assert settings.use_text_feedback is True


_PATCH_SETTINGS = {"patch_diff": 0.5, "patch_full": 0.3, "patch_cross": 0.1, "max_patch_attempts": 5}


def test_shinka_settings_drop_the_patch_settings_harness_steps_ignore() -> None:
    """Carry no patch-type mix and no patch attempt count, since every version is a harness step."""
    assert not set(_PATCH_SETTINGS) & set(BlackboxShinkaSettings.model_fields)
    assert not set(_PATCH_SETTINGS) & set(BlackboxShinkaSettings.model_json_schema()["properties"])


def test_shinka_settings_still_load_a_stored_run_with_patch_settings() -> None:
    """Load a stored run that carries the removed patch settings, and drop them."""
    settings = BlackboxShinkaSettings.model_validate({"num_islands": 3, **_PATCH_SETTINGS})

    assert settings.num_islands == 3
    assert not set(_PATCH_SETTINGS) & set(settings.model_dump())


@pytest.mark.parametrize(
    "field",
    [
        {"num_islands": 0},
        {"num_islands": 9},
        {"archive_size": 501},
        {"code_embed_sim_threshold": 0.4},
        {"max_parallel_evaluations": 9},
        {"parent_selection": "random"},
        {"meta_rec_interval": 0},
    ],
)
def test_shinka_settings_reject_out_of_range_values(field: dict[str, Any]) -> None:
    """Hold every knob to the range the submit form offers.

    Args:
        field: One knob set outside its range.
    """
    with pytest.raises(ValidationError):
        BlackboxShinkaSettings(**field)


def test_shinka_accepts_duplicate_rejection() -> None:
    """Accept duplicate rejection with its similarity threshold and attempt limit."""
    settings = BlackboxShinkaSettings(novelty=True, code_embed_sim_threshold=0.95, max_novelty_attempts=2)
    assert settings.novelty is True


def test_shinka_run_accepts_extra_models() -> None:
    """Accept extra optimization models and settings for a single ShinkaEvolve run."""
    request = BlackboxRunRequest.model_validate(
        _payload(
            strategy={"mode": "single", "engine": "shinka_evolve"},
            extra_reflection_model_configs=[{"name": "gpt-4o-mini"}],
            shinka={"num_islands": 3, "meta_notes": False},
        )
    )

    assert [config.name for config in request.extra_reflection_model_settings] == ["gpt-4o-mini"]
    assert request.shinka is not None
    assert request.shinka.num_islands == 3
    assert request.model_dump(by_alias=True)["extra_reflection_model_configs"][0]["name"] == "gpt-4o-mini"


def test_auto_run_accepts_extra_models_for_its_shinka_lane() -> None:
    """Let Auto carry extra optimization models for the ShinkaEvolve lane."""
    request = BlackboxRunRequest.model_validate(
        _payload(strategy={"mode": "auto"}, extra_reflection_model_configs=[{"name": "gpt-4o-mini"}])
    )

    assert len(request.extra_reflection_model_settings) == 1


def test_extra_models_are_rejected_for_other_single_engines() -> None:
    """Refuse extra optimization models a single run of another engine would silently ignore."""
    with pytest.raises(ValidationError, match="only used by ShinkaEvolve"):
        BlackboxRunRequest.model_validate(_payload(extra_reflection_model_configs=[{"name": "gpt-4o-mini"}]))


def test_extra_models_are_capped() -> None:
    """Cap the extra optimization models at four."""
    with pytest.raises(ValidationError):
        BlackboxRunRequest.model_validate(
            _payload(
                strategy={"mode": "single", "engine": "shinka_evolve"},
                extra_reflection_model_configs=[{"name": "gpt-4o-mini"}] * 5,
            )
        )


def test_shinka_accepts_a_repository_target() -> None:
    """A single ShinkaEvolve run can optimize a repository, starting from the empty patch."""
    request = BlackboxRunRequest.model_validate(_repo_request(strategy={"mode": "single", "engine": "shinka_evolve"}))
    assert request.seed_candidate == ""


_RETIRED_TARGETS = [
    {"kind": "text"},
    {"kind": "agent", "model": "openrouter/openai/gpt-4o"},
]


@pytest.mark.parametrize(
    "target",
    # The agent target's own harness and model checks must not answer first.
    [*_RETIRED_TARGETS, {"kind": "agent", "harness": "claude_code", "model": "m"}, {"kind": "agent"}],
)
def test_a_new_text_or_agent_request_is_refused(target: dict[str, str]) -> None:
    """Refuse a new text or agent target, because every run optimizes a repository (SKY-834).

    Args:
        target: The retired target that a new request names.
    """
    payload = {
        "seed_candidate": "candidate",
        "scorer": {"kind": "remote", "url": "https://example.com/score"},
        "reflection_model_config": {"name": "gpt-4o"},
        "target": target,
    }

    with pytest.raises(ValidationError) as refused:
        BlackboxRunRequest.model_validate(payload)
    assert [error["msg"] for error in refused.value.errors()] == [f"Value error, {TARGET_RETIRED}"]
    with pytest.raises(ValidationError, match="Every run optimizes a repository"):
        BlackboxRunRequest.model_validate({key: value for key, value in payload.items() if key != "target"})


@pytest.mark.parametrize("target", _RETIRED_TARGETS)
def test_a_stored_text_or_agent_run_still_loads_for_its_history(target: dict[str, str]) -> None:
    """Load a stored text or agent run, so its history still shows (SKY-834).

    Args:
        target: The retired target of the stored run.
    """
    payload = {
        "seed_candidate": "candidate",
        "scorer": {"kind": "remote", "url": "https://example.com/score"},
        "reflection_model_config": {"name": "gpt-4o"},
        "cases": [{"task": "fix it"}],
        "target": target,
    }

    request = BlackboxRunRequest.model_validate(payload, context=blackbox_models.STORED_PAYLOAD_CONTEXT)

    assert request.target.kind == target["kind"]
    assert request.seed_candidate == "candidate"


def test_a_command_metric_scorer_needs_no_metric_code() -> None:
    """A command ``[metric] entry`` runs in the metric box, so the scorer may carry no code (SKY-738)."""
    request = BlackboxRunRequest.model_validate(_repo_request(scorer={"kind": "python", "command_metric": True}))

    assert request.scorer.command_metric is True
    assert request.scorer.metric_code is None
    with pytest.raises(ValidationError, match="needs metric_code"):
        BlackboxRunRequest.model_validate(_repo_request(scorer={"kind": "python"}))


def test_only_a_local_source_takes_deleted_draft_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """A local source keeps each clean deleted path once; a hosted one refuses them (SKY-997)."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)

    source = BlackboxRepoSource.model_validate(_local_source(str(tmp_path), draft_deleted=["a.py", "a.py", "b/c.py"]))

    assert source.draft_deleted == ["a.py", "b/c.py"]
    with pytest.raises(ValidationError, match="Only a local source"):
        BlackboxRepoSource(repository="acme/app", editable_paths=["src"], draft_deleted=["a.py"])


def test_a_file_swapped_with_a_folder_keeps_its_delete(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """A deleted file under a written path, or above one, is no conflict: the deletes go first (SKY-997)."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)

    source = BlackboxRepoSource.model_validate(
        _local_source(
            str(tmp_path), draft_deleted=["config", "pkg/a.py"], draft_files={"config/a.py": "x\n", "pkg": "p\n"}
        )
    )

    assert source.draft_deleted == ["config", "pkg/a.py"]


@pytest.mark.parametrize(
    ("deleted", "drafts", "message"),
    [
        (["ascent.toml"], {}, "cannot delete ascent.toml"),
        (["a.py"], {"a.py": "x\n"}, "both written and deleted"),
        (["../a.py"], {}, "must stay inside"),
    ],
    ids=["ascent-toml", "same-path", "outside"],
)
def test_a_deleted_draft_path_that_cannot_be_deleted_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, deleted: list[str], drafts: dict[str, str], message: str
) -> None:
    """The contract file, a written path and a path outside the folder cannot be deleted."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)

    with pytest.raises(ValidationError, match=message):
        BlackboxRepoSource.model_validate(_local_source(str(tmp_path), draft_deleted=deleted, draft_files=drafts))


def test_stored_plan_shares_are_ignored() -> None:
    """A stored run or an old client that still sends ``plan_shares`` loads, and the field is dropped (SKY-1144)."""
    request = BlackboxRunRequest.model_validate(
        _repo_request(plan_shares=[{"cli": "codex", "limit": "weekly", "percent": 10}])
    )

    assert "plan_shares" not in request.model_dump(by_alias=True)


@pytest.mark.parametrize("proposer", [{"harness": "claude_code"}, {"subscription_cli": "codex-cli"}])
def test_a_cli_proposer_runs_only_in_the_mac_app(monkeypatch: pytest.MonkeyPatch, proposer: dict[str, str]) -> None:
    """Accept the user's own CLI as the proposer in local mode, and refuse it in the cloud (SKY-1218).

    Args:
        monkeypatch: Pytest fixture for the server mode.
        proposer: The proposer, by its old harness or by its CLI.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    assert BlackboxRunRequest.model_validate(_payload(proposer=proposer)).proposer.harness == "local_cli"

    monkeypatch.setattr(blackbox_models.settings, "local_mode", False)
    with pytest.raises(ValidationError) as refused:
        BlackboxRunRequest.model_validate(_payload(proposer=proposer))
    assert f"Value error, {LOCAL_CLI_LOCAL_ONLY}" in [error["msg"] for error in refused.value.errors()]


def test_a_metric_on_a_cli_runs_only_in_the_mac_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a CLI as the metric's model in the cloud, also with an API proposer.

    Args:
        monkeypatch: Pytest fixture for the server mode.
    """
    payload = _payload(metric_model={"cli": "codex-cli"})
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    assert BlackboxRunRequest.model_validate(payload).metric_model is not None

    monkeypatch.setattr(blackbox_models.settings, "local_mode", False)
    with pytest.raises(ValidationError) as refused:
        BlackboxRunRequest.model_validate(payload)
    assert [error["msg"] for error in refused.value.errors()] == [f"Value error, {LOCAL_CLI_LOCAL_ONLY}"]


def test_only_a_cli_proposer_leaves_out_the_optimization_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Require an API model for an API proposer and for ShinkaEvolve, and none for a CLI proposer.

    Args:
        monkeypatch: Pytest fixture for the server mode.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    payload = _payload()
    del payload["reflection_model_config"]
    cli = {"proposer": {"subscription_cli": "codex-cli"}}

    assert BlackboxRunRequest.model_validate({**payload, **cli}).reflection_model_settings is None
    with pytest.raises(ValidationError, match=REFLECTION_MODEL_REQUIRED):
        BlackboxRunRequest.model_validate(payload)
    with pytest.raises(ValidationError, match=SHINKA_NEEDS_API_MODEL):
        BlackboxRunRequest.model_validate({**payload, **cli, "strategy": {"mode": "single", "engine": "shinka_evolve"}})


def test_a_stored_claude_code_proposer_loads_outside_the_mac_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept a stored Claude Code request outside local mode, as the guest's preflight reads it (SKY-1218).

    Args:
        monkeypatch: Pytest fixture for the server mode.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", False)

    request = BlackboxRunRequest.model_validate(
        _payload(proposer={"harness": "claude_code"}), context=blackbox_models.STORED_PAYLOAD_CONTEXT
    )

    assert request.proposer.harness == "claude_code"


def test_claude_code_stays_out_of_the_cloud_harness_list() -> None:
    """Keep Claude Code out of the harness list that the web wizard offers, and accept no alias for it.

    :func:`test_a_cli_proposer_runs_only_in_the_mac_app` checks the mode refusal.
    """
    assert "claude_code" not in blackbox_models.BLACKBOX_HARNESSES
    with pytest.raises(ValidationError, match="Unknown proposer harness 'claude-code'"):
        BlackboxProposer(harness="claude-code")


@pytest.mark.parametrize("field", ["host_cli", "unknown_setting"])
def test_a_new_request_refuses_an_unknown_proposer_field(field: str) -> None:
    """Refuse a proposer field that the model does not have, also the removed host CLI field (SKY-1219).

    Args:
        field: The field that the proposer does not have.
    """
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        BlackboxRunRequest.model_validate(_repo_request(proposer={field: "codex"}))


def test_a_stored_run_with_the_removed_proposer_fields_still_loads() -> None:
    """Drop the proposer fields that a run stored before SKY-1219 holds, so the run still loads."""
    request = BlackboxRunRequest.model_validate(_repo_request(proposer={"harness": "codex"}))
    stored = request.model_dump(mode="json", by_alias=True)
    stored["proposer"] |= {"host_cli": "codex", "host_cli_auto": True, "host_permission": "default"}

    again = BlackboxRunRequest.model_validate(stored, context=STORED_PAYLOAD_CONTEXT)

    assert again.proposer.harness == "codex"
    assert "host_cli" not in again.proposer.model_dump()


@pytest.mark.parametrize("cli", ["antigravity", "claude", "codex"])
@pytest.mark.parametrize("field", ["task_model_config", "reflection_model_config", "extra_reflection_model_configs"])
def test_no_model_config_runs_on_a_subscription(field: str, cli: str) -> None:
    """Refuse a CLI subscription on every model config; only the proposer takes one (SKY-1246, SKY-1247).

    Args:
        field: The model config field.
        cli: The CLI subscription.
    """
    config = {"name": cli, "subscription_cli": cli}
    overrides: dict[str, Any] = {field: [config] if field.startswith("extra") else config}
    if field.startswith("extra"):
        overrides["strategy"] = {"mode": "single", "engine": "shinka_evolve"}
    with pytest.raises(ValidationError, match=SUBSCRIPTION_PROPOSER_ONLY):
        BlackboxRunRequest.model_validate(_repo_request(**overrides))


def test_a_stored_run_loses_its_task_subscription() -> None:
    """Load a stored run's task subscription without it, so no candidate box mounts a login (SKY-1247)."""
    stored = _repo_request(task_subscription_cli="antigravity")

    request = BlackboxRunRequest.model_validate(stored, context=STORED_PAYLOAD_CONTEXT)

    assert "task_subscription_cli" not in request.model_dump()
    config = ModelConfig.model_validate({"name": "codex", "subscription_cli": "codex"}, context=STORED_PAYLOAD_CONTEXT)
    assert "subscription_cli" not in config.model_dump()


@pytest.mark.parametrize(
    ("proposer", "harness", "cli"),
    [
        ({"subscription_cli": "claude"}, "local_cli", "claude-code"),
        ({"harness": "claude_code"}, "local_cli", "claude-code"),
        ({"harness": "codex", "subscription_cli": "codex"}, "local_cli", "codex-cli"),
        ({"harness": "codex"}, "codex", None),
        ({"harness": "antigravity_cli"}, "local_cli", "antigravity"),
        ({"harness": "pi", "subscription_cli": "acp:goose"}, "local_cli", "acp:goose"),
    ],
)
def test_a_new_request_that_names_a_cli_runs_it_on_the_mac(
    monkeypatch: pytest.MonkeyPatch, proposer: dict[str, str], harness: str, cli: str | None
) -> None:
    """Give every way that a client names a CLI the ``local_cli`` harness; codex alone keeps its model route.

    Args:
        monkeypatch: Pytest fixture for the server mode.
        proposer: The proposer the client sends.
        harness: The harness the request keeps.
        cli: The CLI the request keeps.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    request = BlackboxRunRequest.model_validate(_repo_request(proposer=proposer))

    assert (request.proposer.harness, request.proposer.subscription_cli) == (harness, cli)
    assert not request.proposer.uses_box_login
    again = BlackboxRunRequest.model_validate(request.model_dump(by_alias=True), context=STORED_PAYLOAD_CONTEXT)
    assert (again.proposer.harness, again.proposer.subscription_cli) == (harness, cli)


def test_a_stored_box_login_run_keeps_its_harness_and_is_marked() -> None:
    """A run of the removed box login loads for its history, and does not turn into a run on the Mac."""
    stored = _repo_request(proposer={"harness": "codex", "subscription_cli": "codex"})

    request = BlackboxRunRequest.model_validate(stored, context=STORED_PAYLOAD_CONTEXT)

    assert request.proposer.harness == "codex"
    assert request.proposer.uses_box_login


@pytest.mark.parametrize(
    ("proposer", "message"),
    [
        ({"harness": "hermes", "subscription_cli": "claude"}, "does not run with the hermes harness"),
        ({"harness": "local_cli"}, "local_cli harness needs a subscription_cli"),
    ],
)
def test_a_cli_and_its_harness_come_together(
    monkeypatch: pytest.MonkeyPatch, proposer: dict[str, str], message: str
) -> None:
    """Refuse a CLI on a box harness that never ran one, and the CLI harness with no CLI.

    Args:
        monkeypatch: Pytest fixture for the server mode.
        proposer: The proposer the client sends.
        message: The refusal text.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    with pytest.raises(ValidationError, match=message):
        BlackboxRunRequest.model_validate(_repo_request(proposer=proposer))


def test_a_subscription_proposer_keeps_its_cli_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subscription proposer may name the CLI's own model, and a stored request keeps it (SKY-1190)."""
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    proposer = {"subscription_cli": "codex", "subscription_model": "gpt-6.3-astra"}
    request = BlackboxRunRequest.model_validate(_repo_request(proposer=proposer))

    assert request.proposer.subscription_model == "gpt-6.3-astra"
    again = BlackboxRunRequest.model_validate(request.model_dump(by_alias=True), context=STORED_PAYLOAD_CONTEXT)
    assert again.proposer.subscription_model == "gpt-6.3-astra"
    plain = BlackboxRunRequest.model_validate(_repo_request(proposer={"subscription_cli": "claude"}))
    assert plain.proposer.subscription_model is None


@pytest.mark.parametrize(
    ("proposer", "message"),
    [
        ({"harness": "pi", "subscription_model": "gpt-6-sol"}, "need a subscription_cli"),
        ({"subscription_cli": "codex", "subscription_model": "gpt-6\n--yolo"}, "String should match pattern"),
        ({"subscription_cli": "codex", "subscription_model": "-gpt"}, "String should match pattern"),
        ({"subscription_cli": "claude", "subscription_model": "a" * 257}, "at most 256 characters"),
    ],
)
def test_a_cli_model_needs_a_subscription_and_a_safe_name(
    monkeypatch: pytest.MonkeyPatch, proposer: dict[str, str], message: str
) -> None:
    """Refuse a CLI model with no subscription, or a name that is not one ``--model`` argument (SKY-1190).

    Args:
        monkeypatch: Pytest fixture for the server mode.
        proposer: The proposer the client sends.
        message: The refusal text.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    with pytest.raises(ValidationError, match=message):
        BlackboxRunRequest.model_validate(_repo_request(proposer=proposer))


def test_the_scorer_model_cannot_be_a_subscription() -> None:
    """Refuse a subscription as the scorer's model, because the metric box never mounts the login (SKY-1247)."""
    scorer = {
        "kind": "python",
        "metric_code": "def score(repo_path):\n    return 1.0\n",
        "model": {"name": "antigravity", "subscription_cli": "antigravity"},
    }
    with pytest.raises(ValidationError, match=SUBSCRIPTION_PROPOSER_ONLY):
        BlackboxRunRequest.model_validate(_repo_request(scorer=scorer))


def _shinka_request(cli: str, shinka: dict[str, Any]) -> dict:
    """Build a single ShinkaEvolve repository run with a subscription proposer.

    Args:
        cli: The proposer's CLI subscription.
        shinka: The ShinkaEvolve settings the client sends.

    Returns:
        The request payload.
    """
    return _repo_request(
        proposer={"subscription_cli": cli},
        strategy={"mode": "single", "engine": "shinka_evolve"},
        shinka=shinka,
    )


@pytest.mark.parametrize(("cli", "cap"), [("codex-cli", 1), ("claude-code", 2), ("antigravity", 2)])
def test_a_subscription_proposer_caps_parallel_proposals(monkeypatch: pytest.MonkeyPatch, cli: str, cap: int) -> None:
    """Lower the default to the CLI's cap, keep the cap, and refuse one more (SKY-1248).

    Args:
        monkeypatch: Pytest fixture for the server mode.
        cli: The proposer's CLI subscription.
        cap: The CLI's parallel session cap.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    assert SUBSCRIPTION_MAX_PARALLEL_SESSIONS.get(cli, 1) == cap

    defaulted = BlackboxRunRequest.model_validate(_shinka_request(cli, {}))
    at_cap = BlackboxRunRequest.model_validate(_shinka_request(cli, {"max_parallel_proposals": cap}))

    assert defaulted.shinka is not None
    assert defaulted.shinka.max_parallel_proposals == cap
    assert at_cap.shinka is not None
    assert at_cap.shinka.max_parallel_proposals == cap
    again = BlackboxRunRequest.model_validate(defaulted.model_dump(by_alias=True))
    assert again.shinka is not None
    assert again.shinka.max_parallel_proposals == cap
    with pytest.raises(ValidationError, match=f"at most {cap} parallel proposals"):
        BlackboxRunRequest.model_validate(_shinka_request(cli, {"max_parallel_proposals": cap + 1}))


def test_a_stored_subscription_run_drops_to_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Load a stored run above the cap at the cap, so it still resumes (SKY-1248).

    Args:
        monkeypatch: Pytest fixture for the server mode.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    stored = _shinka_request("codex", {"max_parallel_proposals": 4})

    request = BlackboxRunRequest.model_validate(stored, context=STORED_PAYLOAD_CONTEXT)

    assert request.shinka is not None
    assert request.shinka.max_parallel_proposals == 1


def test_a_model_route_proposer_keeps_its_parallel_proposals() -> None:
    """Leave the parallel proposals of a proposer with no subscription as the client sent them."""
    request = BlackboxRunRequest.model_validate(
        _repo_request(strategy={"mode": "single", "engine": "shinka_evolve"}, shinka={"max_parallel_proposals": 6})
    )

    assert request.shinka is not None
    assert request.shinka.max_parallel_proposals == 6
