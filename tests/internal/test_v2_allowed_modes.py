"""Test a zone's table of allowed modes (its entry for VacationHold).

The table is what Zone.set_mode() checks a request against (see test_v2_apis_edges.py).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from evohomeasync2.const import ZoneMode
from tests.fakes import FIXTURES_V2 as FIXTURES

if TYPE_CHECKING:
    from evohomeasync2 import Zone


# a fixture whose zones allow VacationHold (without its limits)
_VACATION_HOLD_FIXTURE: Final = "hass_118169"


@pytest.fixture
def fixture_folder() -> Path:
    return Path(FIXTURES) / _VACATION_HOLD_FIXTURE


async def test_zon_allowed_modes_table_vacation_hold(
    zone: Zone,
) -> None:
    """A zone's table of allowed modes should include VacationHold, if it is allowed.

    Its entry should have only the keys of the other modes' entries, and it can be
    temporary only if it has the limits (from the zone's vacation_hold_capabilities).
    """

    assert ZoneMode.VACATION_HOLD in zone.allowed_modes  # as per the fixture

    entry = zone._allowed_modes_table[ZoneMode.VACATION_HOLD]
    keys = {k for e in zone._allowed_modes_table.values() for k in e if e is not entry}

    assert entry["can_be_permanent"]
    assert entry["can_be_temporary"] is ("timing_resolution" in entry)
    assert "timing_mode" not in entry
    assert set(entry) <= keys


async def test_zon_allowed_modes_table_vacation_hold_limits(
    zone: Zone,
) -> None:
    """VacationHold's entry should have the max_duration/timing_resolution, if any.

    The capabilities are as per hass_032585, the only fixture that has them.
    """

    table = zone._build_allowed_modes_table(
        (ZoneMode.VACATION_HOLD,),
        max_duration="1.00:00:00",
        timing_resolution="00:10:00",  # these two are for TemporaryOverride
        vacation_hold={
            "is_changeable": True,
            "is_cancelable": True,
            "min_duration": "1.00:00:00",
            "max_duration": "365.23:45:00",
            "timing_resolution": "00:15:00",
        },
    )

    assert table == {
        ZoneMode.VACATION_HOLD: {
            "mode": ZoneMode.VACATION_HOLD,
            "can_be_permanent": True,
            "can_be_temporary": True,
            "max_duration": "365.23:45:00",
            "timing_resolution": "00:15:00",
        }
    }


async def test_zon_allowed_modes_table_vacation_hold_no_limits(
    zone: Zone,
) -> None:
    """VacationHold's entry should not be temporary, if it has no limits.

    The capabilities are as per most fixtures that have VacationHold.
    """

    table = zone._build_allowed_modes_table(
        (ZoneMode.VACATION_HOLD,),
        max_duration="1.00:00:00",
        timing_resolution="00:10:00",  # these two are for TemporaryOverride
        vacation_hold={"is_changeable": False, "is_cancelable": True},
    )

    assert table == {
        ZoneMode.VACATION_HOLD: {
            "mode": ZoneMode.VACATION_HOLD,
            "can_be_permanent": True,
            "can_be_temporary": False,
        }
    }


async def test_zon_allowed_modes_table_vacation_hold_no_capabilities(
    zone: Zone,
) -> None:
    """VacationHold's entry should not be temporary, if there are no capabilities.

    A DHW has no vacation_hold_capabilities (nor need a zone).
    """

    table = zone._build_allowed_modes_table(
        (ZoneMode.VACATION_HOLD,),
        max_duration="1.00:00:00",
        timing_resolution="00:10:00",  # these two are for TemporaryOverride
    )

    assert table[ZoneMode.VACATION_HOLD]["can_be_temporary"] is False
