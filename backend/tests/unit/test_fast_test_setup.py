"""Check that the test speed-ups in ``fast_test_setup.py`` give the same results as the code they replace."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi._compat.v2 import ModelField
from pydantic import TypeAdapter
from pydantic.fields import FieldInfo

import fast_test_setup


def test_threads_that_use_a_field_first_share_one_validator_of_fastapi(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first use builds the validator once, and it gives the results of FastAPI's own field.

    Args:
        monkeypatch: Puts FastAPI's own field code back for the comparison.
    """
    late = ModelField(field_info=FieldInfo(annotation=int, gt=1), name="count")
    assert "_type_adapter" not in vars(late)

    def adapter(_number: int) -> TypeAdapter[int]:
        """Read the validator.

        Args:
            _number: The number of the call.

        Returns:
            The validator.
        """
        return late._type_adapter

    with ThreadPoolExecutor(8) as threads:
        assert len({id(found) for found in threads.map(adapter, range(8))}) == 1

    monkeypatch.setattr(ModelField, "__post_init__", fast_test_setup.real_field_post_init)
    own = ModelField(field_info=FieldInfo(annotation=int, gt=1), name="count")
    assert "_type_adapter" in vars(own)
    for value in ("2", "1", "x"):
        assert late.validate(value) == own.validate(value)
    assert late._type_adapter.json_schema() == own._type_adapter.json_schema()
