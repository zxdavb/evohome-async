"""Test the edge cases of the ControlSystem, Zone and HotWater modes.

Older systems do not support all system modes, and some modes have been renamed in
newer systems. These tests check that the client handles these cases correctly, falling
back to appropriate alternatives where possible and raising errors where not.
"""

from __future__ import annotations

from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod
from pathlib import Path
from typing import TYPE_CHECKING, Final
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FakeDatetime

import evohomeasync2 as evo2
from evohomeasync2 import CommTask, HotWater, Zone
from evohomeasync2.const import SystemMode, ZoneMode
from tests.const import EDGE_FIXTURES
from tests.fakes import FIXTURES_V2 as FIXTURES, PUT_RESPONSE_V2

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2 import ControlSystem
    from evohomeasync2.auth import Auth


# The EDGE_FIXTURES' TCSs have both AutoWithReset & DHW, or neither: this one's has only
# the former
_AUTO_WITH_RESET_NO_DHW_FIXTURE: Final = "hass_101355"

# Of the EDGE_FIXTURES, only this one's zones allow VacationHold (without its limits)
_VACATION_HOLD_FIXTURE: Final = "hass_118169"
_NO_VACATION_HOLD_FIXTURE: Final = "default"
# ...and of all the fixtures, only this one's zones have its limits (so can be temporary)
_VACATION_HOLD_LIMITS_FIXTURE: Final = "hass_032585"


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    name = metafunc.function.__name__

    names: tuple[str, ...]
    if name == test_ctl_reset.__name__:
        names = (*EDGE_FIXTURES, _AUTO_WITH_RESET_NO_DHW_FIXTURE)
    elif name == test_zon_set_mode_rejects_vacation_hold.__name__:
        names = (_NO_VACATION_HOLD_FIXTURE,)
    elif name == test_zon_set_mode_vacation_hold.__name__:
        names = (_VACATION_HOLD_LIMITS_FIXTURE,)
    elif "_vacation_hold" in name:
        names = (_VACATION_HOLD_FIXTURE,)
    else:
        names = EDGE_FIXTURES
    folders = [Path(FIXTURES) / name for name in names]

    if missing := [p for p in folders if not p.is_dir()]:
        raise pytest.fail(
            f"Missing fixture folder(s): {', '.join(str(p) for p in missing)}"
        )

    metafunc.parametrize(
        "fixture_folder", sorted(folders), ids=(p.name for p in sorted(folders))
    )


async def test_ctl_reset(
    put_requests: AsyncMock,
    auth: Auth,
    tcs: ControlSystem,
) -> None:
    """ControlSystem.reset() should emulate `AutoWithReset` if it is unavailable.

    In either case, it should reset the DHW (if any).
    """

    # each emulated PUT returns its own comm task, to check their order
    tcs_task = CommTask(auth, "1000000001")
    zon_tasks = [CommTask(auth, str(2000000001 + i)) for i in range(len(tcs.zones))]
    dhw_task = CommTask(auth, "3000000001")

    with (
        patch.object(
            Zone, "reset", new_callable=AsyncMock, side_effect=zon_tasks
        ) as mock_zone_reset,
        patch.object(
            HotWater, "reset", new_callable=AsyncMock, return_value=dhw_task
        ) as mock_dhw_reset,
        patch.object(
            tcs, "set_auto", new_callable=AsyncMock, return_value=tcs_task
        ) as mock_set_auto,
    ):
        tasks = await tcs.reset()

    if SystemMode.AUTO_WITH_RESET in tcs.allowed_modes:
        url = f"temperatureControlSystem/{tcs.id}/mode"
        mode = {
            "system_mode": SystemMode.AUTO_WITH_RESET,
            "permanent": True,
        }

        put_requests.assert_awaited_once_with(HTTPMethod.PUT, url, json=mode)
        mock_set_auto.assert_not_awaited()
        mock_zone_reset.assert_not_awaited()

        if tcs.hotwater is not None:
            mock_dhw_reset.assert_awaited_once()

        # the TCS's task, then the DHW's (if any)
        expected_ids = [PUT_RESPONSE_V2["id"]] + ([dhw_task.id] if tcs.hotwater else [])
        assert [t.id for t in tasks] == expected_ids

    else:
        mock_set_auto.assert_awaited_once()
        put_requests.assert_not_awaited()
        assert mock_zone_reset.await_count == len(tcs.zones)

        if tcs.hotwater is not None:
            mock_dhw_reset.assert_awaited_once()

        # the TCS's task, then each zone's, then the DHW's (if any)
        expected = [tcs_task, *zon_tasks] + ([dhw_task] if tcs.hotwater else [])
        assert tasks == expected


async def test_ctl_set_auto_falls_back_to_heat(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """ControlSystem.set_auto() should use `Heat` if `Auto` is unavailable."""

    expected_mode = (
        SystemMode.AUTO if SystemMode.AUTO in tcs.allowed_modes else SystemMode.HEAT
    )

    url = f"temperatureControlSystem/{tcs.id}/mode"
    mode = {
        "system_mode": expected_mode,
        "permanent": True,
    }

    await tcs.set_auto()

    put_requests.assert_awaited_once_with(HTTPMethod.PUT, url, json=mode)


async def test_ctl_set_heatingoff_falls_back_to_off(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """ControlSystem.set_heatingoff() should use `Off` if `HeatingOff` is unavailable."""

    expected_mode = (
        SystemMode.OFF
        if SystemMode.OFF in tcs.allowed_modes
        else SystemMode.HEATING_OFF
    )

    url = f"temperatureControlSystem/{tcs.id}/mode"
    mode = {
        "system_mode": expected_mode,
        "permanent": True,
    }

    await tcs.set_heatingoff()

    put_requests.assert_awaited_once_with(HTTPMethod.PUT, url, json=mode)


# Zone set_mode tests...


async def test_zon_set_mode_rejects_vacation_hold(
    zone: Zone,
) -> None:
    """Zone.set_mode(VacationHold) should raise when VacationHold is not supported."""

    assert ZoneMode.VACATION_HOLD not in zone.allowed_modes  # as per the fixture

    with pytest.raises(evo2.InvalidSetModeError):
        await zone.set_mode(ZoneMode.VACATION_HOLD, temperature=20.0)


async def test_zon_set_mode_vacation_hold(
    put_requests: AsyncMock,
    zone: Zone,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Zone.set_mode(VacationHold) should PUT the correct payload when supported.

    An until is allowed only if the mode can be temporary, i.e. if the zone has the
    limits of VacationHold (as has this test's fixture, unlike most).
    """

    assert ZoneMode.VACATION_HOLD in zone.allowed_modes  # as per the fixture

    freezer.move_to("2025-07-10T12:00:00Z")

    await zone.set_mode(
        ZoneMode.VACATION_HOLD,
        temperature=15.0,
        until=dt.now(tz=UTC) + td(days=7),
    )

    put_requests.assert_awaited_once_with(
        HTTPMethod.PUT,
        f"temperatureZone/{zone.id}/heatSetpoint",
        json={
            "setpoint_mode": ZoneMode.VACATION_HOLD,
            "heat_setpoint_value": 15.0,
            "time_until": FakeDatetime(2025, 7, 17, 12, 0, tzinfo=UTC),
        },
    )


async def test_zon_set_mode_vacation_hold_rejects_until(
    zone: Zone,
) -> None:
    """Zone.set_mode(VacationHold) should reject an until, if it cannot be temporary."""

    assert ZoneMode.VACATION_HOLD in zone.allowed_modes  # as per the fixture

    with pytest.raises(evo2.InvalidSetModeError, match="until must be None"):
        await zone.set_mode(
            ZoneMode.VACATION_HOLD,
            temperature=15.0,
            until=dt.now(tz=UTC) + td(days=7),
        )


async def test_zon_set_mode_vacation_hold_without_until(
    put_requests: AsyncMock,
    zone: Zone,
) -> None:
    """Zone.set_mode(VacationHold) should need no until (and accept a string mode)."""

    assert ZoneMode.VACATION_HOLD in zone.allowed_modes  # as per the fixture

    await zone.set_mode("vacation_hold", temperature=15.0)

    put_requests.assert_awaited_once_with(
        HTTPMethod.PUT,
        f"temperatureZone/{zone.id}/heatSetpoint",
        json={
            "setpoint_mode": ZoneMode.VACATION_HOLD,
            "heat_setpoint_value": 15.0,
        },
    )


async def test_zon_set_mode_vacation_hold_rejects_duration(
    zone: Zone,
) -> None:
    """Zone.set_mode(VacationHold) should reject a duration (it takes only an until)."""

    assert ZoneMode.VACATION_HOLD in zone.allowed_modes  # as per the fixture

    with pytest.raises(evo2.InvalidSetModeError, match="duration must be None"):
        await zone.set_mode(
            ZoneMode.VACATION_HOLD, temperature=15.0, duration=td(days=7)
        )
