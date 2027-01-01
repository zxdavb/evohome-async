"""Test the v2 GET and PUT of a zone's (or a DHW's) schedule.

  GET  /temperatureZone/{zon_id}/schedule
  PUT  /temperatureZone/{zon_id}/schedule
  GET  /domesticHotWater/{dhw_id}/schedule
  PUT  /domesticHotWater/{dhw_id}/schedule

A schedule is a week of days, each with its switchpoints, and is PUT in the same form
as it is got (the PUT is answered 201 with a comm task: see test_comm_task.py):
  {"dailySchedules": [
     {"dayOfWeek": "Monday",
      "switchpoints": [{"heatSetpoint": 19.0, "timeOfDay": "06:30:00"}, ...]},
     ...]}
A DHW's switchpoints have a dhwState ("On"/"Off"), not a heatSetpoint. The keys are
camelCase, the dayOfWeek is a name (not an ordinal), a heatSetpoint is a float, and a
timeOfDay is a str ("HH:MM:SS"). The client gets it with its keys (and enums)
snake_cased, and sends it back as the vendor's.

The vendor's errors:
- 400 ParameterIsMissing: a null body (with its parameterName, request)
- 400 DayOfWeekMissing: a body without its days, e.g. {}, or without all seven (so an
  evohome schedule can't be cleared by a PUT of no days; other systems are untested)
- 400 DuplicatedDayOfWeek: a body with a day of the week more than once
- 400 InvalidTemperatureZoneSwitchpointCount: a zone's day with fewer switchpoints than
  its minSwitchpointsPerDay (1), or more than its maxSwitchpointsPerDay (6)
- 400 InvalidDHWSwitchpointCount: a DHW's day with no switchpoints; but more than its
  maximum (6) are accepted: a 201 for 7, and for 10
- 400 ScheduleNotFound: a GET of a zone's schedule with an id that is the user's but not
  of a zone with a schedule (e.g. a TCS's id, or that of a zone that has none)
- 400 DHWNotFound: a GET of a DHW's schedule with an id of another type (e.g. a zone's)
- 401 Unauthorized: an id that is not the user's (a GET or a PUT)

Other limits are not checked by the vendor (observed 2026-12-30): a timeOfDay that is not
a multiple of the timingResolution (06:33:00), two switchpoints at the same time, and a
heatSetpoint above the maximum (99.0) are a 201. Switchpoints that are out of order are
also a 201, and a GET then returns them sorted.

A GET returns the new schedule as soon as it is PUT, while its comm task is still
Created. So it shows what the vendor's server was sent, not what the controller has.

Nor does a comm task that Succeeded show that the controller has it (observed 2026-12-30,
by looking at its screen). With the controller off, but its gateway on, a PUT is a 201 and
its task Succeeded, but the schedule is lost: the controller didn't have it once it was
back on, and wasn't sent it later. That was so both before the vendor knew (there was no
fault for the first 15 mins), and after (the TCS's TempControlSystemCommunicationLost).
With the controller on, it did get a schedule.

That was an older EvoTouch, with a separate gateway (an RFG100): others may differ.

The client raises an InvalidGetScheduleError for a 400 of the GET (its reason is
SCHEDULE_MISSING), and any other error as is.
"""

from __future__ import annotations

import json
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final

import probatio as vol
import pytest

from evohomeasync2 import (
    ApiCallFailedError,
    ApiCallRejectedError,
    DayOfWeek,
    DhwState,
    InvalidGetScheduleError,
    ResponseErrorReason,
)
from evohomeasync2.schemas.const import TccDayOfWeek, TccFailureCode
from tests.const import URL_BASE_V2
from tests.managers import HEADERS_AUTH_V2

from .vendor import (
    DHW_ID,
    DHW_SCHEDULE,
    NOT_THE_USERS_ID,
    USR_ACCOUNT,
    ZON_ID,
    ZON_SCHEDULE,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from evohomeasync2 import HotWater, Zone
    from evohomeasync2.schemas.account import TccFailureResponseT, TccTaskResponseT
    from evohomeasync2.schemas.schedule import TccZonDayOfWeekT
    from tests.aioresponses import AioResponses


TASK: Final[TccTaskResponseT] = {"id": "1668279943"}

_SWITCHPOINT: Final = {"heatSetpoint": 20.0, "timeOfDay": "06:30:00"}

URL_ZON_SCHEDULE: Final = f"{URL_BASE_V2}/temperatureZone/{ZON_ID}/schedule"
URL_DHW_SCHEDULE: Final = f"{URL_BASE_V2}/domesticHotWater/{DHW_ID}/schedule"


async def test_zone_get_schedule(
    zone: Zone,
    mock: AioResponses,
) -> None:
    """A zone's schedule is a 200; the client snake_cases its keys and enums."""

    mock.get(URL_ZON_SCHEDULE, payload=ZON_SCHEDULE)

    schedule = await zone.get_schedule()

    mock.assert_called_once_with(
        URL_ZON_SCHEDULE, HTTPMethod.GET, headers=HEADERS_AUTH_V2, json=None
    )

    assert [d["day_of_week"] for d in schedule] == list(DayOfWeek)  # Monday first
    assert schedule[0]["switchpoints"][0] == {
        "heat_setpoint": 19.0,
        "time_of_day": "06:30:00",
    }


async def test_dhw_get_schedule(
    dhw: HotWater,
    mock: AioResponses,
) -> None:
    """A DHW's schedule is a 200; its switchpoints have a dhwState."""

    mock.get(URL_DHW_SCHEDULE, payload=DHW_SCHEDULE)

    schedule = await dhw.get_schedule()

    mock.assert_called_once_with(
        URL_DHW_SCHEDULE, HTTPMethod.GET, headers=HEADERS_AUTH_V2, json=None
    )

    assert [d["day_of_week"] for d in schedule] == list(DayOfWeek)
    assert schedule[0]["switchpoints"][0] == {
        "dhw_state": DhwState.ON,
        "time_of_day": "06:30:00",
    }


async def test_zone_set_schedule(
    zone: Zone,
    mock: AioResponses,
) -> None:
    """A zone's schedule is PUT as it was got (the vendor's form), and is a 201."""

    mock.get(URL_ZON_SCHEDULE, payload=ZON_SCHEDULE)
    mock.put(URL_ZON_SCHEDULE, status=HTTPStatus.CREATED, payload=TASK)

    task = await zone.set_schedule(await zone.get_schedule())

    mock.assert_called_with(
        URL_ZON_SCHEDULE, HTTPMethod.PUT, headers=HEADERS_AUTH_V2, json=ZON_SCHEDULE
    )
    assert task.id == TASK["id"]


async def test_dhw_set_schedule(
    dhw: HotWater,
    mock: AioResponses,
) -> None:
    """A DHW's schedule is PUT as it was got (the vendor's form), and is a 201."""

    mock.get(URL_DHW_SCHEDULE, payload=DHW_SCHEDULE)
    mock.put(URL_DHW_SCHEDULE, status=HTTPStatus.CREATED, payload=TASK)

    task = await dhw.set_schedule(await dhw.get_schedule())

    mock.assert_called_with(
        URL_DHW_SCHEDULE, HTTPMethod.PUT, headers=HEADERS_AUTH_V2, json=DHW_SCHEDULE
    )
    assert task.id == TASK["id"]


@pytest.mark.parametrize("num_days", [0, 6])
async def test_schedule_days_missing(
    zone: Zone,
    dhw: HotWater,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    num_days: int,
) -> None:
    """A schedule without all its days can be got, but there's a warning if it is set.

    It is PUT regardless, and is then for the vendor to reject (DayOfWeekMissing).
    """

    body: list[TccFailureResponseT] = [
        {"code": TccFailureCode.DAY_OF_WEEK_MISSING, "message": "Day is missing."}
    ]

    async def check(child: Zone | HotWater, url: str, days: Sequence[object]) -> None:
        mock.get(url, payload={"dailySchedules": days[:num_days]})
        mock.put(url, status=HTTPStatus.BAD_REQUEST, payload=body)

        caplog.clear()
        assert len(await child.get_schedule()) == num_days
        assert "failed validation" not in caplog.text

        with pytest.raises(ApiCallRejectedError):  # so, it was sent
            await child.set_schedule(json.dumps(child.schedule))

        assert "payload failed validation" in caplog.text

    await check(zone, URL_ZON_SCHEDULE, ZON_SCHEDULE["dailySchedules"])
    await check(dhw, URL_DHW_SCHEDULE, DHW_SCHEDULE["dailySchedules"])


@pytest.mark.parametrize(
    ("switchpoints", "where"),
    [
        pytest.param([], "switchpoints", id="too_few"),  # the minimum is 1
        pytest.param(
            [{"heatSetpoint": 20.0, "timeOfDay": f"{h:02}:00:00"} for h in range(7)],
            "switchpoints",  # the maximum is 6
            id="too_many",
        ),
        pytest.param(
            [{"heatSetpoint": 4.5, "timeOfDay": "06:30:00"}],
            "heat_setpoint",  # the minimum is 5.0 (but for some other zones, is 4.5)
            id="too_cold",
        ),
    ],
)
async def test_zone_schedule_limits(
    zone: Zone,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    switchpoints: list[object],
    where: str,
) -> None:
    """A schedule beyond the zone's limits can be got, but there's a warning if set."""

    days = [
        {"dayOfWeek": day, "switchpoints": switchpoints if i == 0 else [_SWITCHPOINT]}
        for i, day in enumerate(TccDayOfWeek)
    ]
    mock.get(URL_ZON_SCHEDULE, payload={"dailySchedules": days})
    mock.put(URL_ZON_SCHEDULE, status=HTTPStatus.CREATED, payload=TASK)

    schedule = await zone.get_schedule()
    assert "failed validation" not in caplog.text

    with pytest.raises(vol.Invalid, match=where):
        zone.SCH_SCHEDULE({"daily_schedules": schedule})

    await zone.set_schedule(schedule)
    assert "payload failed validation" in caplog.text


@pytest.mark.parametrize("num_switchpoints", [0, 7])  # the limits are 1-6
async def test_dhw_schedule_limits(
    dhw: HotWater,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    num_switchpoints: int,
) -> None:
    """A schedule beyond the DHW's limits can be got, but there's a warning if set."""

    switchpoints = [{"dhwState": "On", "timeOfDay": f"{h:02}:00:00"} for h in range(7)]
    days = [
        {
            "dayOfWeek": day,
            "switchpoints": switchpoints[: num_switchpoints if i == 0 else 1],
        }
        for i, day in enumerate(TccDayOfWeek)
    ]
    mock.get(URL_DHW_SCHEDULE, payload={"dailySchedules": days})
    mock.put(URL_DHW_SCHEDULE, status=HTTPStatus.CREATED, payload=TASK)

    schedule = await dhw.get_schedule()
    assert "failed validation" not in caplog.text

    with pytest.raises(vol.Invalid, match="switchpoints"):
        dhw.SCH_SCHEDULE({"daily_schedules": schedule})

    await dhw.set_schedule(schedule)
    assert "payload failed validation" in caplog.text


async def test_zone_get_schedule_not_found(
    zone: Zone,
    mock: AioResponses,
) -> None:
    """A zone without a schedule is a 400 (ScheduleNotFound).

    For example, a ghost zone (one that is in the config, but not in the controller),
    or the id of a TCS as a zone's. The client raises an InvalidGetScheduleError.
    """

    body: list[TccFailureResponseT] = [
        {"code": TccFailureCode.SCHEDULE_NOT_FOUND, "message": "Schedule not found."}
    ]
    mock.get(URL_ZON_SCHEDULE, status=HTTPStatus.BAD_REQUEST, payload=body)

    with pytest.raises(InvalidGetScheduleError) as err:
        await zone.get_schedule()

    assert err.value.reason is ResponseErrorReason.SCHEDULE_MISSING
    assert isinstance(err.value.__cause__, ApiCallRejectedError)
    assert err.value.__cause__.details == {"code": TccFailureCode.SCHEDULE_NOT_FOUND}


async def test_dhw_get_schedule_not_found(
    dhw: HotWater,
    mock: AioResponses,
) -> None:
    """A DHW's schedule, of an id that is not a DHW's, is a 400 (DHWNotFound)."""

    body: list[TccFailureResponseT] = [
        {
            "code": TccFailureCode.DHW_NOT_FOUND,
            "message": f"Domestic Hot Water {DHW_ID} not found.",
        }
    ]
    mock.get(URL_DHW_SCHEDULE, status=HTTPStatus.BAD_REQUEST, payload=body)

    with pytest.raises(InvalidGetScheduleError) as err:
        await dhw.get_schedule()

    assert err.value.reason is ResponseErrorReason.SCHEDULE_MISSING


async def test_get_schedule_not_the_users(
    zone: Zone,
    mock: AioResponses,
) -> None:
    """An id that is not the user's is a 401: it is raised as is.

    So the client probes userAccount, to tell it from a 401 of the access token.
    """

    url = f"temperatureZone/{NOT_THE_USERS_ID}/schedule"
    body: list[TccFailureResponseT] = [
        {
            "code": TccFailureCode.UNAUTHORIZED,
            "message": "You are not allowed to perform this action.",
        }
    ]
    mock.get(f"{URL_BASE_V2}/{url}", status=HTTPStatus.UNAUTHORIZED, payload=body)
    mock.put(f"{URL_BASE_V2}/{url}", status=HTTPStatus.UNAUTHORIZED, payload=body)
    mock.get(f"{URL_BASE_V2}/userAccount", payload=USR_ACCOUNT)  # the client's probe
    mock.get(f"{URL_BASE_V2}/userAccount", payload=USR_ACCOUNT)  # and for the PUT

    with pytest.raises(ApiCallFailedError) as err:
        await zone._auth.get(url, schema=zone._SCH_GET_SCHEDULE)

    assert err.value.status == HTTPStatus.UNAUTHORIZED

    with pytest.raises(ApiCallFailedError) as err:  # a PUT too
        await zone._auth.put(url, ZON_SCHEDULE)

    assert err.value.status == HTTPStatus.UNAUTHORIZED


_NO_SWITCHPOINTS: Final[TccZonDayOfWeekT] = {
    "dayOfWeek": TccDayOfWeek.MONDAY,
    "switchpoints": [],
}


@pytest.mark.parametrize(
    ("schedule", "code", "message"),
    [
        pytest.param(
            {},
            TccFailureCode.DAY_OF_WEEK_MISSING,
            "One or more days missing.",
            id="without_days",
        ),
        pytest.param(
            {"dailySchedules": []},
            TccFailureCode.DAY_OF_WEEK_MISSING,
            "One or more days missing.",
            id="no_days",
        ),
        pytest.param(
            {"dailySchedules": ZON_SCHEDULE["dailySchedules"][:6]},
            TccFailureCode.DAY_OF_WEEK_MISSING,
            "One or more days missing.",
            id="six_days",
        ),
        pytest.param(
            {
                "dailySchedules": [
                    *ZON_SCHEDULE["dailySchedules"],
                    ZON_SCHEDULE["dailySchedules"][0],
                ]
            },
            TccFailureCode.DUPLICATED_DAY_OF_WEEK,
            "One Day of week is used more than once.",
            id="repeated_day",
        ),
        pytest.param(
            {
                "dailySchedules": [
                    _NO_SWITCHPOINTS,
                    *ZON_SCHEDULE["dailySchedules"][1:],
                ]
            },
            TccFailureCode.INVALID_TEMPERATURE_ZONE_SWITCHPOINT_COUNT,
            "Invalid Switchpoint count for Temperature Zone.",
            id="no_switchpoints",
        ),
    ],
)
async def test_put_schedule_invalid(
    zone: Zone,
    mock: AioResponses,
    schedule: dict[str, object],
    code: TccFailureCode,
    message: str,
) -> None:
    """A schedule without each day once, or without a day's switchpoints, is a 400."""

    body: list[TccFailureResponseT] = [{"code": code, "message": message}]
    mock.put(URL_ZON_SCHEDULE, status=HTTPStatus.BAD_REQUEST, payload=body)

    with pytest.raises(ApiCallRejectedError) as err:
        await zone._auth.put(f"temperatureZone/{ZON_ID}/schedule", schedule)

    mock.assert_called_once_with(
        URL_ZON_SCHEDULE, HTTPMethod.PUT, headers=HEADERS_AUTH_V2, json=schedule
    )
    assert err.value.details == {"code": code}


async def test_put_schedule_null(
    zone: Zone,
    mock: AioResponses,
) -> None:
    """A null body is a 400 (ParameterIsMissing, with its parameterName: request)."""

    body: list[TccFailureResponseT] = [
        {
            "code": "ParameterIsMissing",
            "parameterName": "request",
            "message": "Parameter is missing.",
        }
    ]
    mock.put(URL_ZON_SCHEDULE, status=HTTPStatus.BAD_REQUEST, payload=body)

    with pytest.raises(ApiCallRejectedError) as err:
        await zone._auth.request(HTTPMethod.PUT, f"temperatureZone/{ZON_ID}/schedule")

    mock.assert_called_once_with(
        URL_ZON_SCHEDULE, HTTPMethod.PUT, headers=HEADERS_AUTH_V2, json=None
    )
    assert err.value.details == {"code": TccFailureCode.PARAMETER_IS_MISSING}
