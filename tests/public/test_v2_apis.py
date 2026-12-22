"""Test the v2 methods that set the mode of a TCS, DHW or zone."""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest

from evohomeasync2 import (
    InvalidSetModeError,
    InvalidSetScheduleError,
    RequestErrorReason,
)
from evohomeasync2.const import DhwState, SystemMode, TimingMode, ZoneMode
from tests.fakes import FIXTURES_V2 as FIXTURES

if TYPE_CHECKING:
    from collections.abc import Awaitable
    from contextlib import AbstractContextManager
    from typing import Any, TypedDict

    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2 import CommTask, ControlSystem, HotWater, Location, Zone
    from evohomeasync2.typedefs import EvoAllowedSystemModesT

    class _SetZoneTimeT(TypedDict, total=False):  # the set time of a set_mode()
        duration: td


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    folders = [
        p for p in Path(FIXTURES).glob("*") if p.is_dir() and p.name == "default"
    ]

    if not folders:
        raise pytest.fail("Missing fixture folder(s)")

    metafunc.parametrize(
        "fixture_folder", sorted(folders), ids=(p.name for p in sorted(folders))
    )


# a timespan that would end now, or in the past, is accepted by the vendor (as an until)
# but ignored by the controller, so it is rejected
_IN_THE_FUTURE = "must end in the future"


# Test the ControlSystem APIs (their PUTs are tested in tests/restful)...


@pytest.mark.parametrize("api_name", ["set_auto", "set_heatingoff"])
async def test_ctl_set_mode_sans_until(
    tcs: ControlSystem,
    api_name: str,
) -> None:
    """Test the APIs of a TCS's modes that can't be temporary don't take an until."""

    with pytest.raises(TypeError):  # got an unexpected keyword argument 'until'
        await getattr(tcs, api_name)(until=dt.now(tz=UTC) + td(days=3))


# Test input flexibility (accept str/StrEnum mode/state, dt|str until)...

# NOTE: a StrEnum is equal to its str, so also check that a str is coerced (via `is`)


@pytest.mark.parametrize(
    ("state", "until"),
    [
        pytest.param(DhwState.ON, dt(2025, 7, 13, 12, 0, tzinfo=UTC), id="enum"),
        pytest.param("on", "2025-07-13T12:00:00Z", id="str"),
    ],
)
async def test_dhw_set_state(
    put_requests: AsyncMock,
    dhw: HotWater,
    freezer: FrozenDateTimeFactory,
    state: DhwState | str,
    until: dt | str,
) -> None:
    """Test set_state() accepts a state & until as either type (and normalises them)."""

    freezer.move_to("2025-07-10T12:00:00Z")

    await dhw.set_state(state, until=until)

    EXPECTED_JSON = {
        "mode": ZoneMode.TEMPORARY_OVERRIDE,
        "state": DhwState.ON,
        "until_time": dt(2025, 7, 13, 12, 0, tzinfo=UTC),
    }

    assert put_requests.call_args[1] == {"json": EXPECTED_JSON}
    assert put_requests.call_args[1]["json"]["state"] is DhwState.ON


@pytest.mark.parametrize(
    "schedule",
    [[{"date": dt(2026, 1, 1, tzinfo=UTC)}], "[not json", "{}", "null", 42],
    ids=["not_serializable", "not_json", "json_dict", "json_null", "not_a_list_or_str"],
)
async def test_set_schedule_rejects_invalid(
    put_requests: AsyncMock,
    zone: Zone,
    schedule: Any,
) -> None:
    """An invalid schedule is rejected (with its reason) before any request is made."""

    with pytest.raises(InvalidSetScheduleError) as exc_info:
        await zone.set_schedule(schedule)

    put_requests.assert_not_awaited()
    assert exc_info.value.reason is RequestErrorReason.SCHEDULE_INVALID


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
@pytest.mark.parametrize(
    "malformed",
    [
        {"zone_id": "1234567", "name": "Kitchen"},
        {"zone_id": "1234567", "name": "Kitchen", "daily_schedules": None},
        {"daily_schedules": []},
        "not a dict",
    ],
    ids=["no_days", "null_days", "no_id_or_name", "not_a_dict"],
)
async def test_set_schedules_rejects_malformed(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    malformed: Any,
    *,
    match_by_name: bool,
) -> None:
    """If any schedule is malformed, none are restored (not even those before it)."""

    schedules = await tcs.get_schedules()

    with pytest.raises(InvalidSetScheduleError) as exc_info:
        await tcs.set_schedules([*schedules, malformed], match_by_name=match_by_name)

    put_requests.assert_not_awaited()
    assert exc_info.value.reason is RequestErrorReason.SCHEDULE_INVALID
    assert f"schedules[{len(schedules)}]" in str(exc_info.value)  # i.e. which one


async def test_set_schedules_by_name_only(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    zone: Zone,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A schedule without an id can be matched by name (or not), but not by id."""

    days: Any = [{"name": n, "daily_schedules": []} for n in (zone.name, "Unknown")]

    # False, as not all of the TCS's schedules were restored
    assert await tcs.set_schedules(days, match_by_name=True) is False

    put_requests.assert_awaited_once()  # the PUT of the zone
    assert "(Unknown): unknown name" in caplog.text

    with pytest.raises(InvalidSetScheduleError):
        await tcs.set_schedules(days)


# Test ControlSystem.set_mode() (with a duration/period, rather than an until)...


@pytest.mark.parametrize(
    ("system_mode", "kwargs", "now_until"),
    [
        pytest.param(
            SystemMode.AUTO_WITH_ECO,
            {"duration": td(hours=2)},
            ("2025-07-10T12:00:00Z", dt(2025, 7, 10, 14, 0, tzinfo=UTC)),
            id="duration",
        ),
        pytest.param(  # midnight BST (UTC+1) is 23:00 UTC
            SystemMode.AWAY,
            {"period": td(days=3)},
            ("2025-07-10T12:00:00Z", dt(2025, 7, 12, 23, 0, tzinfo=UTC)),
            id="period",
        ),
        pytest.param(  # the clocks go back (BST -> GMT) on 2025-10-26
            SystemMode.DAY_OFF,
            {"period": td(days=2)},
            ("2025-10-25T12:00:00Z", dt(2025, 10, 27, 0, 0, tzinfo=UTC)),
            id="period_over_dst",
        ),
        pytest.param(  # 01:30 BST + 1h is 01:30 GMT (the clocks go back at 02:00 BST)
            SystemMode.AUTO_WITH_ECO,
            {"duration": td(hours=1)},
            ("2025-10-26T00:30:00Z", dt(2025, 10, 26, 1, 30, tzinfo=UTC)),
            id="duration_over_dst_end",
        ),
        pytest.param(  # 00:30 GMT + 2h is 03:30 BST (the clocks go forward at 01:00 GMT)
            SystemMode.AUTO_WITH_ECO,
            {"duration": td(hours=2)},
            ("2025-03-30T00:30:00Z", dt(2025, 3, 30, 2, 30, tzinfo=UTC)),
            id="duration_over_dst_start",
        ),
        pytest.param(  # the maximum duration is allowed
            SystemMode.AUTO_WITH_ECO,
            {"duration": td(days=1)},
            ("2025-07-10T12:00:00Z", dt(2025, 7, 11, 12, 0, tzinfo=UTC)),
            id="duration_max",
        ),
        pytest.param(  # the maximum period is allowed (midnight BST is 23:00 UTC)
            SystemMode.AWAY,
            {"period": td(days=99)},
            ("2025-07-10T12:00:00Z", dt(2025, 10, 16, 23, 0, tzinfo=UTC)),
            id="period_max",
        ),
    ],
)
async def test_ctl_set_mode_temporary(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    freezer: FrozenDateTimeFactory,
    system_mode: SystemMode,
    kwargs: dict[str, Any],  # some of these are rejected by the overloads
    *,
    now_until: tuple[str, dt],
) -> None:
    """Test set_mode() ends a duration from now, and a period from midnight."""

    now, expected = now_until
    freezer.move_to(now)

    await tcs.set_mode(system_mode, **kwargs)

    json = put_requests.call_args[1]["json"]

    assert json["system_mode"] == system_mode
    assert json["permanent"] is False
    assert json["time_until"] == expected  # the same instant, whatever its TZ


@pytest.mark.parametrize("system_mode", [SystemMode.AWAY, "away"], ids=["enum", "str"])
async def test_ctl_set_mode_permanent(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    system_mode: SystemMode | str,
) -> None:
    """Test set_mode() without a duration/period sets the mode indefinitely."""

    url = f"temperatureControlSystem/{tcs.id}/mode"
    mode = {"system_mode": SystemMode.AWAY, "permanent": True}

    await tcs.set_mode(system_mode)

    put_requests.assert_awaited_once_with(HTTPMethod.PUT, url, json=mode)
    assert put_requests.call_args[1]["json"]["system_mode"] is SystemMode.AWAY


# no known system has such a mode, so this one is made up
_NOT_PERMANENT_MODE: EvoAllowedSystemModesT = {
    "system_mode": SystemMode.AUTO_WITH_ECO,
    "can_be_permanent": False,
    "can_be_temporary": True,
    "max_duration": "1.00:00:00",
    "timing_resolution": "01:00:00",
    "timing_mode": TimingMode.DURATION,
}


async def test_ctl_set_mode_not_permanent(
    tcs: ControlSystem,
) -> None:
    """Test set_mode() rejects a mode that can't be permanent, sans until/duration/period."""

    with (
        patch.object(
            type(tcs),
            "allowed_system_modes",
            new_callable=PropertyMock,
            return_value=(_NOT_PERMANENT_MODE,),
        ),
        pytest.raises(InvalidSetModeError, match="until or duration must be given"),
    ):
        await tcs.set_mode(SystemMode.AUTO_WITH_ECO)


async def test_ctl_set_system_mode_not_permanent(
    tcs: ControlSystem,
) -> None:
    """Test set_system_mode() rejects a mode that can't be permanent, sans duration/period."""

    with (
        patch.object(
            type(tcs),
            "allowed_system_modes",
            new_callable=PropertyMock,
            return_value=(_NOT_PERMANENT_MODE,),
        ),
        pytest.warns(DeprecationWarning, match=r"use \.set_mode\(\)"),
        pytest.raises(InvalidSetModeError, match="until or duration must be given"),
    ):
        await tcs.set_system_mode(SystemMode.AUTO_WITH_ECO)  # ty: ignore[deprecated]


# no known system has such modes, so these are made up
_ZERO_RESOLUTION_MODE: EvoAllowedSystemModesT = {
    "system_mode": SystemMode.AUTO_WITH_ECO,
    "can_be_permanent": True,
    "can_be_temporary": True,
    "max_duration": "1.00:00:00",
    "timing_resolution": "00:00:00",
    "timing_mode": TimingMode.DURATION,
}
_SUB_DAY_PERIOD_MODE: EvoAllowedSystemModesT = {
    "system_mode": SystemMode.AWAY,
    "can_be_permanent": True,
    "can_be_temporary": True,
    "max_duration": "2.00:00:00",
    "timing_resolution": "12:00:00",
    "timing_mode": TimingMode.PERIOD,
}


async def test_ctl_set_mode_zero_resolution(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """Test a zero timing_resolution leaves the multiple check to the vendor."""

    with (
        patch.object(
            type(tcs),
            "allowed_system_modes",
            new_callable=PropertyMock,
            return_value=(_ZERO_RESOLUTION_MODE,),
        ),
    ):
        await tcs.set_mode(SystemMode.AUTO_WITH_ECO, duration=td(minutes=90))

    put_requests.assert_awaited_once()


@pytest.mark.parametrize(
    "duration",
    [
        pytest.param(td(0), id="zero"),
        pytest.param(td(hours=-1), id="negative"),
    ],
)
async def test_ctl_set_mode_zero_resolution_rejects(
    tcs: ControlSystem,
    duration: td,
) -> None:
    """Test a zero timing_resolution still requires a duration to be positive."""

    with (
        patch.object(
            type(tcs),
            "allowed_system_modes",
            new_callable=PropertyMock,
            return_value=(_ZERO_RESOLUTION_MODE,),
        ),
        pytest.raises(InvalidSetModeError, match=_IN_THE_FUTURE),
    ):
        await tcs.set_mode(SystemMode.AUTO_WITH_ECO, duration=duration)


async def test_ctl_set_mode_period_ended_earlier_today(
    tcs: ControlSystem,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a period under a day is rejected, if it would have ended earlier today."""

    freezer.move_to("2025-07-10T15:00:00Z")  # the period ended at 11:00 UTC (12:00 BST)

    with (
        patch.object(
            type(tcs),
            "allowed_system_modes",
            new_callable=PropertyMock,
            return_value=(_SUB_DAY_PERIOD_MODE,),
        ),
        pytest.raises(InvalidSetModeError, match=_IN_THE_FUTURE),
    ):
        await tcs.set_mode(SystemMode.AWAY, period=td(hours=12))


# In Europe/London, the hour from 01:00 is repeated on 2026-10-25: first as BST
# (+01:00), then as GMT (+00:00, i.e. fold=1). These tests patch location.now(), as
# freezegun drops the fold (a frozen 01:15 UTC becomes 01:15 BST, i.e. 00:15 UTC).


def _now_in_dst_fold(
    location: Location, utc_now: dt, /
) -> AbstractContextManager[object]:
    """Patch location.now() to return utc_now in the location's TZ (keeping its fold)."""
    return patch.object(
        location, "now", return_value=utc_now.astimezone(location.tzinfo)
    )


async def test_ctl_set_mode_period_ended_in_dst_fold(tcs: ControlSystem) -> None:
    """Test a period that has ended is rejected, in the hour repeated when DST ends.

    At 01:15 GMT, a period of 90 mins ends at 01:30 BST (00:30 UTC), so has ended.
    """

    with (
        _now_in_dst_fold(tcs.location, dt(2026, 10, 25, 1, 15, tzinfo=UTC)),
        pytest.raises(InvalidSetModeError, match=_IN_THE_FUTURE),
    ):
        await tcs.set_mode(SystemMode.AWAY, period=td(minutes=90))


async def test_ctl_set_mode_period_of_one_day(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """Test a period of a day is accepted, if it is a multiple of a shorter resolution."""

    with (
        patch.object(
            type(tcs),
            "allowed_system_modes",
            new_callable=PropertyMock,
            return_value=(_SUB_DAY_PERIOD_MODE,),
        ),
    ):
        await tcs.set_mode(SystemMode.AWAY, period=td(days=1))

    put_requests.assert_awaited_once()


_OUT_OF_RANGE = "is out of range"  # a datetime would overflow


@pytest.mark.parametrize(
    ("system_mode", "kwargs"),
    [
        pytest.param(SystemMode.AUTO_WITH_ECO, {"duration": td.max}, id="dur_max"),
        pytest.param(SystemMode.AUTO_WITH_ECO, {"duration": td.min}, id="dur_min"),
        pytest.param(SystemMode.AWAY, {"period": td.max}, id="period_max"),
        pytest.param(SystemMode.AWAY, {"period": td.min}, id="period_min"),
    ],
)
async def test_ctl_set_mode_rejects_out_of_range(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    system_mode: SystemMode,
    kwargs: dict[str, Any],  # some of these are rejected by the overloads
) -> None:
    """Test set_mode() rejects a huge duration/period, rather than overflow."""

    with pytest.raises(InvalidSetModeError, match=_OUT_OF_RANGE):
        await tcs.set_mode(system_mode, **kwargs)

    put_requests.assert_not_awaited()


_OUTSIDE_LIMITS = "should be a multiple of"  # ... and at most the max_duration


@pytest.mark.parametrize(
    ("system_mode", "kwargs"),
    [
        pytest.param(  # max_duration is "1.00:00:00"
            SystemMode.AUTO_WITH_ECO, {"duration": td(hours=25)}, id="dur_too_long"
        ),
        pytest.param(  # max_duration is "99.00:00:00"
            SystemMode.AWAY, {"period": td(days=100)}, id="period_too_long"
        ),
        pytest.param(  # timing_resolution is "01:00:00"
            SystemMode.AUTO_WITH_ECO, {"duration": td(minutes=90)}, id="dur_resolution"
        ),
        pytest.param(  # timing_resolution is "1.00:00:00"
            SystemMode.AWAY, {"period": td(days=1, hours=6)}, id="period_resolution"
        ),
    ],
)
async def test_ctl_set_mode_logs_outside_limits(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    caplog: pytest.LogCaptureFixture,
    system_mode: SystemMode,
    kwargs: dict[str, Any],  # some of these are rejected by the overloads
) -> None:
    """Test set_mode() logs (as debug) a request outside its limits, but sends it.

    The vendor accepts such a request, and the controller honours it.
    """

    with caplog.at_level(logging.DEBUG):
        await tcs.set_mode(system_mode, **kwargs)

    put_requests.assert_awaited_once()
    assert any(
        r.levelno == logging.DEBUG and _OUTSIDE_LIMITS in r.getMessage()
        for r in caplog.records
    )
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)


async def test_ctl_set_mode_warns_period_too_short(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test set_mode() warns of a period under a day (every time), but sends it.

    The controller extends such an Away to the coming midnight.
    """

    freezer.move_to("2025-07-10T06:00:00Z")  # so a period of 12h ends in the future

    with caplog.at_level(logging.WARNING):
        for _ in range(calls := 2):
            await tcs.set_mode(SystemMode.AWAY, period=td(hours=12))

    # each call is sent, and warns (i.e. not only the first)
    assert put_requests.await_count == calls
    assert len(caplog.records) == calls
    assert all("should be at least one day" in r.getMessage() for r in caplog.records)


async def test_ctl_set_system_mode_permanent(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """Test set_system_mode() without a duration/period sets the mode indefinitely."""

    url = f"temperatureControlSystem/{tcs.id}/mode"
    mode = {"system_mode": SystemMode.AWAY, "permanent": True}

    with pytest.warns(DeprecationWarning, match=r"use \.set_mode\(\)"):
        await tcs.set_system_mode("away")  # ty: ignore[deprecated]

    put_requests.assert_awaited_once_with(HTTPMethod.PUT, url, json=mode)


async def test_ctl_set_system_mode_is_deprecated(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test set_system_mode() warns, and still sets the mode."""

    freezer.move_to("2025-07-10T12:00:00Z")

    with pytest.warns(DeprecationWarning, match=r"use \.set_mode\(\)"):
        await tcs.set_system_mode(SystemMode.AUTO_WITH_ECO, duration=td(hours=2))  # ty: ignore[deprecated]

    json = put_requests.call_args[1]["json"]

    assert json["system_mode"] == SystemMode.AUTO_WITH_ECO
    assert json["permanent"] is False
    assert json["time_until"] == dt(2025, 7, 10, 14, 0, tzinfo=UTC)


async def test_ctl_set_mode_does_not_limit_until(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test set_mode() does not check an until against the max_duration."""

    freezer.move_to("2025-07-10T12:00:00Z")

    await tcs.set_mode(SystemMode.AUTO_WITH_ECO, until=dt.now(tz=UTC) + td(hours=25))

    json = put_requests.call_args[1]["json"]

    assert json["permanent"] is False
    assert json["time_until"] == dt(2025, 7, 11, 13, 0, tzinfo=UTC)


# Test Zone/HotWater.set_mode() (with a duration, rather than an until)...


async def test_zon_set_mode_with_duration(
    put_requests: AsyncMock,
    zone: Zone,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a zone's duration ends that long from now (as a TemporaryOverride)."""

    freezer.move_to("2025-07-10T12:00:00Z")

    await zone.set_mode(
        ZoneMode.TEMPORARY_OVERRIDE,
        temperature=20.5,
        duration=td(hours=1, minutes=30),
    )

    put_requests.assert_awaited_once_with(
        HTTPMethod.PUT,
        f"temperatureZone/{zone.id}/heatSetpoint",
        json={
            "setpoint_mode": ZoneMode.TEMPORARY_OVERRIDE,
            "heat_setpoint_value": 20.5,
            "time_until": dt(2025, 7, 10, 13, 30, tzinfo=UTC),
        },
    )


async def test_dhw_set_mode_with_duration(
    put_requests: AsyncMock,
    dhw: HotWater,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a DHW's duration ends that long from now (as a TemporaryOverride)."""

    freezer.move_to("2025-07-10T12:00:00Z")

    await dhw.set_mode(
        ZoneMode.TEMPORARY_OVERRIDE, state=DhwState.ON, duration=td(hours=2)
    )

    put_requests.assert_awaited_once_with(
        HTTPMethod.PUT,
        f"domesticHotWater/{dhw.id}/state",
        json={
            "mode": ZoneMode.TEMPORARY_OVERRIDE,
            "state": DhwState.ON,
            "until_time": dt(2025, 7, 10, 14, 0, tzinfo=UTC),
        },
    )


# the zone's and the DHW's max_duration is "1.00:00:00", timing_resolution "00:10:00"
_MUST_BE_NONE = "duration must be None, not '1:00:00'"

DURATION_REJECTS = [
    pytest.param(
        ZoneMode.FOLLOW_SCHEDULE, {"duration": td(hours=1)}, _MUST_BE_NONE, id="follow"
    ),
    pytest.param(
        ZoneMode.PERMANENT_OVERRIDE, {"duration": td(hours=1)}, _MUST_BE_NONE, id="perm"
    ),
    pytest.param(
        ZoneMode.TEMPORARY_OVERRIDE, {}, "until or duration must be given", id="temp"
    ),
    pytest.param(
        ZoneMode.TEMPORARY_OVERRIDE, {"duration": td(0)}, _IN_THE_FUTURE, id="zero"
    ),
    pytest.param(
        ZoneMode.TEMPORARY_OVERRIDE,
        {"duration": td(hours=-1)},
        _IN_THE_FUTURE,
        id="neg",
    ),
    pytest.param(
        ZoneMode.TEMPORARY_OVERRIDE, {"duration": td.max}, _OUT_OF_RANGE, id="max"
    ),
    pytest.param(
        ZoneMode.TEMPORARY_OVERRIDE, {"duration": td.min}, _OUT_OF_RANGE, id="min"
    ),
    pytest.param(  # not allowed here (if it were, a duration is rejected: see edges tests)
        ZoneMode.VACATION_HOLD, {"duration": td(days=7)}, "Unsupported mode", id="vac"
    ),
]


@pytest.mark.parametrize(("mode", "kwargs", "match"), DURATION_REJECTS)
async def test_zon_set_mode_rejects_duration(
    zone: Zone,
    mode: ZoneMode,
    kwargs: _SetZoneTimeT,
    match: str,
) -> None:
    """Test a zone's set_mode() rejects an invalid duration before any PUT is made."""

    temperature = None if mode is ZoneMode.FOLLOW_SCHEDULE else 20.0

    with pytest.raises(InvalidSetModeError, match=match):
        await zone.set_mode(mode, temperature=temperature, **kwargs)


DURATION_LOGS = [
    pytest.param(td(hours=25), id="long"),
    pytest.param(td(minutes=15), id="resolution"),
]


@pytest.mark.parametrize("duration", DURATION_LOGS)
async def test_zon_set_mode_logs_duration(
    put_requests: AsyncMock,
    zone: Zone,
    caplog: pytest.LogCaptureFixture,
    duration: td,
) -> None:
    """Test a zone's set_mode() logs (as debug) a duration outside its limits."""

    with caplog.at_level(logging.DEBUG):
        await zone.set_mode(
            ZoneMode.TEMPORARY_OVERRIDE, temperature=20.0, duration=duration
        )

    put_requests.assert_awaited_once()
    assert _OUTSIDE_LIMITS in caplog.text


async def test_dhw_set_mode_logs_duration(
    put_requests: AsyncMock,
    dhw: HotWater,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a DHW's set_mode() logs (as debug) a duration outside its limits.

    The check is shared with a zone, which tests it fully.
    """

    duration = td(hours=25)

    with caplog.at_level(logging.DEBUG):
        await dhw.set_mode(
            ZoneMode.TEMPORARY_OVERRIDE, state=DhwState.ON, duration=duration
        )

    put_requests.assert_awaited_once()
    assert _OUTSIDE_LIMITS in caplog.text


# the vendor accepts an until that has passed, but the controller ignores it
_IN_THE_PAST = [
    pytest.param(td(0), id="now"),
    pytest.param(td(hours=-1), id="past"),
]
_UNTIL_IN_THE_FUTURE = "until must be in the future"


async def _rejects_until(
    set_mode: Awaitable[CommTask], put_requests: AsyncMock, /
) -> None:
    """Await a set_mode() (with an until), and check it is rejected before any PUT."""

    with pytest.raises(InvalidSetModeError, match=_UNTIL_IN_THE_FUTURE):
        await set_mode

    put_requests.assert_not_awaited()


@pytest.mark.parametrize("delta", _IN_THE_PAST)
async def test_zon_set_mode_rejects_until(
    put_requests: AsyncMock, zone: Zone, delta: td
) -> None:
    """Test a zone's set_mode() rejects an until that has passed."""

    until = dt.now(tz=UTC) + delta
    await _rejects_until(
        zone.set_mode(ZoneMode.TEMPORARY_OVERRIDE, temperature=20.0, until=until),
        put_requests,
    )


async def test_dhw_set_mode_rejects_until(
    put_requests: AsyncMock, dhw: HotWater
) -> None:
    """Test a DHW's set_mode() rejects an until that has passed.

    The check is shared with a zone, which tests it fully.
    """

    until = dt.now(tz=UTC) - td(hours=1)
    await _rejects_until(
        dhw.set_mode(ZoneMode.TEMPORARY_OVERRIDE, state=DhwState.ON, until=until),
        put_requests,
    )


async def test_zon_set_mode_until_in_the_future(
    put_requests: AsyncMock, zone: Zone
) -> None:
    """Test a zone's set_mode() sends an until that is in the future."""

    until = dt.now(tz=UTC) + td(hours=1)

    await zone.set_mode(ZoneMode.TEMPORARY_OVERRIDE, temperature=20.0, until=until)

    put_requests.assert_awaited_once()
    assert put_requests.call_args[1]["json"]["time_until"] == until


@pytest.mark.parametrize(
    ("utc_now", "local_until", "puts"),
    [  # each until is local time, as (hour, minute, fold): fold 0 is BST, 1 is GMT
        pytest.param(  # now 01:15 GMT, until 01:45 BST (00:45 UTC): it has passed
            dt(2026, 10, 25, 1, 15, tzinfo=UTC), (1, 45, 0), 0, id="passed"
        ),
        pytest.param(  # now 01:45 BST, until 01:15 GMT (01:15 UTC): it is ahead
            dt(2026, 10, 25, 0, 45, tzinfo=UTC), (1, 15, 1), 1, id="ahead"
        ),
    ],
)
async def test_zon_set_mode_until_in_dst_fold(
    put_requests: AsyncMock,
    zone: Zone,
    utc_now: dt,
    local_until: tuple[int, int, int],
    puts: int,
) -> None:
    """Test an until is compared as an instant, in the hour repeated when DST ends.

    The until has the location's own tzinfo, so would otherwise be compared to now by
    wall clock: the one that has passed would be sent, and the one ahead rejected.
    """

    hour, minute, fold = local_until
    until = dt(2026, 10, 25, hour, minute, fold=fold, tzinfo=zone.location.tzinfo)

    with _now_in_dst_fold(zone.location, utc_now):
        if not puts:
            with pytest.raises(InvalidSetModeError, match=_UNTIL_IN_THE_FUTURE):
                await zone.set_mode(
                    ZoneMode.TEMPORARY_OVERRIDE, temperature=20.0, until=until
                )
        else:
            await zone.set_mode(
                ZoneMode.TEMPORARY_OVERRIDE, temperature=20.0, until=until
            )

    assert put_requests.await_count == puts


@pytest.mark.parametrize(
    "temperature",
    [
        pytest.param(math.inf, id="inf"),  # NaN: see test_v2_mode_request_reasons.py
        pytest.param(-math.inf, id="-inf"),
    ],
)
async def test_zon_set_mode_rejects_non_finite_temperature(
    put_requests: AsyncMock,
    zone: Zone,
    temperature: float,
) -> None:
    """Test a zone's set_mode() rejects a NaN/infinite temperature before any PUT.

    It is not a valid JSON number, nor one that the controller can clamp.
    """

    with pytest.raises(InvalidSetModeError, match="must be a finite number"):
        await zone.set_mode(ZoneMode.PERMANENT_OVERRIDE, temperature=temperature)

    put_requests.assert_not_awaited()


# the zone's min/max_heat_setpoint are 5.0/35.0
TEMPERATURE_WARNS = [
    pytest.param(4.5, "should be from 5.0 to 35.0, not 4.5", id="too_low"),
    pytest.param(35.5, "should be from 5.0 to 35.0, not 35.5", id="too_high"),
]


@pytest.mark.parametrize(("temperature", "match"), TEMPERATURE_WARNS)
@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({}, id="permanent"),
        pytest.param({"until": dt(2025, 7, 11, tzinfo=UTC)}, id="until"),
        pytest.param({"duration": td(hours=1)}, id="duration"),
    ],
)
async def test_zon_set_mode_warns_temperature(
    put_requests: AsyncMock,
    zone: Zone,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    *,
    kwargs: dict[str, Any],  # some of these are rejected by the overloads
    temperature: float,
    match: str,
) -> None:
    """Test a zone's set_mode() warns of an out-of-range temperature, but sends it.

    The vendor accepts (and stores) such a temperature, but the controller clamps it.
    """

    # not @pytest.mark.freeze_time, which freezes the clock before the fixtures are
    # set up: a session-scoped one (e.g. cache_data_valid) would then be of that time
    freezer.move_to("2025-07-10T12:00:00Z")  # so the until is in the future

    mode = ZoneMode.PERMANENT_OVERRIDE if not kwargs else ZoneMode.TEMPORARY_OVERRIDE

    with caplog.at_level(logging.WARNING):
        await zone.set_mode(mode, temperature=temperature, **kwargs)

    assert put_requests.call_args[1]["json"]["heat_setpoint_value"] == temperature
    assert match in caplog.text


@pytest.mark.parametrize(
    "mode",
    [ZoneMode.PERMANENT_OVERRIDE, "permanent_override"],
    ids=["enum", "str"],
)
async def test_zon_set_mode_permanent(
    put_requests: AsyncMock,
    zone: Zone,
    mode: ZoneMode | str,
) -> None:
    """Test a zone's set_mode() PUTs a mode as a ZoneMode, indefinitely."""

    await zone.set_mode(mode, temperature=20.5)

    put_requests.assert_awaited_once_with(
        HTTPMethod.PUT,
        f"temperatureZone/{zone.id}/heatSetpoint",
        json={
            "setpoint_mode": ZoneMode.PERMANENT_OVERRIDE,
            "heat_setpoint_value": 20.5,
        },
    )
    json = put_requests.call_args[1]["json"]
    assert json["setpoint_mode"] is ZoneMode.PERMANENT_OVERRIDE


@pytest.mark.parametrize(
    ("mode", "state"),
    [(ZoneMode.PERMANENT_OVERRIDE, DhwState.ON), ("permanent_override", "on")],
    ids=["enum", "str"],
)
async def test_dhw_set_mode_permanent(
    put_requests: AsyncMock,
    dhw: HotWater,
    mode: ZoneMode | str,
    state: DhwState | str,
) -> None:
    """Test a DHW's set_mode() PUTs a mode & state as enums, indefinitely."""

    await dhw.set_mode(mode, state=state)

    put_requests.assert_awaited_once_with(
        HTTPMethod.PUT,
        f"domesticHotWater/{dhw.id}/state",
        json={"mode": ZoneMode.PERMANENT_OVERRIDE, "state": DhwState.ON},
    )
    json = put_requests.call_args[1]["json"]
    assert json["mode"] is ZoneMode.PERMANENT_OVERRIDE
    assert json["state"] is DhwState.ON
