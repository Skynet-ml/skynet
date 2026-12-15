"""Tests for the harness registry: discovery, order, and launch output that matches the pre-registry catalog."""

from __future__ import annotations

import pkgutil
import re

import pytest

from core.api.model_catalog import REASONING_EFFORTS
from core.models import blackbox as blackbox_models
from core.models.blackbox import (
    BLACKBOX_HARNESS_PI,
    BLACKBOX_HARNESSES,
    BLACKBOX_LOCAL_HARNESSES,
    CLAUDE_CODE_LOCAL_ONLY,
    BlackboxProposer,
)

from .. import harnesses
from ..harness import reads_harness_dir
from ..harness_bridge import PARSERS
from ..harnesses import REGISTRY, HarnessSpec, register
from ..harnesses.base import GatewayConfig
from ..loop_tools import unsupported_proposer_settings
from ..service import validate_blackbox_payload
from .test_service import _payload

_GATEWAY = GatewayConfig(url="http://gateway.invalid", api_key="key")


def _efforts(spec: HarnessSpec) -> tuple[str, ...]:
    """Return the levels a harness declares; ``None`` means every Skynet level, and ``()`` means none.

    Args:
        spec: The registered harness.

    Returns:
        The effort levels to try.
    """
    return tuple(REASONING_EFFORTS) if spec.supported_efforts is None else spec.supported_efforts


# Every registered harness with no effort (its default) and with each level it declares (SKY-1104). The
# local-only harnesses run only in the Mac app, so the cloud submit check below leaves them out (SKY-1218).
_HARNESS_EFFORTS = [(spec_id, effort) for spec_id, spec in REGISTRY.items() for effort in (None, *_efforts(spec))]
_CLOUD_HARNESS_EFFORTS = [item for item in _HARNESS_EFFORTS if item[0] not in BLACKBOX_LOCAL_HARNESSES]
_LOCAL_HARNESS_EFFORTS = [item for item in _HARNESS_EFFORTS if item[0] in BLACKBOX_LOCAL_HARNESSES]


def test_model_harness_ids_match_the_registry() -> None:
    """Fail when a registered harness is in neither the request model's allowed ids nor the local-only ids."""
    assert (*(spec_id for spec_id in REGISTRY if spec_id not in BLACKBOX_LOCAL_HARNESSES), "custom") == (
        BLACKBOX_HARNESSES
    )
    assert set(BLACKBOX_LOCAL_HARNESSES) <= set(REGISTRY)
    assert not set(BLACKBOX_LOCAL_HARNESSES) & set(BLACKBOX_HARNESSES)


def test_every_harness_module_registers_its_agent() -> None:
    """Fail when a harness module registers no agent, or an agent has no module of its own (SKY-1104)."""
    modules = {module.name for module in pkgutil.iter_modules(harnesses.__path__)} - {"base"}
    assert modules == set(REGISTRY)
    assert all(spec.launch.__module__ == f"{harnesses.__name__}.{spec_id}" for spec_id, spec in REGISTRY.items())


def test_pi_is_the_default_harness() -> None:
    """Keep Pi as the proposer that a run gets when it names no harness (SKY-1104)."""
    assert BlackboxProposer().harness == BLACKBOX_HARNESS_PI
    assert next(iter(REGISTRY)) == BLACKBOX_HARNESS_PI


@pytest.mark.parametrize("spec_id", list(REGISTRY))
def test_every_harness_has_a_working_launch_and_known_efforts(spec_id: str) -> None:
    """Build each harness's launch, which reads its config from the step folder, at each effort it declares.

    Args:
        spec_id: The registered harness id.
    """
    spec = REGISTRY[spec_id]
    assert spec.output_format in PARSERS
    assert spec.supported_efforts is None or set(spec.supported_efforts) <= set(REASONING_EFFORTS)
    assert reads_harness_dir(spec)
    for effort in (None, *_efforts(spec)):
        launch = spec.launch("m", _GATEWAY, reasoning_effort=effort)
        assert launch.run_command.strip()


@pytest.mark.parametrize(("spec_id", "effort"), _CLOUD_HARNESS_EFFORTS)
def test_submit_accepts_every_harness_at_each_effort_it_declares(spec_id: str, effort: str | None) -> None:
    """Pass submit validation and the harness step's rules for each registered harness (SKY-1104).

    Args:
        spec_id: The registered harness id.
        effort: The run's reasoning effort, or ``None`` for the harness default.
    """
    payload = _payload(
        proposer={"harness": spec_id},
        reflection_model_config={"name": "fake/model", "extra": {"reasoning_effort": effort} if effort else {}},
    )
    validate_blackbox_payload(payload, verify_scorer=False)
    assert unsupported_proposer_settings(payload.proposer) == []


def test_register_rejects_a_duplicate_id() -> None:
    """Refuse a second spec with an id that is already registered."""
    existing = REGISTRY["pi"]
    with pytest.raises(ValueError, match="already registered"):
        register(HarnessSpec(id="pi", launch=existing.launch, binary="pi", version="0", output_format="pi"))
    assert REGISTRY["pi"] is existing


@pytest.mark.parametrize(("spec_id", "effort"), _LOCAL_HARNESS_EFFORTS)
def test_submit_accepts_a_local_only_harness_only_in_the_mac_app(
    spec_id: str, effort: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass a local-only harness in local mode, at each effort it declares, and refuse it in the cloud (SKY-1218).

    Args:
        spec_id: The registered local-only harness id.
        effort: The run's reasoning effort, or ``None`` for the harness default.
        monkeypatch: Pytest fixture for the server mode.
    """
    fields = {
        "proposer": {"harness": spec_id},
        "reflection_model_config": {"name": "fake/model", "extra": {"reasoning_effort": effort} if effort else {}},
    }
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    payload = _payload(**fields)
    validate_blackbox_payload(payload, verify_scorer=False)
    assert unsupported_proposer_settings(payload.proposer) == []

    monkeypatch.setattr(blackbox_models.settings, "local_mode", False)
    # ``_payload`` loads a stored payload, which skips the mode check, so a new proposer is validated here.
    with pytest.raises(ValueError, match=re.escape(CLAUDE_CODE_LOCAL_ONLY)):
        BlackboxProposer.model_validate(fields["proposer"])
