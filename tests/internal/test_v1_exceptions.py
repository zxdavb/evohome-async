"""Test the exceptions raised by the v1 client."""

from __future__ import annotations

from pathlib import Path

import pytest

from _evohome import exceptions as _exc
from evohomeasync import EvohomeClient, exceptions as exc
from tests.common import exceptions_constructed, get_tcs
from tests.fakes import FIXTURES_V1 as FIXTURES

_ERR_MSG = "GET url: response failed validation: ..."


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "fixture_folder" not in metafunc.fixturenames:
        return

    folders = [
        p for p in Path(FIXTURES).glob("*") if p.is_dir() and p.name == "default"
    ]

    if not folders:
        raise pytest.fail("Missing fixture folder(s)")

    metafunc.parametrize(
        "fixture_folder", sorted(folders), ids=(p.name for p in sorted(folders))
    )


async def test_unknown_zone(
    ec1: EvohomeClient,
) -> None:
    """Test asking for a zone that does not exist raises BadApiRequestError."""

    tcs = get_tcs(ec1)

    with pytest.raises(exc.BadApiRequestError) as exc_info:
        tcs._get_zone("no such zone")

    assert exc_info.value.reason is exc.RequestErrorReason.ZONE_UNKNOWN


def test_exceptions_are_exported() -> None:
    """Test every exception the client can raise is exported by its exceptions module.

    That is, any that its code (or the shared code) constructs, as the very same class,
    so a consumer can catch it as evohomeasync.exceptions.<name>.
    """

    constructed = exceptions_constructed("_evohome", "evohomeasync")
    assert "BadUserCredentialsError" in constructed  # i.e. the scan finds them

    assert not (missing := constructed - set(exc.__all__)), f"not exported: {missing}"
    for name in constructed:
        assert getattr(exc, name) is getattr(_exc, name)
