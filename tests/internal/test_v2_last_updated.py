"""Test the times at which a v2 entity's status was last updated.

Unlike Location.status_last_fetched (see tests/public/test_v2_last_fetched.py), these are
of the value that the entity has: they are per entity.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime as dt, timedelta as td
from pathlib import Path
from typing import TYPE_CHECKING, Final
from unittest.mock import AsyncMock, patch

from evohomeasync2.const import SZ_GATEWAYS, SZ_TEMPERATURE_CONTROL_SYSTEMS, SZ_ZONES
from tests.fakes import FIXTURES_V2 as FIXTURES

if TYPE_CHECKING:
    import pytest
    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2 import ControlSystem, HotWater, Location


_INTERVAL: Final = td(minutes=5)
_T0: Final = dt(2025, 1, 1, tzinfo=UTC)
_T1: Final = _T0 + _INTERVAL


# A fixture with a single location, gateway & TCS that has both zones and a DHW
def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    folder = Path(FIXTURES) / "default"
    metafunc.parametrize("fixture_folder", [folder], ids=[folder.name])


async def test_status_last_updated(
    loc: Location,
    tcs: ControlSystem,
    dhw: HotWater,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Every entity is updated by a fetch, except for one that is missing from it."""

    missing, *zones = tcs.zones
    updated = (loc, *loc.gateways, tcs, dhw, *zones)

    freezer.move_to(_T0)
    status = deepcopy(await loc.get_status())
    assert all(e._status_last_updated == _T0 for e in (*updated, missing))

    tcs_status = status[SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0]
    del tcs_status[SZ_ZONES][0]

    freezer.tick(_INTERVAL)
    with patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=status)):
        await loc.get_status()

    assert all(e._status_last_updated == _T1 for e in updated)
    assert missing._status_last_updated == _T0
