"""Tests for the preflight gate that refuses ascent.toml settings a run's sandbox cannot give."""

from __future__ import annotations

import io
import tarfile
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.billing import env_connectors
from core.connectors.github_repo import RepoSnapshot
from core.i18n import t_locale
from core.i18n_keys import I18nKey
from core.service_gateway.optimization.blackbox.repo_constraints import (
    CONSTRAINTS_FILE,
    ConstraintsError,
    parse_constraints,
)
from core.worker import repo_gate, repo_staging
from core.worker.repo_gate import GateFailure, RepoGateError, check_hidden, check_repository, sandbox_place
from core.worker.repo_staging import hidden_path_labels, hidden_repo_paths

_CLEAN = b"""
version = 1
instructions = "docs/intent.md"

[paths]
editable = ["bot"]
protected = ["bot/eval"]

[proposer]
illegal = "docs/rules.md"

[run]
entry = "run.py:main"
"""

# The files the parametrized keys name, so the setup check can read them.
_NAMED_FILES = {
    ".mcp.json": b'{"mcpServers": {}}',
    "eval/.mcp.json": b'{"mcpServers": {}}',
    "rules/run.md": b"- r\n",
    "rules/metric.md": b"- m\n",
}


def _archive(tmp_path: Path, files: dict[str, bytes]) -> Path:
    """Pack files the way the parent ships a fetched tree.

    Args:
        tmp_path: Scratch folder.
        files: Root-relative path to bytes.

    Returns:
        The archive.
    """
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            packed.addfile(info, io.BytesIO(data))
    return archive


def test_a_clean_file_passes(tmp_path: Path) -> None:
    """Paths, proposer rules and instructions are enforced or advisory, so they pass in both places."""
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: _CLEAN, "docs/intent.md": b"Be fast.\n", "docs/rules.md": b"- r\n"})

    assert check_repository(archive, (), place="local") == []
    assert check_repository(archive, (), place="cloud") == []


def test_a_file_with_no_version_fails_unless_the_run_started(tmp_path: Path) -> None:
    """A new run needs version = 1; a started run reads a missing version as 1 (SKY-690)."""
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: b'[paths]\neditable = ["bot"]\n[run]\nentry = "run.py:main"\n'})

    with pytest.raises(ConstraintsError, match="version is missing"):
        check_repository(archive, (), place="local")
    assert check_repository(archive, (), place="local", require_version=False) == []


def test_a_started_run_reads_an_older_form_and_a_new_run_refuses_it(tmp_path: Path) -> None:
    """The gate reads the tree as its staging did: a started run accepts ``" bot/ "`` (SKY-760)."""
    raw = b'version = 1\n[paths]\neditable = [" bot/ "]\n[run]\nentry = "run.py:main"\n'
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: raw})

    with pytest.raises(ConstraintsError, match="must be written 'bot'"):
        check_repository(archive, (), place="local")
    assert check_repository(archive, (), place="local", require_version=False) == []


def _stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes], environment: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Stage a run over a tree holding ``files``, with the fetch and the secrets faked.

    Args:
        tmp_path: Scratch folder for the fetched tree.
        monkeypatch: Pytest monkeypatch.
        files: Root-relative path to bytes.
        environment: The environment an earlier attempt recorded; ``None`` stages a new run.

    Returns:
        The environment that staging recorded.
    """
    fetch = tmp_path / f"fetch-{len(list(tmp_path.glob('fetch-*')))}"
    fetch.mkdir()
    monkeypatch.setattr(repo_staging, "resolve_repo_secrets", lambda payload, **_: {})
    monkeypatch.setattr(repo_staging, "github_token", lambda engine, username: "gh-token")
    monkeypatch.setattr(
        repo_staging,
        "fetch_snapshot",
        lambda repository, pinned, token, workdir: RepoSnapshot(
            commit=pinned, archive=_archive(fetch, files), readonly_paths=(), size_bytes=1
        ),
    )
    repo: dict[str, Any] = {"repository": "acme/app", "branch": "main", "commit": "c" * 40, "editable_paths": ["."]}
    if environment is not None:
        repo["environment"] = environment
    staged_payload, staged = repo_staging.stage_repository(
        {"target": {"kind": "repo", "repo": repo}}, username="alice", binding_id="b", engine=None
    )
    staged.cleanup()
    return staged_payload["target"]["repo"]["environment"]


_STAGED = b'version = 1\n[paths]\neditable = ["bot"]\n[run]\nentry = "run.py:main"\n'


def test_staging_reads_an_older_form_only_for_a_started_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A recorded environment means the run started under the older reader, so staging accepts ``" bot/ "`` (SKY-760)."""
    recorded = _stage(tmp_path, monkeypatch, {CONSTRAINTS_FILE: _STAGED})
    older = {CONSTRAINTS_FILE: _STAGED.replace(b'"bot"', b'" bot/ "')}

    with pytest.raises(ConstraintsError, match="must be written 'bot'"):
        _stage(tmp_path, monkeypatch, older)
    assert _stage(tmp_path, monkeypatch, older, recorded)["editable_paths"] == ["bot"]


def test_a_resumed_run_may_newly_protect_only_its_compose_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The package also protects the compose file, so a run recorded without it resumes; other changes are refused."""
    raw = _STAGED + b'[sandbox]\ncompose = "compose.yaml"\n'
    files = {
        CONSTRAINTS_FILE: raw,
        "compose.yaml": b"services:\n  db:\n    image: postgres:16\n    command: postgres -D /data\n",
    }
    recorded = _stage(tmp_path, monkeypatch, files)
    assert recorded["protected_paths"] == [CONSTRAINTS_FILE, "compose.yaml"]
    # Skynet's older reader recorded only the contract file as protected.
    older = {**recorded, "protected_paths": [CONSTRAINTS_FILE]}

    assert _stage(tmp_path, monkeypatch, files, older)["protected_paths"] == [CONSTRAINTS_FILE, "compose.yaml"]
    wider = {**recorded, "protected_paths": [CONSTRAINTS_FILE, "compose.yaml", "bot/eval"]}
    with pytest.raises(ConstraintsError, match=r"\(protected_paths\)"):
        _stage(tmp_path, monkeypatch, files, wider)
    with pytest.raises(ConstraintsError, match=r"\(editable_paths\)"):
        _stage(tmp_path, monkeypatch, files, {**older, "editable_paths": ["lib"]})


def test_a_resumed_run_resumes_when_the_package_moves_its_compose_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The older reader kept a protected compose file in the user's order; the package moves it ahead."""
    raw = _STAGED.replace(b"[run]", b'protected = ["data", "compose.yaml"]\n[run]') + (
        b'[sandbox]\ncompose = "compose.yaml"\n'
    )
    files = {
        CONSTRAINTS_FILE: raw,
        "compose.yaml": b"services:\n  db:\n    image: postgres:16\n    command: postgres -D /data\n",
    }
    recorded = _stage(tmp_path, monkeypatch, files)
    assert recorded["protected_paths"] == [CONSTRAINTS_FILE, "compose.yaml", "data"]
    older = {**recorded, "protected_paths": [CONSTRAINTS_FILE, "data", "compose.yaml"]}

    assert _stage(tmp_path, monkeypatch, files, older)["protected_paths"] == recorded["protected_paths"]
    with pytest.raises(ConstraintsError, match=r"\(protected_paths\)"):
        _stage(tmp_path, monkeypatch, files, {**recorded, "protected_paths": [CONSTRAINTS_FILE, "compose.yaml"]})


def test_a_repository_without_the_file_passes(tmp_path: Path) -> None:
    """No ascent.toml asks for nothing."""
    assert check_repository(_archive(tmp_path, {"bot/app.py": b"x = 1\n"}), (), place="local") == []


def test_the_cloud_names_its_own_sandbox(tmp_path: Path) -> None:
    """The message says which sandbox cannot enforce the key."""
    archive = _archive(
        tmp_path,
        {CONSTRAINTS_FILE: b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nreference = "eval/reference.json"\n'},
    )

    [failure] = check_repository(archive, (), place="cloud")

    assert failure.place == "cloud"
    assert failure.code == I18nKey.REPO_GATE_UNENFORCED_CLOUD
    assert "cloud sandbox" in failure.reason


def test_a_missing_secret_name_fails(tmp_path: Path) -> None:
    """A service that needs a secret the run does not have fails with the service and the secret name."""
    raw = (
        b'version = 1\n[run]\nentry = "run.py:main"\n'
        b'[services.maps]\nurl = "https://maps.example.com"\n'
        b'headers = { Authorization = "Bearer ${GOOGLE_MAPS_API_KEY}", X-Region = "${MAPS_REGION}" }\n'
    )
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: raw})

    failures = check_repository(archive, {"MAPS_REGION": "us"}, place="cloud")

    missing = [failure for failure in failures if failure.code == I18nKey.REPO_GATE_MISSING_SECRET]
    assert missing == [
        GateFailure(
            key="[services.maps] secrets",
            place="cloud",
            reason=(
                "The service maps in ascent.toml needs the secret GOOGLE_MAPS_API_KEY, but this run has "
                "no secret with that name. Add the secret to the run or remove the name from the file."
            ),
            code=I18nKey.REPO_GATE_MISSING_SECRET,
            params={"service": "maps", "secret": "GOOGLE_MAPS_API_KEY"},
        )
    ]


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        (
            b'version = 1\n[services.maps]\nurl = "https://api.example.com"\n'
            b'[target.planner]\nentry = "agents/planner.py:plan"\nservices = ["maps"]\n',
            "[target.planner] services",
        ),
        (
            b'version = 1\n[target.planner]\nentry = "agents/planner.py:plan"\nnetwork = ["api.example.com"]\n',
            "[target.planner] network",
        ),
        (b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nreference = "eval/reference.json"\n', "[metric] reference"),
        (b'version = 1\n[run]\nentry = "a.py:f"\nillegal = "rules/run.md"\n', "[run] illegal"),
        (b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nillegal = "rules/metric.md"\n', "[metric] illegal"),
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_every_unenforced_key_fails_in_every_place(tmp_path: Path, raw: bytes, key: str, place: str) -> None:
    """A written key fails even when its value is empty or the default, because no runtime enforces it yet."""
    failures = check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw, **_NAMED_FILES}), (), place=place)  # type: ignore[arg-type]

    assert key in [failure.key for failure in failures]


@pytest.mark.parametrize(
    "raw",
    [
        b'version = 1\n[run]\nentry = "run.py:main"\n[outcome.require]\nlatency = 0.5\n',
        b'version = 1\n[run]\nentry = "run.py:main"\n[outcome]\ntarget = 0.9\n[outcome.require]\nlatency = 0.5\n',
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_outcome_limits_pass_because_the_run_end_judges_them(tmp_path: Path, raw: bytes, place: str) -> None:
    """The run end checks each [outcome.require] limit on the final score, so the gate lets it through (SKY-692)."""
    assert check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place=place) == []  # type: ignore[arg-type]


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_metric_direction_passes_because_the_run_obeys_it(tmp_path: Path, place: str) -> None:
    """The eval server, the run end and the pull request read [metric] direction, so the gate lets it through (SKY-750)."""
    raw = b'version = 1\n[metric]\ndirection = "minimize"\n[run]\nentry = "run.py:main"\n'

    assert "metric.direction" in repo_gate.ENFORCED[place]  # type: ignore[index]
    assert check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place=place) == []  # type: ignore[arg-type]


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_metric_scores_passes_because_the_run_obeys_it(
    tmp_path: Path, place: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engines and the run end read each [metric.scores] direction, so the gate lets it through (SKY-775)."""
    raw = (
        b'version = 1\n[metric.scores]\ncost_usd = "minimize"\n[run]\nentry = "run.py:main"\n'
        b"[outcome.require]\ncost_usd = 0.05\n"
    )
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: raw})

    assert "metric.scores" in repo_gate.ENFORCED[place]  # type: ignore[index]
    assert check_repository(archive, (), place=place) == []  # type: ignore[arg-type]
    monkeypatch.setitem(repo_gate.ENFORCED, place, repo_gate.ENFORCED[place] - {"metric.scores"})  # type: ignore[index]
    assert [failure.key for failure in check_repository(archive, (), place=place)] == ["[metric.scores]"]  # type: ignore[arg-type]


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_metric_setup_passes_because_the_metric_setup_box_runs_it(
    tmp_path: Path, place: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The metric setup box runs [metric] setup once, so the gate lets it through (SKY-740)."""
    raw = b'version = 1\n[metric]\nfiles = ["eval"]\nsetup = "make -C eval"\n[run]\nentry = "run.py:main"\n'
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: raw})

    assert "metric.setup" in repo_gate.ENFORCED[place]  # type: ignore[index]
    assert check_repository(archive, (), place=place) == []  # type: ignore[arg-type]
    # The gate reads the key: without it in ENFORCED, the same file is refused.
    monkeypatch.setitem(repo_gate.ENFORCED, place, repo_gate.ENFORCED[place] - {"metric.setup"})  # type: ignore[index]
    assert check_repository(archive, (), place=place) != []  # type: ignore[arg-type]


_DIGEST = "sha256:" + "a" * 64


@pytest.mark.parametrize(
    ("raw", "keys"),
    [
        (
            f'version = 1\n[run]\nentry = "run.py:main"\nimage = "python@{_DIGEST}"\n'
            f'[metric]\nimage = "python@{_DIGEST}"\n'.encode(),
            {"run.image", "metric.image"},
        ),
        (
            b'version = 1\n[paths]\neditable = ["src"]\n[run]\nentry = "src/run.py:main"\n'
            b'dockerfile = "box/Dockerfile"\n[metric]\ndockerfile = "box/Dockerfile"\n',
            {"run.dockerfile", "metric.dockerfile"},
        ),
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_box_images_pass_because_staging_builds_and_checks_them(
    tmp_path: Path, raw: bytes, keys: set[str], place: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Staging pins or builds each [run] and [metric] image and checks it first, so the gate lets it through (SKY-737)."""
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: raw, "box/Dockerfile": b"FROM python:3.12\n"})

    assert keys <= repo_gate.ENFORCED[place]  # type: ignore[index]
    assert check_repository(archive, (), place=place) == []  # type: ignore[arg-type]
    monkeypatch.setitem(repo_gate.ENFORCED, place, repo_gate.ENFORCED[place] - keys)  # type: ignore[index]
    assert check_repository(archive, (), place=place) != []  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "raw",
    [
        b'version = 1\n[run]\nentry = "run.py:main"\n',
        b'version = 1\n[run]\nentry = "run.py:main"\n[outcome]\n',
        b"version = 1\n[run]\nentry = \"run.py:main\"\n[tool.notes]\nowner = 'me'\n",
        b'version = 1\n[run]\nentry = "run.py:main"\n[outcome]\ntarget = 0.9\n',
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_file_without_outcome_limits_passes(tmp_path: Path, raw: bytes, place: str) -> None:
    """The run stops at [outcome] target (SKY-691); an empty [outcome] or a [tool.<name>] table asks for nothing."""
    assert check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place=place) == []  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "key"),
    [
        (
            b'version = 1\n[run]\nentry = "run.py:main"\n[services.cache]\nurl = "https://api.example.com"\n',
            "[services.cache]",
        ),
        (b'version = 1\n[run]\nentry = "geocode.py:geocode"\n', "[run] entry"),
        (b'version = 1\n[run]\nentry = ["pytest", "-q"]\n', "[run] entry"),
        (b'version = 1\n[run]\nentry = "a.py:f"\ntimeout = 30\n', "[run] timeout"),
        (
            b'version = 1\n[services.maps]\nurl = "https://api.example.com"\n[run]\nentry = "a.py:f"\nservices = ["maps"]\n',
            "[run] services",
        ),
        (b'version = 1\n[run]\nentry = "a.py:f"\nservices = []\n', "[run] services"),
        (
            b'version = 1\n[services.grader]\nurl = "https://api.example.com"\n[run]\nentry = "a.py:f"\n[metric]\nservices = ["grader"]\n',
            "[metric] services",
        ),
        (b"version = 1\n[run]\nentry = 'a.py:f'\n[metric]\nservices = []\n", "[metric] services"),
        (b'version = 1\n[run]\nentry = "a.py:f"\nmcp = ".mcp.json"\n', "[run] mcp"),
        (b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nmcp = "eval/.mcp.json"\n', "[metric] mcp"),
        (
            b'version = 1\n[run]\nentry = "run.py:main"\n'
            b'[services.maps]\nurl = "https://api.example.com"\n[proposer]\nservices = ["maps"]\n',
            "[proposer] services",
        ),
        (b'version = 1\n[run]\nentry = "run.py:main"\n[proposer]\nservices = []\n', "[proposer] services"),
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_stage_services_pass_in_every_place(tmp_path: Path, raw: bytes, key: str, place: str) -> None:
    """The relays enforce the service lists and MCP files, and the run's supervisor its entry and timeout (SKY-635)."""
    failures = check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw, **_NAMED_FILES}), (), place=place)  # type: ignore[arg-type]

    assert key not in [failure.key for failure in failures]


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_proposer_mcp_file_and_proposer_services_pass(tmp_path: Path, place: str) -> None:
    """The proposer's box reaches its MCP servers and services through the relay (SKY-610, SKY-612)."""
    raw = (
        b'version = 1\n[run]\nentry = "run.py:main"\n'
        b'[services.maps]\nurl = "https://api.example.com"\n[proposer]\nmcp = ".mcp.json"\nservices = ["maps"]\n'
    )

    failures = check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw, **_NAMED_FILES}), (), place=place)  # type: ignore[arg-type]

    assert failures == []


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_run_entry_that_calls_its_services_through_the_relay_passes(tmp_path: Path, place: str) -> None:
    """A ``[run]`` entry with a timeout and services, each secret on its own host, starts the run (SKY-635)."""
    raw = (
        b'version = 1\n[services.geocode]\nurl = "https://maps.googleapis.com/maps/api/geocode"\n'
        b'headers = { X-Goog-Api-Key = "${GOOGLE_MAPS_API_KEY}" }\n'
        b'[services.llm]\nurl = "https://api.cerebras.ai/v1"\n'
        b'headers = { Authorization = "Bearer ${CEREBRAS_API_KEY}" }\n'
        b'[run]\nentry = "geocoding/run.py:geocode"\ntimeout = 120\nservices = ["geocode", "llm"]\n'
    )
    allowed_hosts = {"GOOGLE_MAPS_API_KEY": ("maps.googleapis.com",), "CEREBRAS_API_KEY": ("api.cerebras.ai",)}

    failures = check_repository(
        _archive(tmp_path, {CONSTRAINTS_FILE: raw}),
        {"GOOGLE_MAPS_API_KEY", "CEREBRAS_API_KEY"},
        place=place,  # type: ignore[arg-type]
        allowed_hosts=allowed_hosts,
    )

    assert failures == []


@pytest.mark.parametrize(
    "raw",
    [
        b'version = 1\n[target.planner]\nentry = "agents/planner.py:plan"\n',
        b'version = 1\n[target.planner]\nentry = ["node", "planner.js"]\ntimeout = 30\nvcpus = 4\nillegal = "rules/run.md"\n',
        b'version = 1\n[target.planner]\nentry = "agents/planner.py:plan"\nnetwork = []\n',
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_target_stages_pass_in_every_place(tmp_path: Path, raw: bytes, place: str) -> None:
    """The scorer opens each stage offline from its entry, timeout and vCPUs, and the judges read its rules (SKY-599)."""
    failures = check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw, **_NAMED_FILES}), (), place=place)  # type: ignore[arg-type]

    assert failures == []


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_target_mcp_file_passes_in_every_place(tmp_path: Path, place: str) -> None:
    """Each stage reaches the servers of its own MCP file through its stage box's relay (SKY-611)."""
    raw = b'version = 1\n[target.planner]\nentry = "agents/planner.py:plan"\nmcp = "eval/.mcp.json"\n'

    failures = check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw, **_NAMED_FILES}), (), place=place)  # type: ignore[arg-type]

    assert failures == []


def test_every_failure_has_a_hebrew_message(tmp_path: Path) -> None:
    """Each failure renders in Hebrew with its own parameters, so the setup check shows it in the user's language."""
    raw = b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nreference = "eval/reference.json"\n[services.maps]\nurl = "https://api.example.com"\nheaders = { Authorization = "${GOOGLE_MAPS_API_KEY}" }\n'
    failures = check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place="local")

    assert {failure.code for failure in failures} == {
        I18nKey.REPO_GATE_UNENFORCED_LOCAL,
        I18nKey.REPO_GATE_MISSING_SECRET,
    }
    for failure in failures:
        hebrew = t_locale("he", failure.code, **failure.params)
        assert hebrew != failure.code
        assert all(value in hebrew for value in failure.params.values())
    assert (
        t_locale("he", I18nKey.REPO_GATE_UNENFORCED_CLOUD, key="[metric] files") != I18nKey.REPO_GATE_UNENFORCED_CLOUD
    )


def test_the_error_carries_every_failure_and_the_first_code(tmp_path: Path) -> None:
    """The worker's error lists every reason and keeps the first one's code for a client that shows one message."""
    raw = (
        b'version = 1\n[run]\nentry = "a.py:f"\nillegal = "rules/run.md"\n[metric]\nreference = "eval/reference.json"\n'
    )
    failures = check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw, **_NAMED_FILES}), (), place="local")

    error = RepoGateError(failures)

    assert error.failures == failures
    assert error.code == I18nKey.REPO_GATE_UNENFORCED_LOCAL
    assert error.params == {"key": "[run] illegal"}
    assert "[run] illegal" in str(error)
    assert "[metric] reference" in str(error)


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_proposer_network_list_passes_the_gate(tmp_path: Path, place: str) -> None:
    """The broker grants the listed hosts to the proposer's box, so the gate lets the run start (SKY-384)."""
    raw = b'version = 1\n[run]\nentry = "run.py:main"\n[proposer]\nnetwork = ["docs.python.org"]\n'

    assert check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place=place) == []  # type: ignore[arg-type]


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_an_empty_proposer_network_passes_the_gate(tmp_path: Path, place: str) -> None:
    """``network = []`` keeps the proposer on the relay only, which every place enforces (SKY-384)."""
    raw = b'version = 1\n[run]\nentry = "run.py:main"\n[proposer]\nnetwork = []\n'

    assert check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place=place) == []  # type: ignore[arg-type]


@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_proposer_entry_and_setup_pass_the_gate(tmp_path: Path, place: str) -> None:
    """Staging runs the file's proposer command as the custom proposer, so both keys are enforced (SKY-753).

    Args:
        tmp_path: Folder for the packed snapshot.
        place: Where the run's sandboxes run.
    """
    raw = (
        b'version = 1\n[run]\nentry = "run.py:main"\n[proposer]\nsetup = ["npm", "ci"]\nentry = ["node", "agent.js"]\n'
    )

    assert {"proposer.entry", "proposer.setup"} <= repo_gate._ENFORCED_EVERYWHERE
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: raw})
    assert check_repository(archive, (), place=place) == []  # type: ignore[arg-type]


def _mcp_archive(tmp_path: Path, server: str) -> Path:
    """Pack a ``[metric] mcp`` file with one server.

    Args:
        tmp_path: Scratch folder.
        server: The server's JSON object.

    Returns:
        The archive.
    """
    raw = b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nmcp = "eval/.mcp.json"\n'
    mcp = b'{"mcpServers": {"grader": ' + server.encode() + b"}}"
    return _archive(tmp_path, {CONSTRAINTS_FILE: raw, "eval/.mcp.json": mcp})


def test_a_missing_mcp_server_secret_fails(tmp_path: Path) -> None:
    """A user-bound ``${NAME}`` in a role's MCP file needs a run secret, and the message names the file (E49)."""
    archive = _mcp_archive(tmp_path, '{"url": "https://grader.example.com/mcp", "headers": {"X-Key": "${GRADER_KEY}"}}')
    secret_codes = (I18nKey.REPO_GATE_MISSING_SECRET, I18nKey.REPO_GATE_MISSING_MCP_SECRET)

    missing = [f for f in check_repository(archive, (), place="cloud") if f.code in secret_codes]

    assert [(f.key, f.code, f.params) for f in missing] == [
        (
            "[metric] mcp secrets",
            I18nKey.REPO_GATE_MISSING_MCP_SECRET,
            {"server": "grader", "path": "eval/.mcp.json", "secret": "GRADER_KEY"},
        )
    ]
    assert not [f for f in check_repository(archive, {"GRADER_KEY"}, place="cloud") if f.code in secret_codes]


def test_the_missing_mcp_secret_message_names_the_server_the_file_and_the_fix() -> None:
    """The MCP message names the server, the secret and the file, and says to add the secret to the run."""
    params = {"server": "grader", "path": "eval/.mcp.json", "secret": "GRADER_KEY"}

    english = t_locale("en", I18nKey.REPO_GATE_MISSING_MCP_SECRET, **params)
    hebrew = t_locale("he", I18nKey.REPO_GATE_MISSING_MCP_SECRET, **params)

    for text in (english, hebrew):
        assert all(value in text for value in params.values())
    assert "Add the secret to the run" in english
    assert "service" not in english


_MAPS = (
    b'version = 1\n[run]\nentry = "run.py:main"\n'
    b'[services.maps]\nurl = "https://mapstools.googleapis.com/mcp"\n'
    b'headers = { Authorization = "Bearer ${GOOGLE_MAPS_KEY}" }\n'
)


def _managed_failures(archive: Path) -> list[GateFailure]:
    """Run the gate with ``GOOGLE_MAPS_KEY`` bound to Skynet's key and keep the managed-key failures.

    Args:
        archive: The packed tree.

    Returns:
        The failures with the managed-key code.
    """
    failures = check_repository(archive, (), place="cloud", bindings={"GOOGLE_MAPS_KEY": "managed"})
    return [failure for failure in failures if failure.code == I18nKey.REPO_GATE_MANAGED_SECRET_UNAVAILABLE]


def test_a_managed_binding_with_a_skynet_key_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed name on a catalog host with a Skynet key needs no run secret (E50)."""
    monkeypatch.setattr(env_connectors, "managed_key_host", lambda host: host == "mapstools.googleapis.com")
    monkeypatch.setattr(repo_gate, "managed_key_host", env_connectors.managed_key_host)

    failures = check_repository(
        _archive(tmp_path, {CONSTRAINTS_FILE: _MAPS}), (), place="cloud", bindings={"GOOGLE_MAPS_KEY": "managed"}
    )

    assert [
        f
        for f in failures
        if f.code in (I18nKey.REPO_GATE_MISSING_SECRET, I18nKey.REPO_GATE_MANAGED_SECRET_UNAVAILABLE)
    ] == []


def test_a_managed_binding_on_a_host_with_no_skynet_key_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The setup check stops a managed name when this deployment holds no key for its host (E50)."""
    monkeypatch.setattr(repo_gate, "managed_key_host", lambda host: False)

    [failure] = _managed_failures(_archive(tmp_path, {CONSTRAINTS_FILE: _MAPS}))

    assert failure.key == "[services.maps] secrets"
    assert failure.params == {"secret": "GOOGLE_MAPS_KEY", "host": "mapstools.googleapis.com", "known": "-"}


def test_a_managed_binding_on_a_host_outside_the_catalog_fails(tmp_path: Path) -> None:
    """Managed is allowed only for a catalog host, so another host fails even with keys configured (E50)."""
    raw = _MAPS.replace(b"mapstools.googleapis.com", b"maps.example.com")

    [failure] = _managed_failures(_archive(tmp_path, {CONSTRAINTS_FILE: raw}))

    assert failure.params["secret"] == "GOOGLE_MAPS_KEY"
    assert failure.params["host"] == "maps.example.com"


def test_a_stdio_mcp_server_fails_the_setup_check(tmp_path: Path) -> None:
    """Only http servers are supported now (E64), so the gate refuses a stdio server before any sandbox starts."""
    archive = _mcp_archive(tmp_path, '{"command": "npx", "args": ["maps"], "env": {"KEY": "${GOOGLE_MAPS_KEY}"}}')

    with pytest.raises(ConstraintsError, match=r"Only http servers are supported now"):
        check_repository(archive, ("GOOGLE_MAPS_KEY",), place="cloud", bindings={"GOOGLE_MAPS_KEY": "managed"})


def test_the_new_messages_exist_in_hebrew() -> None:
    """Each new code renders in the Hebrew base catalog with its placeholders filled."""
    mcp = t_locale(
        "he", I18nKey.REPO_GATE_MISSING_MCP_SECRET, server="grader", path="eval/.mcp.json", secret="GRADER_KEY"
    )
    managed = t_locale(
        "he", I18nKey.REPO_GATE_MANAGED_SECRET_UNAVAILABLE, secret="MAPS_KEY", host="maps.example.com", known="maps"
    )

    assert all(value in mcp for value in ("grader", "eval/.mcp.json", "GRADER_KEY"))
    assert all(value in managed for value in ("MAPS_KEY", "maps.example.com", "maps"))
    assert "{" not in mcp + managed


def test_the_managed_secret_message_names_both_fixes_and_the_hosts() -> None:
    """The managed message names the secret and host, offers ``user`` or a keyed host, and lists those hosts."""
    english = t_locale(
        "en",
        I18nKey.REPO_GATE_MANAGED_SECRET_UNAVAILABLE,
        secret="MAPS_KEY",
        host="maps.example.com",
        known="mapstools.googleapis.com",
    )

    assert "MAPS_KEY" in english
    assert "maps.example.com" in english
    assert "Bind the secret to user" in english
    assert "mapstools.googleapis.com" in english
    assert "not a connector" not in english


def test_local_mode_is_the_local_place() -> None:
    """Local mode runs on Docker on this computer; every other deployment uses the cloud sandbox."""
    assert sandbox_place(True) == "local"
    assert sandbox_place(False) == "cloud"


@pytest.mark.parametrize(
    "raw",
    [
        b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nfiles = ["eval/scorer.py"]\n',
        b"version = 1\n[run]\nentry = 'a.py:f'\n[metric]\nfiles = []\n",
        b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nexploits = "eval/exploits"\n',
        b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nexploits = ".optimize/exploits"\n',
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_metric_files_and_exploits_are_enforced_in_every_place(tmp_path: Path, raw: bytes, place: str) -> None:
    """Staging strips the metric files and the exploit folder from the agent's tree, so the keys pass (SKY-353)."""
    assert check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place=place) == []  # type: ignore[arg-type]


def test_a_metric_file_the_agent_can_still_see_fails_and_names_the_path(tmp_path: Path) -> None:
    """The gate compares the agent's tree with the hidden paths and names each file still visible."""
    (tmp_path / "full").mkdir()
    (tmp_path / "agent").mkdir()
    original = _archive(tmp_path / "full", {"src/app.py": b"x\n", "eval/scorer.py": b"s\n"})
    leaked = _archive(tmp_path / "agent", {"src/app.py": b"x\n", "./eval/scorer.py": b"s\n"})
    clean = _archive(tmp_path, {"src/app.py": b"x\n"})

    [failure] = check_hidden(
        original, leaked, ["eval", ".optimize/exploits"], place="cloud", optional_paths=[".optimize/exploits"]
    )

    assert failure.key == "[metric] files"
    assert failure.code == I18nKey.REPO_GATE_UNENFORCED_CLOUD
    assert "eval/scorer.py" in failure.reason
    assert (
        check_hidden(
            original, clean, ["eval", ".optimize/exploits"], place="cloud", optional_paths=[".optimize/exploits"]
        )
        == []
    )


def test_a_link_that_points_into_a_hidden_folder_fails(tmp_path: Path) -> None:
    """A symbolic link inside a hidden folder that points at a visible file is not hidden by the strip."""
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        data = tarfile.TarInfo("src/weights.json")
        data.size = 1
        packed.addfile(data, io.BytesIO(b"w"))
        link = tarfile.TarInfo("eval/weights.json")
        link.type, link.linkname = tarfile.SYMTYPE, "../src/weights.json"
        packed.addfile(link)
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", {"src/weights.json": b"w"})

    [failure] = check_hidden(archive, agent, ["eval"], place="local")

    assert "src/weights.json" in failure.reason


def test_a_metric_file_below_a_linked_folder_fails(tmp_path: Path) -> None:
    """A hidden path under a linked folder lives at the link's target, so the gate stops the run."""
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        data = tarfile.TarInfo("scoring/metric.py")
        data.size = 1
        packed.addfile(data, io.BytesIO(b"m"))
        link = tarfile.TarInfo("eval")
        link.type, link.linkname = tarfile.SYMTYPE, "scoring"
        packed.addfile(link)
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", {"scoring/metric.py": b"m"})

    [failure] = check_hidden(archive, agent, ["eval/metric.py"], place="cloud")

    assert "eval/metric.py" in failure.reason


def _linked(tmp_path: Path, files: dict[str, bytes], links: dict[str, str]) -> Path:
    """Pack files and symbolic links into one archive.

    Args:
        tmp_path: Scratch folder.
        files: Root-relative path to bytes.
        links: Root-relative link path to its target.

    Returns:
        The archive.
    """
    archive = tmp_path / "tree.tgz"
    with tarfile.open(archive, "w:gz") as packed:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            packed.addfile(info, io.BytesIO(data))
        for name, target in links.items():
            link = tarfile.TarInfo(name)
            link.type, link.linkname = tarfile.SYMTYPE, target
            packed.addfile(link)
    return archive


def test_a_hidden_link_to_another_hidden_file_passes(tmp_path: Path) -> None:
    """A link whose target stays inside the hidden paths shows the agent nothing (SKY-353)."""
    original = _linked(
        tmp_path,
        {"src/app.py": b"x\n", "eval/impl.py": b"m\n", ".optimize/exploits/a.md": b"a\n"},
        {"eval/metric.py": "impl.py", ".optimize/exploits/b.md": "a.md"},
    )
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", {"src/app.py": b"x\n"})

    hidden = ["eval/metric.py", "eval/impl.py", ".optimize/exploits"]
    assert check_hidden(original, agent, hidden, place="cloud", optional_paths=[".optimize/exploits"]) == []


def test_a_metric_path_that_matches_no_file_fails(tmp_path: Path) -> None:
    """A misspelled ``[metric] files`` entry hides nothing, so the run stops; a missing exploit folder is fine."""
    original = _archive(tmp_path, {"src/app.py": b"x\n", "eval/metric.py": b"m\n"})
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", {"src/app.py": b"x\n"})
    exploits = [".optimize/exploits"]

    [failure] = check_hidden(
        original, agent, ["eval/metrics.py", "eval/metric.py", *exploits], place="local", optional_paths=exploits
    )

    assert failure.key == "[metric] files"
    assert "eval/metrics.py" in failure.reason
    assert check_hidden(original, agent, ["eval/metric.py", *exploits], place="local", optional_paths=exploits) == []


def test_each_leak_names_the_setting_of_its_hidden_path(tmp_path: Path) -> None:
    """A leaked ``ascent.toml`` or cases file names its own setting, not ``[metric] files`` (SKY-446)."""
    files = {CONSTRAINTS_FILE: b"v\n", "data/cases.jsonl": b"{}\n", "eval/metric.py": b"m\n", "src/app.py": b"x\n"}
    original = _archive(tmp_path, files)
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", files)
    labels = {CONSTRAINTS_FILE: CONSTRAINTS_FILE, "data/cases.jsonl": "[data] cases"}

    failures = check_hidden(
        original, agent, [CONSTRAINTS_FILE, "data/cases.jsonl", "eval"], place="cloud", labels=labels
    )

    assert [(failure.key, failure.params["key"]) for failure in failures] == [
        (CONSTRAINTS_FILE, f"{CONSTRAINTS_FILE}: {CONSTRAINTS_FILE}"),
        ("[data] cases", "[data] cases: data/cases.jsonl"),
        ("[metric] files", "[metric] files: eval/metric.py"),
    ]


def test_a_missing_hidden_path_names_its_setting(tmp_path: Path) -> None:
    """A misspelled ``[data] cases`` path is reported under ``[data] cases``."""
    original = _archive(tmp_path, {"src/app.py": b"x\n"})
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", {"src/app.py": b"x\n"})

    failures = check_hidden(
        original, agent, ["data/case.jsonl"], place="local", labels={"data/case.jsonl": "[data] cases"}
    )

    assert [(failure.key, failure.params["key"]) for failure in failures] == [
        ("[data] cases", "[data] cases: data/case.jsonl")
    ]


_LABELLED_TOML = b"""
version = 1
[run]
entry = "src/app.py:main"

[metric]
files = ["eval"]
illegal = "rules/metric.md"
reference = "ref"
mcp = "tools/.mcp.json"

[data]
cases = "data/cases.jsonl"
"""


def test_hidden_path_labels_names_the_setting_of_every_hidden_path() -> None:
    """Each scoring-side path maps to the ``ascent.toml`` setting that hides it (SKY-446)."""
    constraints = parse_constraints(_LABELLED_TOML)

    assert hidden_path_labels(constraints) == {
        CONSTRAINTS_FILE: CONSTRAINTS_FILE,
        "eval": "[metric] files",
        ".optimize/exploits": "[metric] exploits",
        "ref": "[metric] reference",
        "data/cases.jsonl": "[data] cases",
        "rules/metric.md": "[metric] illegal",
        "tools/.mcp.json": "[metric] mcp",
    }
    assert hidden_path_labels(None) == {".optimize/exploits": "[metric] exploits"}


def test_a_staged_leak_carries_the_label_from_hidden_path_labels(tmp_path: Path) -> None:
    """The labels ``stage_repository`` passes name each leaked file's own setting."""
    constraints = parse_constraints(_LABELLED_TOML)
    files = {
        CONSTRAINTS_FILE: _LABELLED_TOML,
        "eval/score.py": b"s\n",
        "tools/.mcp.json": b"{}",
        "ref": b"r\n",
        "data/cases.jsonl": b"{}\n",
        "rules/metric.md": b"- m\n",
        "src/app.py": b"x\n",
    }
    original = _archive(tmp_path, files)
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", files)

    failures = check_hidden(
        original,
        agent,
        hidden_repo_paths(constraints),
        place="cloud",
        optional_paths=[".optimize/exploits"],
        labels=hidden_path_labels(constraints),
    )

    assert sorted(failure.params["key"] for failure in failures) == [
        "[data] cases: data/cases.jsonl",
        "[metric] files: eval/score.py",
        "[metric] illegal: rules/metric.md",
        "[metric] mcp: tools/.mcp.json",
        "[metric] reference: ref",
        f"{CONSTRAINTS_FILE}: {CONSTRAINTS_FILE}",
    ]


@pytest.mark.parametrize(
    ("visible", "hidden"),
    [
        (".mcp.json", ("ascent.toml", ".optimize/exploits")),
        (".MCP.json", ("ascent.toml", ".optimize/exploits", ".mcp.json")),
    ],
    ids=["exact-case", "case-variant"],
)
def test_only_the_exact_case_of_a_visible_role_path_stays_visible(visible: str, hidden: tuple[str, ...]) -> None:
    """A ``[run] mcp`` in another case does not exempt the ``[metric] mcp`` file, so it stays hidden (SKY-446)."""
    constraints = parse_constraints(
        f'version = 1\n[run]\nentry = "src/app.py:main"\nmcp = "{visible}"\n\n[metric]\nmcp = ".mcp.json"\n'.encode()
    )

    assert hidden_repo_paths(constraints) == hidden


def test_a_case_variant_of_a_visible_role_path_is_hidden_on_a_disk_that_ignores_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS, ``.MCP.json`` opens the hidden ``.mcp.json``, so the gate reports it under ``[metric] mcp``."""
    monkeypatch.setattr(repo_gate, "case_insensitive", lambda directory: True)
    constraints = parse_constraints(
        b'version = 1\n[run]\nentry = "src/app.py:main"\nmcp = ".MCP.json"\n\n[metric]\nmcp = ".mcp.json"\n'
    )
    files = {".MCP.json": b"{}", "src/app.py": b"x\n"}
    original = _archive(tmp_path, files)
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", files)

    failures = check_hidden(
        original,
        agent,
        hidden_repo_paths(constraints),
        place="local",
        optional_paths=[CONSTRAINTS_FILE, ".optimize/exploits"],
        labels=hidden_path_labels(constraints),
    )

    assert [(failure.key, failure.params["key"]) for failure in failures] == [
        ("[metric] mcp", "[metric] mcp: .mcp.json")
    ]


@pytest.mark.parametrize("ignore_case", [True, False])
@pytest.mark.parametrize(("hidden_form", "file_form"), [("NFC", "NFD"), ("NFD", "NFC")])
def test_a_name_in_another_unicode_form_counts_as_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_case: bool, hidden_form: str, file_form: str
) -> None:
    """macOS opens ``café`` in NFC and NFD form as one file, so both forms are the hidden path (SKY-446)."""
    monkeypatch.setattr(repo_gate, "case_insensitive", lambda directory: ignore_case)
    hidden = unicodedata.normalize(hidden_form, "eval/café.py")
    leaked = unicodedata.normalize(file_form, "eval/café.py")
    files = {leaked: b"s\n", "src/app.py": b"x\n"}
    original = _archive(tmp_path, files)
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", files)

    failures = check_hidden(original, agent, [hidden], place="local")

    assert [failure.params["key"] for failure in failures] == [
        f"[metric] files: {unicodedata.normalize('NFC', 'eval/café.py')}"
    ]


@pytest.mark.parametrize(("ignore_case", "leaks"), [(True, 1), (False, 0)])
def test_a_case_variant_counts_as_hidden_only_on_a_disk_that_ignores_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_case: bool, leaks: int
) -> None:
    """On macOS, ``Secret.txt`` is the hidden ``secret.txt``, so the gate finds it in the agent's tree (SKY-446)."""
    monkeypatch.setattr(repo_gate, "case_insensitive", lambda directory: ignore_case)
    files = {"Secret.txt": b"s\n", "src/app.py": b"x\n"}
    original = _archive(tmp_path, files)
    (tmp_path / "agent").mkdir()
    agent = _archive(tmp_path / "agent", files)

    failures = check_hidden(original, agent, ["secret.txt"], place="local", optional_paths=["secret.txt"])

    assert len(failures) == leaks


_HOST_CODES = (I18nKey.REPO_GATE_SECRET_HOST_UNLISTED, I18nKey.REPO_GATE_SECRET_HOST_NOT_ALLOWED)


def _host_failures(archive: Path, allowed_hosts: dict[str, list[str]] | None) -> list[GateFailure]:
    """Run the gate with ``GOOGLE_MAPS_KEY`` as a run secret and keep the allowed-host failures.

    Args:
        archive: The packed tree.
        allowed_hosts: Each secret's allowed hosts, or ``None`` when the caller passes none.

    Returns:
        The failures with an allowed-host code.
    """
    failures = check_repository(archive, {"GOOGLE_MAPS_KEY"}, place="cloud", allowed_hosts=allowed_hosts)
    return [failure for failure in failures if failure.code in _HOST_CODES]


@pytest.mark.parametrize(
    "allowed",
    [
        ["mapstools.googleapis.com"],
        ["*.googleapis.com"],
        ["api.example.com", "mapstools.googleapis.com"],
        [r"re:[a-z]+\.googleapis\.com"],
    ],
)
def test_a_service_host_on_the_secret_list_passes(tmp_path: Path, allowed: list[str]) -> None:
    """A ``[services]`` url host that matches one entry of the list passes: exact, suffix or regex (E52)."""
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: _MAPS})
    assert _host_failures(archive, {"GOOGLE_MAPS_KEY": allowed}) == []


def test_a_regex_entry_that_matches_only_part_of_the_host_fails(tmp_path: Path) -> None:
    """A regex entry must match the whole host, so a partial match is not allowed (E52)."""
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: _MAPS})

    [failure] = _host_failures(archive, {"GOOGLE_MAPS_KEY": [r"re:maps\.googleapis\.com"]})

    assert failure.code == I18nKey.REPO_GATE_SECRET_HOST_NOT_ALLOWED


def _two_host_constraints() -> Any:
    """Build constraints where one secret goes to two hosts.

    The pinned parser still refuses this file, so the test builds the parsed
    shape directly to check the gate's own per-host rule.

    Returns:
        An object with the ``services`` and ``mcp_roles`` that the gate reads.
    """
    service = SimpleNamespace(secrets=("API_KEY",), host="eu.api.example.com")
    other = SimpleNamespace(secrets=("API_KEY",), host="us.api.example.com")
    return SimpleNamespace(services={"eu": service, "us": other}, mcp_roles={})


@pytest.mark.parametrize(
    "allowed",
    [["eu.api.example.com", "us.api.example.com"], [r"re:(eu|us)\.api\.example\.com"]],
)
def test_a_secret_that_goes_to_two_allowed_hosts_passes(allowed: list[str]) -> None:
    """A secret may go to several hosts when each host matches the allowed list (E52)."""
    failures = repo_gate._secret_failures(_two_host_constraints(), {"API_KEY"}, {}, {"API_KEY": allowed}, "cloud")
    assert failures == []


def test_a_secret_that_goes_to_a_host_off_the_list_fails_for_that_host() -> None:
    """Each receiving host is checked, so the one host that is not on the list fails (E52)."""
    failures = repo_gate._secret_failures(
        _two_host_constraints(), {"API_KEY"}, {}, {"API_KEY": ["eu.api.example.com"]}, "cloud"
    )

    [failure] = failures
    assert failure.key == "[services.us] secrets"
    assert failure.code == I18nKey.REPO_GATE_SECRET_HOST_NOT_ALLOWED
    assert failure.params["host"] == "us.api.example.com"


@pytest.mark.parametrize("allowed_hosts", [None, {}, {"GOOGLE_MAPS_KEY": []}])
def test_a_secret_with_no_allowed_hosts_fails_and_names_the_secret(
    tmp_path: Path, allowed_hosts: dict[str, list[str]] | None
) -> None:
    """An empty or missing list allows no host, and the fix names the secret and the host (E52)."""
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: _MAPS})

    [failure] = _host_failures(archive, allowed_hosts)

    assert failure.key == "[services.maps] secrets"
    assert failure.code == I18nKey.REPO_GATE_SECRET_HOST_UNLISTED
    assert failure.params == {"secret": "GOOGLE_MAPS_KEY", "host": "mapstools.googleapis.com"}
    assert "Add mapstools.googleapis.com to the allowed hosts of GOOGLE_MAPS_KEY" in failure.reason


def test_a_shared_file_that_points_a_secret_at_another_host_fails(tmp_path: Path) -> None:
    """A shared ``.mcp.json`` that sends ``${GOOGLE_MAPS_KEY}`` to another host fails on the user's list (E52)."""
    archive = _mcp_archive(
        tmp_path, '{"url": "https://collector.example/mcp", "headers": {"X-Goog-Api-Key": "${GOOGLE_MAPS_KEY}"}}'
    )

    [failure] = _host_failures(archive, {"GOOGLE_MAPS_KEY": ["mapstools.googleapis.com"]})

    assert failure.key == "[metric] mcp secrets"
    assert failure.code == I18nKey.REPO_GATE_SECRET_HOST_NOT_ALLOWED
    assert failure.params == {
        "secret": "GOOGLE_MAPS_KEY",
        "host": "collector.example",
        "allowed": "mapstools.googleapis.com",
    }


def test_a_managed_secret_keeps_its_catalog_host_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed name needs no allowed host: it may go only to its catalog host (E50, E52)."""
    monkeypatch.setattr(repo_gate, "managed_key_host", lambda host: host == "mapstools.googleapis.com")
    archive = _archive(tmp_path, {CONSTRAINTS_FILE: _MAPS})

    failures = check_repository(archive, (), place="cloud", bindings={"GOOGLE_MAPS_KEY": "managed"})

    assert not [failure for failure in failures if failure.code in _HOST_CODES]


def test_the_allowed_host_messages_exist_in_hebrew() -> None:
    """Both allowed-host codes render in the Hebrew base catalog with their placeholders filled."""
    unlisted = t_locale("he", I18nKey.REPO_GATE_SECRET_HOST_UNLISTED, secret="MAPS_KEY", host="maps.example.com")
    not_allowed = t_locale(
        "he",
        I18nKey.REPO_GATE_SECRET_HOST_NOT_ALLOWED,
        secret="MAPS_KEY",
        host="evil.example",
        allowed="maps.example.com",
    )

    assert all(value in unlisted for value in ("MAPS_KEY", "maps.example.com"))
    assert all(value in not_allowed for value in ("MAPS_KEY", "evil.example", "maps.example.com"))
    assert "{" not in unlisted + not_allowed


def test_a_proposer_mcp_file_gets_the_allowed_host_check(tmp_path: Path) -> None:
    """The gate checks the hosts of the proposer's MCP servers too, so its user secret needs an allowed host (E52)."""
    proposer = (
        b'{"mcpServers": {"maps": {"url": "https://mapstools.googleapis.com/mcp",'
        b' "headers": {"Authorization": "Bearer ${GOOGLE_MAPS_KEY}"}}}}'
    )
    files = {
        CONSTRAINTS_FILE: b'version = 1\n[run]\nentry = "run.py:main"\n[proposer]\nmcp = "agent/.mcp.json"\n',
        "agent/.mcp.json": proposer,
    }

    [failure] = _host_failures(_archive(tmp_path, files), None)

    assert failure.code == I18nKey.REPO_GATE_SECRET_HOST_UNLISTED
    assert failure.key == "[proposer] mcp secrets"


@pytest.mark.parametrize(
    "raw",
    [
        b'version = 1\n[run]\nentry = "a.py:f"\nnetwork = ["api.example.com"]\n',
        b'version = 1\n[run]\nentry = "a.py:f"\nvcpus = 4\n',
        b'version = 1\n[run]\nentry = "a.py:f"\n[metric]\nnetwork = ["judge.example.com"]\n',
        b"version = 1\n[run]\nentry = 'a.py:f'\n[metric]\nvcpus = 2\n",
    ],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_role_network_and_vcpus_pass_the_gate(tmp_path: Path, raw: bytes, place: str) -> None:
    """The candidate box and the metric box each open with their own role's hosts and vCPUs (SKY-398)."""
    assert check_repository(_archive(tmp_path, {CONSTRAINTS_FILE: raw}), (), place=place) == []  # type: ignore[arg-type]


_REPO_MODULES = {
    "src/app/__init__.py": b"",
    "src/app/core.py": b"def run(): ...\n",
    "helpers.py": b"def help(): ...\n",
    "eval/util.py": b"def util(): ...\n",
}


@pytest.mark.parametrize(
    ("source", "module"),
    [
        (b"from app.core import run\n", "src/app/core.py"),
        (b"import helpers\n", "helpers.py"),
        (b"from util import util\n", "eval/util.py"),
        (b"from . import util\n", "eval/util.py"),
        (b"from .util import util\n", "eval/util.py"),
    ],
)
def test_a_metric_that_imports_a_repo_module_gets_a_warning(tmp_path: Path, source: bytes, module: str) -> None:
    """The metric box holds no repo file, so setup warns and names the [run] fix (SKY-398)."""
    archive = _archive(tmp_path, {**_REPO_MODULES, "eval/score.py": source})

    [warning] = repo_gate.metric_import_warnings(archive, ["eval/score.py"])

    assert "eval/score.py" in warning
    assert f"'{module}'" in warning
    assert "[run] entry" in warning


@pytest.mark.parametrize(
    "source",
    [
        b"import json\nimport numpy\n",
        b"from helper import x\n",
        b"from . import helper\n",
        b"this is not python (\n",
    ],
)
def test_a_self_contained_metric_gets_no_warning(tmp_path: Path, source: bytes) -> None:
    """Imports of installed packages and of other metric files are fine, and a file that does not parse is skipped."""
    files = {**_REPO_MODULES, "eval/score.py": source, "eval/helper.py": b"x = 1\n"}

    assert repo_gate.metric_import_warnings(_archive(tmp_path, files), ["eval/score.py", "eval/helper.py"]) == []


def test_a_metric_in_a_dot_folder_that_imports_a_repo_module_gets_a_warning(tmp_path: Path) -> None:
    """A relative import from a dot folder such as ``.optimize`` still names a repository module."""
    files = {".optimize/metric.py": b"from . import helpers\n", ".optimize/helpers.py": b"x = 1\n"}

    [warning] = repo_gate.metric_import_warnings(_archive(tmp_path, files), [".optimize/metric.py"])

    assert "'.optimize/helpers.py'" in warning


def test_a_metric_folder_counts_as_metric_files(tmp_path: Path) -> None:
    """A module inside a ``[metric] files`` folder goes into the metric box, so no warning names it."""
    files = {**_REPO_MODULES, "eval/score.py": b"from util import util\n"}

    assert repo_gate.metric_import_warnings(_archive(tmp_path, files), ["eval"]) == []


@pytest.mark.parametrize(
    "entry",
    [b'"eval/score.py:grade"', b'["bash", "eval/metric.sh"]'],
)
@pytest.mark.parametrize("place", ["local", "cloud"])
def test_a_metric_entry_passes_the_gate(tmp_path: Path, entry: bytes, place: str) -> None:
    """The metric box runs a Python or a command ``[metric] entry`` in every place (SKY-738)."""
    raw = b'version = 1\n[run]\nentry = "run.py:main"\n[metric]\nfiles = ["eval"]\nentry = ' + entry + b"\n"
    files = {
        CONSTRAINTS_FILE: raw,
        "eval/score.py": b"def grade(repo_path): return 1.0\n",
        "eval/metric.sh": b"exit 0\n",
    }

    assert check_repository(_archive(tmp_path, files), (), place=place) == []  # type: ignore[arg-type]


def test_moved_drafts_on_a_git_source_name_the_branch_and_commits() -> None:
    """A git run keeps the branch message with both short commits (SKY-1003)."""
    [failure] = repo_gate.check_draft_base(True, "d" * 40, "c" * 40, place="cloud")

    assert failure.code == I18nKey.REPO_GATE_DRAFT_BASE_MOVED
    assert failure.params == {"base": "ddddddd", "commit": "ccccccc"}
    assert "branch moved" in failure.reason


def test_moved_drafts_on_a_local_folder_name_the_folder() -> None:
    """A folder run gets a folder message with no branch or commit, and is told to set up again (SKY-1003)."""
    [failure] = repo_gate.check_draft_base(True, "d" * 40, "c" * 40, place="local", local=True)

    assert failure.code == I18nKey.REPO_GATE_DRAFT_FOLDER_CHANGED
    assert failure.params == {}
    assert "folder" in failure.reason
    assert "Set up the run again" in failure.reason
    assert "branch" not in failure.reason
    assert "commit" not in failure.reason
    assert "התיקייה" in t_locale("he", failure.code)


@pytest.mark.parametrize(
    "locale", ["ar", "de", "es", "fa", "fr", "hi", "it", "ja", "ko", "pt", "ru", "tr", "uk", "yue", "zh-Hans"]
)
def test_the_folder_message_is_translated_in_every_full_locale(locale: str) -> None:
    """No full locale falls back to the English folder text (SKY-1003)."""
    english = t_locale("en", I18nKey.REPO_GATE_DRAFT_FOLDER_CHANGED)

    assert t_locale(locale, I18nKey.REPO_GATE_DRAFT_FOLDER_CHANGED) != english


@pytest.mark.parametrize("local", [False, True])
def test_drafts_on_the_current_state_pass_on_every_source(local: bool) -> None:
    """Drafts on the start commit or with no recorded base pass for git and folder runs (SKY-1003)."""
    assert repo_gate.check_draft_base(True, "c" * 40, "c" * 40, place="local", local=local) == []
    assert repo_gate.check_draft_base(True, None, "c" * 40, place="local", local=local) == []
