"""Tests for the ``/datasets/profile`` route."""

from __future__ import annotations

import json
import math
import time

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.exceptions import AppError
from core.i18n_en import t_en
from core.i18n_keys import I18nKey
from core.models.common import SplitFractions
from core.service_gateway.datasets.split_counts import split_counts

from ...storage.models import Base
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import datasets as datasets_router
from ..routers.dataset_library import create_dataset_library_router
from ..routers.datasets import create_datasets_router
from .mocks import FakeJobStore


@pytest.fixture
def datasets_client() -> TestClient:
    """Build a ``TestClient`` exposing the datasets router with error handlers.

    Returns:
        A ``TestClient`` over a minimal FastAPI app with ``AppError`` and
        validation handlers wired in to mirror production behaviour.
    """
    app = FastAPI()
    app.include_router(create_datasets_router(job_store=object()))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )

    # Mirror the app-level AppError handler so ValidationError (400) surfaces
    # as a proper HTTP response instead of bubbling up as a 500.
    @app.exception_handler(AppError)
    async def _app_error_handler(_request, exc: AppError) -> JSONResponse:
        """Map ``AppError`` to a JSON envelope mirroring production behaviour."""
        content = {"error": exc.error_code.lower(), "detail": exc.message}
        if exc.code:
            content["code"] = exc.code
            content["params"] = exc.params
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_request, exc: RequestValidationError) -> JSONResponse:
        """Map Pydantic validation errors to a 422 JSON response (test mirror)."""
        return JSONResponse(status_code=422, content={"error": "invalid_request", "detail": exc.errors()})

    return TestClient(app, raise_server_exceptions=False)


def test_profile_returns_plan_and_profile(datasets_client: TestClient) -> None:
    """Profiling a sized dataset returns a plan and shape profile."""
    payload = {
        "dataset": [
            {"q": "q1", "a": "yes"},
            {"q": "q2", "a": "no"},
            {"q": "q3", "a": "yes"},
            {"q": "q4", "a": "no"},
        ]
        * 100,
        "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
        "seed": 42,
    }

    resp = datasets_client.post("/datasets/profile", json=payload)

    assert resp.status_code == 200
    body = resp.json()
    assert body["profile"]["row_count"] == 400
    assert body["profile"]["target"]["name"] == "a"
    assert body["plan"]["seed"] == 42
    counts = body["plan"]["counts"]
    assert counts["train"] + counts["val"] + counts["test"] == 400


def test_profile_empty_dataset_returns_400(datasets_client: TestClient) -> None:
    """An empty dataset is rejected with a 400 carrying English detail and i18n code."""
    payload = {
        "dataset": [],
        "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
    }

    resp = datasets_client.post("/datasets/profile", json=payload)

    assert resp.status_code == 400
    body = resp.json()
    assert body["detail"] == t_en(I18nKey.DATASET_PROFILE_EMPTY)
    assert body["code"] == I18nKey.DATASET_PROFILE_EMPTY.value


def test_profile_missing_column_mapping_returns_422(datasets_client: TestClient) -> None:
    """``column_mapping`` is required; its absence is a 422."""
    resp = datasets_client.post("/datasets/profile", json={"dataset": [{"q": "x"}]})

    assert resp.status_code == 422


def test_profile_omitted_seed_is_still_populated(datasets_client: TestClient) -> None:
    """A missing ``seed`` is still echoed back as a populated integer."""
    payload = {
        "dataset": [{"q": f"q{i}", "a": "yes"} for i in range(50)],
        "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
    }

    resp = datasets_client.post("/datasets/profile", json=payload)

    assert resp.status_code == 200
    assert isinstance(resp.json()["plan"]["seed"], int)


@pytest.fixture
def staged_client() -> tuple[TestClient, FakeJobStore]:
    """Build a datasets ``TestClient`` with a fake store and a fixed auth user.

    Returns:
        The bound client and the backing ``FakeJobStore`` so tests can stage
        rows directly and assert the GET rehydration path.
    """
    store = FakeJobStore()
    app = FastAPI()
    app.include_router(create_datasets_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    return TestClient(app, raise_server_exceptions=False), store


def test_get_staged_dataset_round_trips_rows_and_columns(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """A staged dataset is fetchable by id with rows + first-row column order."""
    client, store = staged_client
    rows = [{"q": "q1", "a": "yes"}, {"q": "q2", "a": "no"}]
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=rows)

    resp = client.get(f"/datasets/staged/{staged_id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["staged_dataset_id"] == staged_id
    assert body["columns"] == ["q", "a"]
    assert body["rows"] == rows
    assert body["row_count"] == 2


def test_get_staged_dataset_unknown_id_returns_404(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """An unknown staged id is a 404, not an empty 200."""
    client, _ = staged_client

    resp = client.get("/datasets/staged/does-not-exist")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "dataset.staged.not_found"


def test_get_staged_dataset_is_scoped_to_owner(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """A dataset staged by another user is invisible (404), not readable."""
    client, store = staged_client
    staged_id = store.stage_dataset(username="mallory", dataset_filename="d.json", rows=[{"q": "x", "a": "y"}])

    resp = client.get(f"/datasets/staged/{staged_id}")

    assert resp.status_code == 404


def test_profile_rehydrates_staged_dataset_by_id(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """Profiling with only a staged id rehydrates the rows and returns a profile."""
    client, store = staged_client
    rows = [{"q": f"q{i}", "a": "yes" if i % 2 else "no"} for i in range(60)]
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=rows)

    resp = client.post(
        "/datasets/profile",
        json={
            "staged_dataset_id": staged_id,
            "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
        },
    )

    assert resp.status_code == 200
    assert resp.json()["profile"]["row_count"] == 60


def test_profile_unknown_staged_id_returns_404(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """An unknown staged id surfaces a 404 rather than an empty-dataset 400."""
    client, _ = staged_client

    resp = client.post(
        "/datasets/profile",
        json={
            "staged_dataset_id": "does-not-exist",
            "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
        },
    )

    assert resp.status_code == 404
    assert resp.json()["detail"] == "dataset.staged.not_found"


def test_profile_inline_dataset_ignores_staged_id(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """An inline dataset wins; a staged id alongside it is not rehydrated."""
    client, store = staged_client
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=[{"q": "x", "a": "y"}])

    resp = client.post(
        "/datasets/profile",
        json={
            "dataset": [{"q": f"q{i}", "a": "yes"} for i in range(40)],
            "staged_dataset_id": staged_id,
            "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
        },
    )

    assert resp.status_code == 200
    assert resp.json()["profile"]["row_count"] == 40


def test_profile_engine_hint_reshapes_plan_and_is_echoed(datasets_client: TestClient) -> None:
    """A black-box engine hint sizes the split for that engine and rides back on the plan."""
    payload = {
        "dataset": [{"q": "q1", "a": "yes"}, {"q": "q2", "a": "no"}] * 50,
        "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
        "seed": 42,
        "engine": "best_of_n",
    }

    resp = datasets_client.post("/datasets/profile", json=payload)

    assert resp.status_code == 200
    plan = resp.json()["plan"]
    assert plan["engine"] == "best_of_n"
    assert plan["counts"] == {"train": 0, "val": 80, "test": 20}


def test_profile_without_engine_hint_reports_no_engine(datasets_client: TestClient) -> None:
    """Omitting the hint keeps the GEPA-tuned default and a ``None`` engine on the plan."""
    payload = {
        "dataset": [{"q": "q1", "a": "yes"}, {"q": "q2", "a": "no"}] * 50,
        "column_mapping": {"inputs": {"question": "q"}, "outputs": {"answer": "a"}},
        "seed": 42,
    }

    resp = datasets_client.post("/datasets/profile", json=payload)

    assert resp.status_code == 200
    plan = resp.json()["plan"]
    assert plan["engine"] is None
    assert plan["counts"]["train"] > 0


def test_stage_sample_stages_rows_and_returns_a_preview(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """A staged sample is referenced by id, with a short preview instead of every row."""
    client, store = staged_client
    sample_id = client.get("/datasets/samples").json()["samples"][0]["sample_id"]

    resp = client.post(f"/datasets/samples/{sample_id}/stage")

    assert resp.status_code == 200
    body = resp.json()
    staged_id = body["wizard_state"]["staged_dataset_id"]
    staged_rows = store.get_staged_dataset(staged_id, "alice")
    assert staged_rows
    assert body["row_count"] == len(staged_rows)
    assert body["preview"] == staged_rows[:3]
    assert "rows" not in body
    assert body["wizard_state"]["dataset_ready"] is True


def test_stage_sample_unknown_id_returns_404(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """An unknown sample id is a 404, and nothing is staged."""
    client, _store = staged_client

    resp = client.post("/datasets/samples/not-a-sample/stage")

    assert resp.status_code == 404


def test_column_roles_accept_a_file_wider_than_100_columns(datasets_client: TestClient) -> None:
    """A 120-column upload gets its roles set; the parser has no column cap either."""
    columns = [f"c{i}" for i in range(120)]
    payload = {"dataset_columns": columns, "column_roles": {"c0": "input", "c119": "output"}}

    resp = datasets_client.post("/datasets/column-roles", json=payload)

    assert resp.status_code == 200, resp.text
    wizard_state = resp.json()["wizard_state"]
    assert wizard_state["dataset_columns"] == columns
    assert wizard_state["columns_configured"] is True


def test_validate_warns_when_too_few_cases_are_held_out(datasets_client: TestClient) -> None:
    """Under five rows the split is valid but warns that no case is held out; five rows warn nothing."""
    fractions = {"train": 0.5, "val": 0.25, "test": 0.25}
    small = datasets_client.post("/datasets/validate", json={"row_count": 4, "fractions": fractions}).json()
    assert small["valid"] is True
    assert len(small["warnings"]) == 1
    assert "not a held-out result" in small["warnings"][0]
    enough = datasets_client.post("/datasets/validate", json={"row_count": 5, "fractions": fractions}).json()
    assert enough["warnings"] == []


def test_validate_accepts_a_train_only_split_with_a_warning(datasets_client: TestClient) -> None:
    """A train-only split sums to 1.0, so it is valid; it only warns that nothing is held out (SKY-1196)."""
    fractions = {"train": 1.0, "val": 0.0, "test": 0.0}
    body = datasets_client.post("/datasets/validate", json={"row_count": 100, "fractions": fractions}).json()
    assert body["valid"] is True
    assert body["errors"] == []
    assert len(body["warnings"]) == 1
    assert "0 validation and 0 test rows" in body["warnings"][0]


@pytest.mark.parametrize(
    ("row_count", "fractions", "warning"),
    [
        (6, {"train": 0.7, "val": 0.15, "test": 0.15}, None),
        (5, {"train": 0.7, "val": 0.15, "test": 0.15}, None),
        (3, {"train": 0.7, "val": 0.15, "test": 0.15}, "Fewer than 5 cases"),
        (3, {"train": 1.0, "val": 0.0, "test": 0.0}, "Fewer than 5 cases"),
        (20, {"train": 1.0, "val": 0.0, "test": 0.0}, "0 validation and 0 test rows"),
        (20, {"train": 0.0, "val": 1.0, "test": 0.0}, "0 validation and 0 test rows"),
        (20, {"train": 0.0, "val": 0.0, "test": 1.0}, "0 validation and 0 test rows"),
        (20, {"train": 0.0, "val": 0.5, "test": 0.5}, None),
    ],
)
def test_validate_warns_from_the_runs_own_counts(
    datasets_client: TestClient, row_count: int, fractions: dict[str, float], warning: str | None
) -> None:
    """The held-out warning follows the run's split counts, which give each non-zero fraction a row.

    Args:
        datasets_client: Client for the datasets router.
        row_count: Rows the request names.
        fractions: The train/val/test fractions the request names.
        warning: Text of the one expected warning, or None for no warning.
    """
    body = datasets_client.post("/datasets/validate", json={"row_count": row_count, "fractions": fractions}).json()
    assert body["valid"] is True
    if warning is None:
        assert body["warnings"] == []
    else:
        assert len(body["warnings"]) == 1
        assert warning in body["warnings"][0]


def test_rows_for_agent_returns_three_cut_rows_of_the_staged_dataset(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """The agent reads at most three real rows by staged id, each long value cut (SKY-752)."""
    client, store = staged_client
    rows = [{"q": f"q{i}", "a": i, "essay": "x" * 1000} for i in range(5)]
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=rows)

    resp = client.get("/datasets/rows-for-agent", params={"staged_dataset_id": staged_id})

    assert resp.status_code == 200
    body = resp.json()
    assert body["row_count"] == 5
    assert [row["q"] for row in body["rows"]] == ["q0", "q1", "q2"]
    assert [row["a"] for row in body["rows"]] == [0, 1, 2]
    assert len(body["rows"][0]["essay"]) == 301
    assert body["rows"][0]["essay"].endswith("…")
    assert store.get_staged_dataset(staged_id, "alice") == rows


def test_rows_for_agent_without_a_staged_dataset_returns_404(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """No staged id, or an id of another user, is a 404, never an empty list (SKY-752)."""
    client, store = staged_client
    other = store.stage_dataset(username="bob", dataset_filename="d.json", rows=[{"q": "x"}])

    missing = client.get("/datasets/rows-for-agent")
    foreign = client.get("/datasets/rows-for-agent", params={"staged_dataset_id": other})

    assert missing.status_code == 404
    assert foreign.status_code == 404
    assert foreign.json()["detail"] == "dataset.staged.not_found"


def test_rows_for_agent_caps_columns_names_and_total_size(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """A wide table with long column names stays small: 30 columns, cut names, a total cap (SKY-752)."""
    client, store = staged_client
    rows = [{f"{col:03d}{'c' * 300}": "v" * 300 for col in range(200)} for _ in range(3)]
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=rows)

    body = client.get("/datasets/rows-for-agent", params={"staged_dataset_id": staged_id}).json()

    assert body["column_count"] == 200
    assert len(body["rows"]) == 1
    assert all(len(row) == 30 for row in body["rows"])
    assert all(len(name) == 81 for row in body["rows"] for name in row)
    assert len(json.dumps(body["rows"], ensure_ascii=False)) <= 12_000


def test_rows_for_agent_keeps_cut_column_names_unique(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """Names that share their first 80 characters stay apart, so no column is lost (SKY-752)."""
    client, store = staged_client
    prefix = "p" * 97
    rows = [{f"{prefix}a": 1, f"{prefix}b": 2, f"{prefix}c": 3}]
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=rows)

    row = client.get("/datasets/rows-for-agent", params={"staged_dataset_id": staged_id}).json()["rows"][0]

    cut = "p" * 80 + "…"
    assert row == {cut: 1, f"{cut}#2": 2, f"{cut}#3": 3}


def test_rows_for_agent_keeps_one_row_with_escaped_values_under_the_total_cap(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """Values that JSON escapes to many characters still give an answer under the total cap (SKY-752)."""
    client, store = staged_client
    rows = [{f"c{col}": '"\n\x01' * 100 for col in range(30)} for _ in range(3)]
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=rows)

    body = client.get("/datasets/rows-for-agent", params={"staged_dataset_id": staged_id}).json()

    assert len(body["rows"]) == 1
    assert "c0" in body["rows"][0]
    assert len(json.dumps(body["rows"], ensure_ascii=False)) <= 12_000


def test_rows_for_agent_schema_names_any_dataset_not_only_a_staged_one() -> None:
    """The route also serves library datasets, so the row count says "dataset" (SKY-752)."""
    schema = datasets_router.DatasetRowsForAgentResponse.model_json_schema()

    assert schema["properties"]["row_count"]["description"] == "Rows in the whole dataset."


def test_rows_for_agent_shows_nested_cells_as_json(
    staged_client: tuple[TestClient, FakeJobStore],
) -> None:
    """A dict or list cell reads as JSON text, not a Python repr (SKY-752)."""
    client, store = staged_client
    rows = [{"meta": {"lang": "עברית", "ok": True}, "tags": ["a", None]}]
    staged_id = store.stage_dataset(username="alice", dataset_filename="d.json", rows=rows)

    row = client.get("/datasets/rows-for-agent", params={"staged_dataset_id": staged_id}).json()["rows"][0]

    assert row == {"meta": '{"lang": "עברית", "ok": true}', "tags": '["a", null]'}


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store with the dataset-library tables (no pgvector)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


def _library_client(store: _MemStore, username: str) -> TestClient:
    """Mount the datasets and library routers on one store, authed as ``username``.

    Args:
        store: Backing store both routers read and write.
        username: Identity the auth dependency resolves to.

    Returns:
        A ``TestClient`` over both routers.
    """
    app = FastAPI()
    app.include_router(create_datasets_router(job_store=store))
    app.include_router(create_dataset_library_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=username, role="user", groups=()
    )
    return TestClient(app, raise_server_exceptions=False)


def test_rows_for_agent_reads_a_saved_library_dataset_of_the_owner() -> None:
    """A library dataset is read by its id with the same caps, and only by a user who can open it (SKY-752)."""
    store = _MemStore()
    alice = _library_client(store, "alice")
    rows = [{"q": f"q{i}", "essay": "x" * 1000} for i in range(5)]
    saved = alice.post(
        "/datasets/library",
        json={
            "name": "Essays",
            "source": "upload",
            "dataset": rows,
            "column_schema": {"column_order": ["q", "essay"], "column_roles": {"q": "input", "essay": "output"}},
        },
    )
    assert saved.status_code == 200, saved.text
    dataset_id = saved.json()["dataset"]["id"]

    resp = alice.get("/datasets/rows-for-agent", params={"source_dataset_id": dataset_id})
    foreign = _library_client(store, "bob").get("/datasets/rows-for-agent", params={"source_dataset_id": dataset_id})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["row_count"] == 5
    assert [row["q"] for row in body["rows"]] == ["q0", "q1", "q2"]
    assert len(body["rows"][0]["essay"]) == 301
    assert foreign.status_code == 404


def test_rows_for_agent_never_reads_the_library_when_a_staged_id_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An expired staged id is a 404, never another dataset's rows; a missing library dataset is its own 404 (SKY-752).

    The wizard can hold a library id from an earlier pick next to the staged
    id of a newer upload, so the library rows can belong to another file.
    """
    store = _MemStore()
    alice = _library_client(store, "alice")
    saved = alice.post(
        "/datasets/library",
        json={
            "name": "Mail",
            "source": "upload",
            "dataset": [{"q": "hello"}],
            "column_schema": {"column_order": ["q"], "column_roles": {"q": "input"}},
        },
    )
    assert saved.status_code == 200, saved.text
    dataset_id = saved.json()["dataset"]["id"]

    expired = alice.get(
        "/datasets/rows-for-agent", params={"staged_dataset_id": "expired", "source_dataset_id": dataset_id}
    )
    assert expired.status_code == 404
    assert expired.json()["detail"] == "dataset.staged.not_found"

    monkeypatch.setattr(datasets_router.DatasetLibraryStore, "get_rows", lambda _self, _dataset_id: None)
    no_rows = alice.get("/datasets/rows-for-agent", params={"source_dataset_id": dataset_id})
    assert no_rows.status_code == 404
    assert no_rows.json()["detail"] == t_en("dataset.library.not_found")


def test_validate_rejects_a_row_count_above_the_cap(datasets_client: TestClient) -> None:
    """A huge row count is refused before the split arithmetic runs (SKY-1196).

    Args:
        datasets_client: Client for the datasets router.
    """
    fractions = {"train": 0.7, "val": 0.15, "test": 0.15}
    resp = datasets_client.post("/datasets/validate", json={"row_count": 10**300, "fractions": fractions})
    assert resp.status_code == 422


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_split_fractions_reject_a_non_finite_part(bad: float) -> None:
    """NaN fails every comparison, so the validator refuses non-finite parts by name (SKY-1196).

    Args:
        bad: The non-finite value put in each fraction in turn.
    """
    for part in ("train", "val", "test"):
        fractions = {"train": 0.0, "val": 0.0, "test": 0.0} | {part: bad}
        with pytest.raises(ValueError, match="finite"):
            SplitFractions(**fractions)


def test_split_counts_of_a_huge_total_end_fast_and_use_every_row() -> None:
    """Float error on a huge total cannot make the count loops run for long (SKY-1196)."""
    total = 10**300
    started = time.monotonic()
    counts = split_counts(total, SplitFractions())
    assert time.monotonic() - started < 1.0
    assert counts.train + counts.val + counts.test == total
    assert min(counts.train, counts.val, counts.test) > 0


@pytest.mark.parametrize("total", [1, 2, 3, 4, 5, 6, 7, 10, 19, 20, 99, 100, 1001, 9_999_999])
def test_split_counts_of_normal_totals_keep_their_largest_remainder_result(total: int) -> None:
    """The loop bounds change no count a real dataset can have.

    Args:
        total: Rows in the dataset.
    """
    counts = split_counts(total, SplitFractions())
    assert counts.train + counts.val + counts.test == total
    expected = {20: (14, 3, 3), 10: (7, 2, 1), 5: (3, 1, 1), 3: (1, 1, 1), 2: (1, 1, 0), 1: (1, 0, 0)}
    if total in expected:
        assert (counts.train, counts.val, counts.test) == expected[total]


def _unbounded_allocate(total: int, shares: tuple[float, ...]) -> list[int]:
    """Run the split count loops as they were before the bulk steps, as a reference.

    Args:
        total: Number of examples to hand out.
        shares: Fractions summing to 1.0, in split order.

    Returns:
        One count per share, adding up to ``total``.
    """
    exact = [total * share for share in shares]
    counts = [max(math.floor(value), 1) if share > 0 else 0 for value, share in zip(exact, shares, strict=True)]
    held = [index for index, share in enumerate(shares) if share > 0]
    shortfall = total - sum(counts)
    while shortfall > 0:
        counts[max(held, key=lambda index: exact[index] - counts[index])] += 1
        shortfall -= 1
    while shortfall < 0:
        above_floor = [index for index, count in enumerate(counts) if count > 1]
        if above_floor:
            counts[max(above_floor, key=lambda index: counts[index])] -= 1
        else:
            holding = [index for index in reversed(range(len(counts))) if counts[index] > 0]
            counts[max(holding, key=lambda index: -shares[index])] -= 1
        shortfall += 1
    return counts


@pytest.mark.parametrize("total", [9_999_999, 10_000_000])
@pytest.mark.parametrize(
    "shares",
    [
        (0.5000004, 0.5000004, 0.0),
        (0.4999996, 0.4999996, 0.0),
        (0.3333336, 0.3333336, 0.3333336),
        (0.3333331, 0.3333331, 0.3333331),
        (0.7000009, 0.15, 0.15),
        (0.6999991, 0.15, 0.15),
    ],
)
def test_split_counts_near_the_row_cap_match_the_unbounded_loops(
    total: int, shares: tuple[float, float, float]
) -> None:
    """Inside the row cap, a split near the sum tolerance gets the unbounded loops' counts (SKY-1196).

    Args:
        total: Rows in the dataset, at or near the validate row cap.
        shares: Train/val/test fractions whose sum is near the 1e-6 tolerance.
    """
    counts = split_counts(total, SplitFractions(train=shares[0], val=shares[1], test=shares[2]))
    assert [counts.train, counts.val, counts.test] == _unbounded_allocate(total, shares)
