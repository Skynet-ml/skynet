"""Tests for ``GET /optimizers``: which optimizers fit a setup and whether they can run here."""

from __future__ import annotations

import pytest

from ...i18n import t, t_locale
from ...service_gateway.optimization.blackbox import service as _bb_service
from .test_submissions_router import _FakeJobStore, make_client


@pytest.fixture
def runtimes_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report every sandbox and proposer runtime as available.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(_bb_service, "agent_target_unavailable_reason", lambda _settings: None)
    monkeypatch.setattr(_bb_service, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)


def _catalog(monkeypatch: pytest.MonkeyPatch, data_mode: str) -> dict:
    """Fetch the catalog for one setup.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        data_mode: Single input or pairs.

    Returns:
        The response JSON.
    """
    client = make_client(_FakeJobStore(), monkeypatch=monkeypatch)
    resp = client.get("/optimizers", params={"data_mode": data_mode})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.usefixtures("runtimes_up")
@pytest.mark.usefixtures("runtimes_up")
def test_repo_offers_auto_first_then_the_blackbox_engines(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository run gets Auto as the default, then every black-box engine, under the same contract."""
    body = _catalog(monkeypatch, "pairs")

    by_id = {option["id"]: option for option in body["options"]}
    assert list(by_id) == ["auto", "gepa", "best_of_n", "autoresearch", "shinka_evolve"]
    assert body["default"] == "auto"
    assert body["auto_resolves_to"] == ["auto"]
    assert by_id["auto"]["family"] == "auto"
    assert by_id["auto"]["uses_feedback"] is True
    assert body["run_entry"] == "def run(artifact, input)"
    assert body["metric_signature"] == "def score(input, output, expected=None)"
    assert by_id["gepa"]["family"] == "blackbox"
    assert by_id["gepa"]["uses_feedback"] is True
    assert by_id["best_of_n"]["uses_feedback"] is False
    assert body["sandbox_available"] is True
    assert all(option["available"] for option in body["options"])


@pytest.mark.usefixtures("runtimes_up")
def test_every_harness_step_engine_and_auto_send_native_proposer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every engine that runs harness steps, and Auto, tells the wizard it takes a proposer (SKY-1119)."""
    body = _catalog(monkeypatch, "pairs")

    flags = {option["id"]: option["native_proposer"] for option in body["options"]}
    assert flags == {"auto": True, "gepa": True, "best_of_n": True, "autoresearch": True, "shinka_evolve": True}


def test_blackbox_availability_follows_the_engine_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Engines that need the managed sandbox are unavailable with its reason, and so is Auto."""
    monkeypatch.setattr(_bb_service, "agent_target_unavailable_reason", lambda _settings: None)
    monkeypatch.setattr(
        _bb_service,
        "native_runtime_unavailable_reason",
        lambda runtime, _settings: "Managed sandbox is missing" if runtime == "vercel" else None,
    )

    repo = _catalog(monkeypatch, "pairs")

    by_id = {option["id"]: option for option in repo["options"]}
    assert by_id["gepa"]["available"] is True
    assert by_id["gepa"]["unavailable_reason"] is None
    assert by_id["autoresearch"]["available"] is False
    assert "Managed sandbox is missing" in by_id["autoresearch"]["unavailable_reason"]
    assert by_id["auto"]["available"] is False
    assert by_id["auto"]["unavailable_reason"]


def test_missing_sandbox_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    """The evaluator sandbox reason is passed through for the wizard to show."""
    monkeypatch.setattr(_bb_service, "agent_target_unavailable_reason", lambda _settings: "no sandbox here")
    monkeypatch.setattr(_bb_service, "native_runtime_unavailable_reason", lambda _runtime, _settings: None)

    body = _catalog(monkeypatch, "single")

    assert body["sandbox_available"] is False
    assert body["sandbox_reason"] == "no sandbox here"


@pytest.mark.parametrize("locale", ["en", "he"])
def test_a_local_run_without_docker_blocks_every_engine_in_the_screen_language(
    monkeypatch: pytest.MonkeyPatch, locale: str
) -> None:
    """Each engine opens a local box, so each one shows the Docker step in the language of the screen.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        locale: The language of the screen.
    """
    reason = t("sandbox.docker_not_installed")
    client = make_client(_FakeJobStore(), monkeypatch=monkeypatch)
    monkeypatch.setattr(_bb_service.settings, "local_mode", True)
    monkeypatch.setattr(_bb_service, "agent_target_unavailable_reason", lambda _settings: reason)
    monkeypatch.setattr(_bb_service, "native_runtime_unavailable_reason", lambda _runtime, _settings: reason)

    body = client.get("/optimizers", params={"data_mode": "pairs"}, headers={"Accept-Language": locale}).json()

    expected = t_locale(locale, "sandbox.docker_not_installed")
    assert body["sandbox_reason"] == expected
    assert {option["id"] for option in body["options"]} == {
        "auto",
        "gepa",
        "best_of_n",
        "autoresearch",
        "shinka_evolve",
    }
    assert {(option["available"], option["unavailable_reason"]) for option in body["options"]} == {(False, expected)}


@pytest.mark.parametrize(
    "params",
    [
        {"data_mode": "many"},
        {},
    ],
)
def test_unknown_setup_is_422(monkeypatch: pytest.MonkeyPatch, params: dict) -> None:
    """Data modes outside the contract, or none, are rejected.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        params: Query parameters to send.
    """
    client = make_client(_FakeJobStore(), monkeypatch=monkeypatch)

    assert client.get("/optimizers", params=params).status_code == 422


@pytest.mark.usefixtures("runtimes_up")
@pytest.mark.parametrize("kind", ["repo", "dspy_program"])
def test_a_stale_artifact_kind_query_is_ignored(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """An old tab may still send ``artifact_kind``; the catalog ignores it and answers as usual.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        kind: An artifact kind an old client sent.
    """
    client = make_client(_FakeJobStore(), monkeypatch=monkeypatch)

    resp = client.get("/optimizers", params={"artifact_kind": kind, "data_mode": "pairs"})

    assert resp.status_code == 200, resp.text
    assert "artifact_kind" not in resp.json()
    assert resp.json()["options"][0]["id"] == "auto"
