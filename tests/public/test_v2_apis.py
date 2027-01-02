"""Test the v2 methods that set the mode of a TCS, DHW or zone."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest

from evohomeasync2 import (
    InvalidGetScheduleError,
    InvalidSetModeError,
    InvalidSetScheduleError,
    RequestErrorReason,
    ResponseErrorReason,
)
from evohomeasync2.const import DhwState, SystemMode, TimingMode, ZoneMode
from tests.common import restore_statuses
from tests.fakes import FIXTURES_V2 as FIXTURES

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from typing import Any

    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2 import ControlSystem, HotWater, Location, Zone
    from evohomeasync2.typedefs import EvoAllowedSystemModesT, EvoTcsSchedulesT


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


def _drop_day(backup: Any) -> None:
    del backup["zones"][-1]["daily_schedules"][-1]


def _drop_id_and_name(backup: Any) -> None:
    del backup["zones"][-1]["zone_id"]
    del backup["zones"][-1]["name"]


def _repeat_day(backup: Any) -> None:
    days = backup["zones"][-1]["daily_schedules"]
    days[-1] = days[0]


def _too_cold(backup: Any) -> None:
    day = backup["zones"][-1]["daily_schedules"][0]
    day["switchpoints"][0]["heat_setpoint"] = 4.5  # some zones allow this, but not it


def _too_many_switchpoints(backup: Any) -> None:
    day = backup["dhw"]["daily_schedules"][0]
    day["switchpoints"] = [
        {"dhw_state": "on", "time_of_day": f"{h:02}:00:00"} for h in range(7)
    ]


def _too_hot(backup: Any) -> None:
    day = backup["zones"][-1]["daily_schedules"][0]
    day["switchpoints"][0]["heat_setpoint"] = 99.0


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
@pytest.mark.parametrize(
    ("spoil", "where"),
    [
        (lambda b: b["zones"][-1].pop("daily_schedules"), "daily_schedules"),
        (lambda b: b["zones"].append("not a dict"), "zones"),
        (lambda b: b.pop("zones"), "zones"),
        (lambda b: b["dhw"].update(name="Hot Water"), "name"),
        (_drop_id_and_name, "at least one of ['zone_id', 'name']"),
    ],
    ids=[
        "no_days",
        "not_a_dict",
        "no_zones",
        "dhw_name",
        "no_id_or_name",
    ],
)
async def test_restore_schedules_rejects_malformed(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    spoil: Callable[[Any], object],
    where: str,
    *,
    match_by_name: bool,
) -> None:
    """If the backup is malformed, none of its schedules are restored."""

    backup = json.loads(json.dumps(await tcs.backup_schedules()))
    spoil(backup)

    with pytest.raises(InvalidSetScheduleError) as exc_info:
        await tcs.restore_schedules(backup, match_by_name=match_by_name)

    put_requests.assert_not_awaited()
    assert exc_info.value.reason is RequestErrorReason.SCHEDULES_WRAPPER_INVALID
    assert where in str(exc_info.value)


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
@pytest.mark.parametrize(
    ("spoil", "where"),
    [
        (_drop_day, "each day"),
        (_repeat_day, "each day"),
        (_too_hot, "heat_setpoint"),
        (_too_cold, "heat_setpoint"),
        (_too_many_switchpoints, "switchpoints"),  # of the DHW
    ],
    ids=["missing_day", "repeated_day", "too_hot", "too_cold", "too_many_switchpoints"],
)
async def test_restore_schedules_skips_invalid(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    caplog: pytest.LogCaptureFixture,
    spoil: Callable[[Any], object],
    where: str,
    *,
    match_by_name: bool,
) -> None:
    """An invalid schedule is skipped, and the others are restored."""

    backup = json.loads(json.dumps(await tcs.backup_schedules()))
    spoil(backup)

    result = await tcs.restore_schedules(backup, match_by_name=match_by_name)
    assert sorted(restore_statuses(result)) == [
        "invalid",
        *["restored"] * len(tcs.zones),
    ]
    assert put_requests.await_count == len(tcs.zones)  # all but one, and the DHW

    (msg,) = (m for m in caplog.messages if "Schedule ignored of" in m)
    assert tcs.hotwater is not None
    keys = (  # of the schedules that are spoiled: what they were matched by
        (tcs.zones[-1].name, "DHW")
        if match_by_name
        else (tcs.zones[-1].id, tcs.hotwater.id)
    )
    assert any(f"Schedule ignored of '{k}': " in msg for k in keys)
    assert where in msg


async def test_restore_schedules_rejects_all_invalid(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """If there are none to restore, as those that aren't empty are invalid, raise."""

    backup: Any = await tcs.backup_schedules()
    del backup["dhw"]
    _drop_day(backup)
    for sch in backup["zones"][:-1]:
        sch["daily_schedules"] = []

    with pytest.raises(InvalidSetScheduleError, match="each day") as exc_info:
        await tcs.restore_schedules(backup)

    put_requests.assert_not_awaited()
    assert exc_info.value.reason is RequestErrorReason.SCHEDULE_INVALID


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
async def test_restore_schedules_rejects_none_matched(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    *,
    match_by_name: bool,
) -> None:
    """If no schedule has a match (e.g. a backup of another TCS), raise."""

    backup = await tcs.backup_schedules()
    del backup["dhw"]
    for sch in backup["zones"]:
        sch["zone_id"] = f"9{sch['zone_id']}"
        sch["name"] = f"Other {sch['name']}"

    empty: EvoTcsSchedulesT = {"zones": []}

    for schedules in (backup, empty):
        with pytest.raises(InvalidSetScheduleError, match="none match") as exc_info:
            await tcs.restore_schedules(schedules, match_by_name=match_by_name)
        assert exc_info.value.reason is RequestErrorReason.SCHEDULE_UNMATCHED

    put_requests.assert_not_awaited()


async def test_restore_schedules_rejects_list(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """A list of schedules (the format until v3.6.0) is rejected."""

    old_format: Any = (await tcs.backup_schedules())["zones"]

    with pytest.raises(InvalidSetScheduleError):
        await tcs.restore_schedules(old_format)

    put_requests.assert_not_awaited()


async def test_restore_schedules_without_ids(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """Schedules without ids can be restored by name, but not by id."""

    backup = await tcs.backup_schedules()
    for sch in backup["zones"]:
        del sch["zone_id"]
    del backup["dhw"]["dhw_id"]

    with pytest.raises(InvalidSetScheduleError, match="none match"):
        await tcs.restore_schedules(backup)

    put_requests.assert_not_awaited()

    result = await tcs.restore_schedules(backup, match_by_name=True)
    assert set(restore_statuses(result)) == {"restored"}
    assert put_requests.await_count == len(tcs.zones) + 1  # and the DHW


async def test_restore_schedules_unmatched(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    zone: Zone,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A schedule without a match is skipped, and the others are restored."""

    backup = await tcs.backup_schedules()
    del backup["dhw"]
    backup["zones"] = [
        sch | {"zone_id": id_}
        for sch, id_ in zip(backup["zones"][:2], (zone.id, "1234567"), strict=True)
    ]

    with caplog.at_level(logging.INFO):
        result = await tcs.restore_schedules(backup)

    assert result == {
        "matched_by": "id",
        "zones": [
            {"source": zone.id, "target": zone.id, "status": "restored"},
            {"source": "1234567", "target": None, "status": "unmatched"},
        ],
    }

    assert "Restoring 1 of 2 schedule(s), matched by ID..." in caplog.text
    assert "1 of 2 schedule(s) appear to have been restored" in caplog.text

    put_requests.assert_awaited_once()  # the PUT of the zone
    assert "Schedule ignored of '1234567': it has no match" in caplog.text


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
async def test_restore_schedules_repeated(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    caplog: pytest.LogCaptureFixture,
    *,
    match_by_name: bool,
) -> None:
    """If a zone has two schedules, neither is sent, and the others are restored."""

    backup = await tcs.backup_schedules()
    backup["zones"].append(backup["zones"][0])

    result = await tcs.restore_schedules(backup, match_by_name=match_by_name)

    unmatched = [r for r in result["zones"] if r["status"] == "unmatched"]
    assert unmatched == [result["zones"][0], result["zones"][-1]]
    assert all(r["target"] is None for r in unmatched)

    assert put_requests.await_count == len(tcs.zones)  # all but one, and the DHW
    assert not any(tcs.zones[0].id in str(c) for c in put_requests.await_args_list)

    prefix = f"{tcs} ({tcs.location.name})"
    msgs = [r.message for r in caplog.records if "2 entries" in r.message]
    key = tcs.zones[0].name if match_by_name else tcs.zones[0].id
    assert msgs == [
        f"{prefix}: Schedule ignored of '{key}': there are 2 entries in the backup"
    ]
    assert "No schedule to restore" not in caplog.text  # as it has two


async def test_restore_schedules_shared_name(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Zones that share a name can have schedules restored by ID, but not by name."""

    first, second = tcs.zones[:2]
    second.status["name"] = first.name

    backup = await tcs.backup_schedules()

    result = await tcs.restore_schedules(backup, match_by_name=True)
    assert restore_statuses(result) == [
        *["unmatched"] * 2,
        *["restored"] * (len(tcs.zones) - 1),  # all but two, and the DHW
    ]

    assert put_requests.await_count == len(tcs.zones) - 1  # all but two, and the DHW
    for zone in (first, second):
        assert not any(zone.id in str(c) for c in put_requests.await_args_list)
        assert f"'{zone.name}': it matches 2 zones" in caplog.text

    put_requests.reset_mock()

    result = await tcs.restore_schedules(backup)
    assert set(restore_statuses(result)) == {"restored"}
    assert put_requests.await_count == len(tcs.zones) + 1  # and the DHW


async def test_restore_schedules_unmatched_invalid(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """A schedule that has no match is not validated."""

    backup = await tcs.backup_schedules()
    _drop_day(backup)
    backup["zones"][-1]["zone_id"] = "1234567"

    result = await tcs.restore_schedules(backup)
    assert result["zones"][-1]["status"] == "unmatched"
    assert put_requests.await_count == len(tcs.zones)  # all but one, and the DHW


async def test_restore_schedules_partial(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    zone: Zone,
    dhw: HotWater,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A zone/DHW that has no schedule in the backup is left alone, with a warning."""

    backup = await tcs.backup_schedules()
    del backup["dhw"]
    backup["zones"] = [s for s in backup["zones"] if s["zone_id"] == zone.id]

    assert restore_statuses(await tcs.restore_schedules(backup)) == ["restored"]

    put_requests.assert_awaited_once()
    assert f"No schedule to restore for {dhw}" in caplog.text
    assert f"No schedule to restore for {zone}" not in caplog.text


async def test_get_schedules_omits_missing(
    tcs: ControlSystem,
    zone: Zone,
    dhw: HotWater,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A zone/DHW whose schedule can't be retrieved is left out, with a warning."""

    def error(child: HotWater | Zone) -> InvalidGetScheduleError:
        return InvalidGetScheduleError(f"{child}: No Schedule, or is invalid")

    with (
        caplog.at_level(logging.INFO),
        patch.object(zone, "get_schedule", side_effect=error(zone)),
        patch.object(dhw, "get_schedule", side_effect=error(dhw)),
    ):
        backup = await tcs.backup_schedules()

    assert "dhw" not in backup
    assert [s["zone_id"] for s in backup["zones"]] == [
        z.id for z in tcs.zones if z is not zone
    ]

    num = len(tcs.zones)
    assert caplog.messages == [  # the warnings say why
        *(
            f"{tcs} ({tcs.location.name}): Schedule ignored of {label}: No Schedule, or is invalid"
            for label in (f"{zone} ({zone.name})", dhw)
        ),
        (f"{tcs} ({tcs.location.name}): Backed up {num - 1} of {num + 1} schedule(s)"),
    ]


@pytest.mark.parametrize(
    ("of_zones", "of_dhw", "expected"),
    [
        ("SCHEDULE_MISSING", "SCHEDULE_MISSING", "SCHEDULE_MISSING"),
        ("SCHEDULE_MISSING", "SCHEDULE_INVALID", "SCHEDULE_INVALID"),
        ("SWITCHPOINTS_MISSING", "SCHEDULE_MISSING", "SCHEDULE_INVALID"),
    ],
    ids=["all_missing", "dhw_invalid", "zones_invalid"],
)
async def test_backup_schedules_raises_if_none(
    tcs: ControlSystem,
    dhw: HotWater,
    of_zones: str,
    of_dhw: str,
    expected: str,
) -> None:
    """If no schedules can be retrieved, raise (rather than return an empty backup)."""

    def error(reason: str) -> InvalidGetScheduleError:
        return InvalidGetScheduleError("", reason=ResponseErrorReason[reason])

    with (
        patch.object(type(tcs.zones[0]), "get_schedule", side_effect=error(of_zones)),
        patch.object(dhw, "get_schedule", side_effect=error(of_dhw)),
        pytest.raises(InvalidGetScheduleError, match="No schedules") as exc_info,
    ):
        await tcs.backup_schedules()

    assert exc_info.value.reason is ResponseErrorReason[expected]


async def test_schedules_skip_empty(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    zone: Zone,
    dhw: HotWater,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An empty schedule is backed up, but is not restored (the vendor rejects it)."""

    with (
        patch.object(zone, "get_schedule", return_value=[]),
        patch.object(dhw, "get_schedule", return_value=[]),
    ):
        backup = await tcs.backup_schedules()

    assert backup["dhw"]["daily_schedules"] == []
    assert backup["zones"][0]["zone_id"] == zone.id
    assert backup["zones"][0]["daily_schedules"] == []

    with caplog.at_level(logging.DEBUG):
        result = await tcs.restore_schedules(backup)

    assert restore_statuses(result) == [
        "empty",
        *["restored"] * (len(tcs.zones) - 1),
        "empty",
    ]
    assert put_requests.await_count == len(tcs.zones) - 1  # not the zone, nor the DHW

    ignored = [r for r in caplog.records if "exactly once, got []" in r.message]
    assert len(ignored) == len((zone, dhw))
    assert all(r.levelno == logging.DEBUG for r in ignored)  # it is normal

    assert backup["zones"][0]["daily_schedules"] == []  # the backup is unchanged
    assert "dhw" in backup


# Most of the requests that set_mode() rejects are in test_v2_mode_request_reasons.py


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


async def test_ctl_get_set_schedules_are_deprecated(
    put_requests: AsyncMock,
    tcs: ControlSystem,
) -> None:
    """The old names of backup_schedules() and restore_schedules() still work."""

    with pytest.warns(DeprecationWarning, match=r"use \.backup_schedules\(\)"):
        backup = await tcs.get_schedules()  # ty: ignore[deprecated]

    assert backup == await tcs.backup_schedules()

    for sch in backup["zones"]:  # so match_by_name must be passed on
        del sch["zone_id"]

    with pytest.warns(DeprecationWarning, match=r"use \.restore_schedules\(\)"):
        result = await tcs.set_schedules(backup, match_by_name=True)  # ty: ignore[deprecated]

    assert result is True
    assert put_requests.await_count == len(tcs.zones) + 1  # and the DHW

    backup["zones"][0]["daily_schedules"] = []  # doesn't affect the result
    with pytest.warns(DeprecationWarning, match=r"use \.restore_schedules\(\)"):
        assert await tcs.set_schedules(backup, match_by_name=True) is True  # ty: ignore[deprecated]

    backup["zones"][1]["name"] = "Other"
    with pytest.warns(DeprecationWarning, match=r"use \.restore_schedules\(\)"):
        assert await tcs.set_schedules(backup, match_by_name=True) is False  # ty: ignore[deprecated]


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
            with pytest.raises(
                InvalidSetModeError, match="until must be in the future"
            ):
                await zone.set_mode(
                    ZoneMode.TEMPORARY_OVERRIDE, temperature=20.0, until=until
                )
        else:
            await zone.set_mode(
                ZoneMode.TEMPORARY_OVERRIDE, temperature=20.0, until=until
            )

    assert put_requests.await_count == puts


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
