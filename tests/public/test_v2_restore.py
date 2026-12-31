"""Test restoring the schedules of a TCS, when it doesn't all go to plan."""

from __future__ import annotations

import logging
from datetime import UTC, datetime as dt
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest

from evohomeasync2 import (
    ApiCallFailedError,
    ApiCallRejectedError,
    ApiConnectionFailedError,
    ApiRateLimitExceededError,
    AuthenticationFailedError,
    CommTask,
    CommTaskFailedError,
    ControlSystem,
    EvohomeError,
    Gateway,
    InvalidGetStatusError,
    InvalidSetScheduleError,
    RequestErrorReason,
    SchedulesNotRestoredError,
)
from evohomeasync2.const import FaultType
from tests.fakes import FIXTURES_V2, PUT_RESPONSE_V2

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from evohomeasync2 import HotWater, Location, Zone


@pytest.fixture
def fixture_folder() -> Path:
    """Return the folder of a system that has a DHW."""
    folder: Path = FIXTURES_V2 / "default"
    return folder


@pytest.fixture
async def backup(tcs: ControlSystem) -> Any:
    """Return a backup of the TCS's schedules (is Any, as some tests spoil it)."""
    return await tcs.get_schedules()


def _ids(tcs: ControlSystem) -> list[str]:
    """Return the ids of the zones, then the DHW: the order they are restored in."""
    assert tcs.hotwater is not None
    return [*(z.id for z in tcs.zones), tcs.hotwater.id]


# Test the checks that are made before anything is restored...


def _unknown_zone(backup: Any) -> None:
    backup["zones"][-1].update(zone_id="1234567", name="Nowhere")


def _repeat_zone(backup: Any) -> None:
    backup["zones"].append(backup["zones"][0])


def _unknown_dhw(backup: Any) -> None:
    backup["dhw"]["dhw_id"] = "1234567"


@pytest.mark.parametrize(
    ("spoil", "match_by_name", "message"),
    [
        (_unknown_zone, False, "zone_id='1234567' is unknown"),
        (_unknown_zone, True, "name='Nowhere' is unknown"),
        (_repeat_zone, False, "is in the backup 2 times"),
        (_repeat_zone, True, "is in the backup 2 times"),
        (_unknown_dhw, False, "dhw_id='1234567' is unknown"),
    ],
    ids=["zone_id", "zone_name", "repeated_id", "repeated_name", "dhw_id"],
)
async def test_unmatched(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
    spoil: Callable[[Any], None],
    message: str,
    *,
    match_by_name: bool,
) -> None:
    """If any schedule has no match, none are restored."""

    spoil(backup)

    with pytest.raises(InvalidSetScheduleError, match=message) as exc_info:
        await tcs.set_schedules(backup, match_by_name=match_by_name)

    put_requests.assert_not_awaited()
    assert exc_info.value.reason is RequestErrorReason.SCHEDULE_UNMATCHED


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
async def test_empty_backup(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    *,
    match_by_name: bool,
) -> None:
    """A backup without any schedules is an error, rather than nothing to do."""

    with pytest.raises(InvalidSetScheduleError, match="none to restore") as exc_info:
        await tcs.set_schedules({"zones": []}, match_by_name=match_by_name)

    put_requests.assert_not_awaited()
    assert exc_info.value.reason is RequestErrorReason.SCHEDULE_INVALID


async def test_dhw_only(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
) -> None:
    """A backup of only the DHW isn't empty."""

    await tcs.set_schedules({"zones": [], "dhw": backup["dhw"]})

    put_requests.assert_awaited_once()


async def test_unmatched_ambiguous(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
) -> None:
    """A schedule can't be matched by name if two of the zones have that name."""

    name = tcs.zones[0].name
    backup["zones"] = backup["zones"][:1]

    with (
        patch.object(type(tcs.zones[1]), "name", name),
        pytest.raises(InvalidSetScheduleError, match=r"is of \d+ zones"),
    ):
        await tcs.set_schedules(backup, match_by_name=True)

    put_requests.assert_not_awaited()


async def test_unmatched_no_dhw(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
) -> None:
    """The schedule of a DHW can't be restored to a TCS without one."""

    tcs.hotwater = None

    with pytest.raises(InvalidSetScheduleError, match="this TCS has no DHW"):
        await tcs.set_schedules(backup, match_by_name=True)

    put_requests.assert_not_awaited()


@pytest.mark.usefixtures("put_requests")
async def test_renamed_zone(
    tcs: ControlSystem,
    zone: Zone,
    backup: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If matched by id, a zone that has been renamed is restored, with a warning."""

    backup["zones"][0]["name"] = "Old Name"

    await tcs.set_schedules(backup)

    assert (
        f"{zone}: '{zone.name}' has another name in the backup: 'Old Name'"
        in caplog.text
    )


@pytest.mark.usefixtures("put_requests")
@pytest.mark.parametrize(
    ("match_by_name", "zone_how", "dhw_how"),
    [
        (False, "matched by ID", "matched by ID"),
        (True, "matched by name", "matched as the DHW"),
    ],
    ids=["by_id", "by_name"],
)
async def test_logs_how_matched(
    caplog: pytest.LogCaptureFixture,
    tcs: ControlSystem,
    backup: Any,
    zone_how: str,
    dhw_how: str,
    *,
    match_by_name: bool,
) -> None:
    """The log says how each schedule was matched to its zone/DHW."""

    zone, dhw = tcs.zones[0], tcs.hotwater
    assert dhw is not None
    backup["zones"] = backup["zones"][:1]

    with caplog.at_level(logging.INFO):
        await tcs.set_schedules(backup, match_by_name=match_by_name)

    assert (
        f"{zone}: Restored the schedule to '{zone.name}' (1 of 2, {zone_how})"
        in caplog.messages
    )
    assert (
        f"{dhw}: Restored the schedule to '{dhw.name}' (2 of 2, {dhw_how})"
        in caplog.messages
    )


@pytest.mark.usefixtures("put_requests")
async def test_match_by_latest_name(
    tcs: ControlSystem,
    zone: Zone,
    backup: Any,
) -> None:
    """A zone is matched by its name as of now, not as of an earlier status."""

    zone.status["name"] = "Old Name"

    await tcs.set_schedules(backup, match_by_name=True)

    assert zone.name == backup["zones"][0]["name"]


@pytest.mark.parametrize("count", [0, 7])
async def test_beyond_limits(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    dhw: HotWater,
    backup: Any,
    count: int,
) -> None:
    """If any day has too few/many switchpoints, none are restored."""

    day = backup["dhw"]["daily_schedules"][0]
    day["switchpoints"] = [
        {"dhw_state": "On", "time_of_day": f"{h:02}:00:00"} for h in range(count)
    ]

    with pytest.raises(InvalidSetScheduleError) as exc_info:
        await tcs.set_schedules(backup)

    put_requests.assert_not_awaited()
    assert f"{dhw.id} ({dhw.name}) has {count} switchpoints on monday" in str(
        exc_info.value
    )
    assert exc_info.value.reason is RequestErrorReason.SCHEDULE_INVALID


@pytest.mark.usefixtures("put_requests")
async def test_off_resolution(
    tcs: ControlSystem,
    backup: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Times that aren't a multiple of the resolution are restored, with one warning."""

    days = [d for sch in backup["zones"][:2] for d in sch["daily_schedules"]]
    for day in days:
        day["switchpoints"][0]["time_of_day"] = "00:03:00"

    await tcs.set_schedules(backup)

    warnings = [r.message for r in caplog.records if "timing resolution" in r.message]
    assert len(warnings) == 1
    assert warnings[0].count("00:03:00") == len(backup["zones"][:2])


async def test_resolution_is_of_the_zone(
    tcs: ControlSystem,
    zone: Zone,
    backup: Any,
    put_requests: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The resolution is that of the zone, rather than always being 10 minutes."""

    backup["zones"][0]["daily_schedules"][0]["switchpoints"][0]["time_of_day"] = (
        "00:05:00"
    )
    assert zone.schedule_capabilities is not None
    zone.schedule_capabilities["timing_resolution"] = "00:05:00"

    await tcs.set_schedules(backup)

    put_requests.assert_awaited()
    assert "timing resolution" not in caplog.text


@pytest.mark.usefixtures("put_requests")
async def test_unexpected_temperatures(
    tcs: ControlSystem,
    backup: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Temperatures outside the expected range are restored, with one warning."""

    for sch, setpoint in zip(backup["zones"][:2], (4.0, 36.0), strict=True):
        sch["daily_schedules"][0]["switchpoints"][0]["heat_setpoint"] = setpoint

    await tcs.set_schedules(backup)

    for zone, setpoint in zip(tcs.zones[:2], (4.0, 36.0), strict=True):
        assert zone.schedule[0]["switchpoints"][0]["heat_setpoint"] == setpoint

    warnings = [r.message for r in caplog.records if "temperatures" in r.message]
    assert len(warnings) == 1
    assert ": 4.0;" in warnings[0]
    assert ": 36.0" in warnings[0]


async def test_not_whole_minutes(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
) -> None:
    """If any time is not a whole minute, none are restored."""

    day = backup["zones"][0]["daily_schedules"][0]
    day["switchpoints"][0]["time_of_day"] = "00:10:30"

    with pytest.raises(InvalidSetScheduleError, match="time_of_day"):
        await tcs.set_schedules(backup)

    put_requests.assert_not_awaited()


# Test the restore itself...


async def test_one_at_a_time(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
) -> None:
    """Each schedule is sent only once the comm task of the one before has ended."""

    puts_so_far: list[int] = []

    async def wait(*_: object, **__: object) -> None:
        puts_so_far.append(put_requests.await_count)

    with patch.object(CommTask, "wait", wait):
        await tcs.set_schedules(backup)

    assert puts_so_far == list(range(1, len(_ids(tcs)) + 1))


@pytest.mark.usefixtures("put_requests")
@pytest.mark.parametrize(
    ("error", "is_failed"),
    [
        (CommTaskFailedError("has failed"), True),
        (ApiCallFailedError("", status=HTTPStatus.BAD_GATEWAY), False),
    ],
    ids=["failed", "bad_gateway"],
)
async def test_comm_task_error(
    tcs: ControlSystem,
    backup: Any,
    error: Exception,
    *,
    is_failed: bool,
) -> None:
    """If a comm task doesn't succeed, the others are still restored."""

    ids = _ids(tcs)
    waits = [None, error, *[None] * (len(ids) - 2)]

    with (
        patch.object(CommTask, "wait", side_effect=waits) as mock,
        pytest.raises(SchedulesNotRestoredError, match=ids[1]) as exc_info,
    ):
        await tcs.set_schedules(backup)

    assert mock.await_count == len(ids)

    err = exc_info.value
    assert err.failed == ({ids[1]: error} if is_failed else {})
    assert err.unconfirmed == (() if is_failed else (ids[1],))
    assert err.not_attempted == ()


@pytest.mark.usefixtures("put_requests")
async def test_failed_is_refreshed(
    tcs: ControlSystem,
    zone: Zone,
    backup: Any,
) -> None:
    """If a comm task fails, the zone's schedule isn't left as the one in the backup."""

    original = zone.schedule
    del backup["dhw"]
    backup["zones"] = [backup["zones"][0] | {"daily_schedules": []}]

    with (
        patch.object(CommTask, "wait", side_effect=CommTaskFailedError("")),
        pytest.raises(SchedulesNotRestoredError),
    ):
        await tcs.set_schedules(backup)

    assert original
    assert zone.schedule == original


@pytest.mark.parametrize(
    ("error", "is_failed"),
    [
        (ApiCallRejectedError("", status=HTTPStatus.BAD_REQUEST), True),
        (ApiCallFailedError("", status=HTTPStatus.UNAUTHORIZED), True),
        (ApiCallFailedError("", status=HTTPStatus.BAD_GATEWAY), False),
    ],
    ids=["bad_request", "unauthorized", "bad_gateway"],
)
async def test_put_error(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
    error: ApiCallFailedError,
    *,
    is_failed: bool,
) -> None:
    """If a PUT fails because of its zone, the others are still restored."""

    ids = _ids(tcs)
    put_requests.side_effect = [error, *[PUT_RESPONSE_V2] * (len(ids) - 1)]

    with pytest.raises(SchedulesNotRestoredError) as exc_info:
        await tcs.set_schedules(backup)

    assert put_requests.await_count == len(ids)

    err = exc_info.value
    assert err.failed == ({ids[0]: error} if is_failed else {})
    assert err.unconfirmed == (() if is_failed else (ids[0],))


@pytest.mark.parametrize(
    ("error", "is_failed"),
    [
        (ApiConnectionFailedError(""), False),  # the vendor may have had the PUT
        (ApiRateLimitExceededError(""), True),
        (AuthenticationFailedError(""), True),
    ],
    ids=["connection", "rate_limit", "authentication"],
)
async def test_stops_if_error_would_recur(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
    error: EvohomeError,
    *,
    is_failed: bool,
) -> None:
    """An error that isn't because of the zone stops the restore."""

    ids = _ids(tcs)
    put_requests.side_effect = [PUT_RESPONSE_V2, error]

    with pytest.raises(SchedulesNotRestoredError) as exc_info:
        await tcs.set_schedules(backup)

    err = exc_info.value
    assert err.failed == ({ids[1]: error} if is_failed else {})
    assert err.unconfirmed == (() if is_failed else (ids[1],))
    assert err.not_attempted == tuple(ids[2:])
    assert err.__cause__ is error


async def test_stops_if_no_result(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
) -> None:
    """If a comm task takes too long, the others aren't sent (they'd be queued)."""

    ids = _ids(tcs)

    with (
        patch.object(CommTask, "wait", side_effect=[None, TimeoutError()]),
        pytest.raises(SchedulesNotRestoredError) as exc_info,
    ):
        await tcs.set_schedules(backup)

    assert put_requests.await_count == len(ids[:2])

    err = exc_info.value
    assert err.failed == {}
    assert err.unconfirmed == (ids[1],)
    assert err.not_attempted == tuple(ids[2:])
    assert isinstance(err.__cause__, TimeoutError)


# Test when the controller is out of reach (e.g. it is off)...


@pytest.fixture(params=[FaultType.GWY_X_CL, FaultType.TCS_X_CL])
def fault_type(request: pytest.FixtureRequest) -> Generator[FaultType]:
    """Have the vendor report that the gateway, or the controller, is lost."""

    fault = {"fault_type": request.param, "since": dt(2026, 1, 1, tzinfo=UTC)}
    entity = Gateway if request.param is FaultType.GWY_X_CL else ControlSystem

    with patch.object(entity, "active_faults", (fault,)):
        yield request.param


async def test_comms_lost(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: Any,
    caplog: pytest.LogCaptureFixture,
    fault_type: FaultType,
) -> None:
    """If the controller is out of reach, all are sent, but none are confirmed."""

    with pytest.raises(SchedulesNotRestoredError, match=fault_type) as exc_info:
        await tcs.set_schedules(backup)

    ids = _ids(tcs)
    assert put_requests.await_count == len(ids)
    assert exc_info.value.unconfirmed == tuple(ids)
    assert not exc_info.value.failed
    assert "the restored schedules may be lost" in caplog.text


async def test_comms_lost_backup(
    tcs: ControlSystem,
    caplog: pytest.LogCaptureFixture,
    fault_type: FaultType,
) -> None:
    """A backup warns if the controller is out of reach."""

    await tcs.get_schedules()

    assert fault_type in caplog.text
    assert "the vendor's schedules may be out of date" in caplog.text


async def test_status_error(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    loc: Location,
    backup: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An invalid status (so no check for faults) doesn't prevent a restore."""

    with patch.object(loc, "get_status", side_effect=InvalidGetStatusError("")):
        await tcs.set_schedules(backup)

    assert put_requests.await_count == len(_ids(tcs))
    assert "Unable to check for faults" in caplog.text


async def test_no_connection(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    loc: Location,
    backup: Any,
) -> None:
    """If the status can't be fetched as there is no connection, nothing is sent."""

    with (
        patch.object(loc, "get_status", side_effect=ApiConnectionFailedError("")),
        pytest.raises(ApiConnectionFailedError),
    ):
        await tcs.set_schedules(backup)

    put_requests.assert_not_awaited()
