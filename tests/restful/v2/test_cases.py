"""Test the v2 cases (see vendor.py): each recorded case is mocked by a test here.

tests/vendor replays every case against the vendor's servers: so a case's answer that
is mocked here is checked against the vendor's own (see tests/restful/cases.py).
"""

from __future__ import annotations

import importlib

import pytest

from tests.restful.cases import Case, Kind

from .vendor import CASES


def test_case_ids_are_unique() -> None:
    """Each case has its own id (it is the id of its live test)."""

    ids = [c.id for c in CASES]
    assert sorted(ids) == sorted(set(ids))


@pytest.mark.parametrize(
    "case", [c for c in CASES if c.kind is Kind.RECORDED], ids=lambda c: c.id
)
def test_case_is_mocked(case: Case) -> None:
    """Each recorded case names the test here that mocks its answer."""

    assert case.mocked_by is not None
    file_name, test_name = case.mocked_by.split("::")

    module = importlib.import_module(f"{__package__}.{file_name.removesuffix('.py')}")
    assert callable(getattr(module, test_name, None)), case.mocked_by
