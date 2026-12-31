"""Tests of the skills switch for the agents that Skynet runs itself."""

from pathlib import PurePath
from types import SimpleNamespace

import pytest

from core.local.t3 import skill_switch
from core.local.t3.client import T3DisconnectedError
from core.service_gateway.agents.skills import Skill, parse_skill


def _skill(name: str) -> Skill:
    """Make a skill.

    Args:
        name: Its name.

    Returns:
        The skill.
    """
    return parse_skill(name, PurePath(f"/skills/{name}/SKILL.md"), f"---\ndescription: {name}\n---\nDo it.")


async def test_a_skill_that_is_off_is_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The name counts in any letter case, and the order stays."""

    async def call(group: str, method: str) -> list[str]:
        """Answer as the engine does."""
        assert (group, method) == ("skills", "disabled")
        return ["REVIEW"]

    engine = SimpleNamespace(client=lambda: SimpleNamespace(call=call))
    monkeypatch.setattr(skill_switch, "get_engine", lambda: engine)
    kept = await skill_switch.switched_on([_skill("ship"), _skill("review"), _skill("audit")])
    assert [skill.name for skill in kept] == ["ship", "audit"]


async def test_no_engine_leaves_every_skill(monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat that needs no engine keeps its skills while the engine is off."""

    def client() -> None:
        """Refuse as an engine that is off."""
        raise T3DisconnectedError("disconnected", "off", reason="off")

    monkeypatch.setattr(skill_switch, "get_engine", lambda: SimpleNamespace(client=client))
    assert [skill.name for skill in await skill_switch.switched_on([_skill("ship")])] == ["ship"]
