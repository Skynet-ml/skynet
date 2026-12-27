"""Check that the test speed-ups in ``fast_test_setup.py`` give the same results as the code they replace."""

from __future__ import annotations

import enum

import pytest
from fastapi._compat import v2 as fastapi_models
from pydantic import BaseModel

import fast_test_setup


class _Color(enum.Enum):
    """An enum that only a nested field uses."""

    RED = "red"


class _Leaf(BaseModel):
    """A model that a list, a union and a dict use."""

    color: _Color | None = None


class _Tree(BaseModel):
    """A model that uses itself."""

    leaves: list[_Leaf]
    by_name: dict[str, _Leaf | int]
    parent: _Tree | None = None


def test_the_short_model_search_finds_the_models_of_the_fastapi_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """FastAPI's own search and the replacement give the same set.

    Args:
        monkeypatch: Puts FastAPI's own function back, because it calls itself through the module.
    """
    short = fastapi_models.get_flat_models_from_model(_Tree)
    monkeypatch.setattr(fastapi_models, "get_flat_models_from_model", fast_test_setup.real_flat_models_from_model)
    assert short == fastapi_models.get_flat_models_from_model(_Tree) == {_Tree, _Leaf, _Color}
