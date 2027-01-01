"""Test the times at which a v2 status/schedule was last fetched (or sent).

See also tests/internal/test_v2_status.py, for the tests that need private names.
"""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Final
from unittest.mock import AsyncMock, patch

import pytest

from evohomeasync2 import DayOfWeek, EvohomeClient, HotWater, exceptions as exc
from evohomeasync2.const import (
    SZ_DAILY_SCHEDULES,
    SZ_DAY_OF_WEEK,
    SZ_GATEWAYS,
    SZ_SWITCHPOINTS,
    SZ_TEMPERATURE_CONTROL_SYSTEMS,
    SZ_ZONES,
)
from tests.common import get_loc
from tests.fakes import FIXTURES_V2 as FIXTURES, auth_get

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2 import ControlSystem, Location, Zone
    from tests.managers import TokenManager


_AUTH_GET: Final = "evohomeasync2.auth.Auth.get"
_ERR_MSG: Final = "GET url: failed: ..."

_INTERVAL: Final = td(minutes=5)
_T0: Final = dt(2025, 1, 1, tzinfo=UTC)
_T1: Final = _T0 + _INTERVAL


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    # default has a DHW and 2+ zones, system_007 has 2+ locations
    name = (
        "system_007"
        if metafunc.function is test_status_of_another_location
        else "default"
    )

    folder = Path(FIXTURES) / name
    if not folder.is_dir():
        raise pytest.fail(f"Missing fixture folder: {folder}")

    metafunc.parametrize("fixture_folder", [folder], ids=[name])


@pytest.fixture(params=["zone", "dhw"])
def entity(
    request: pytest.FixtureRequest,
    tcs: ControlSystem,
) -> Zone | HotWater:
    """Return each type of entity that has a schedule."""

    if request.param == "zone":
        return tcs.zones[0]

    assert tcs.hotwater is not None  # the default/ fixture has a DHW
    return tcs.hotwater


# Location.status_last_fetched...


async def test_status(
    token_manager: TokenManager,
    fixture_folder: Path,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the time is None until the first fetch, and is advanced by each one."""

    freezer.move_to(_T0)

    with patch(_AUTH_GET, auth_get(fixture_folder)):
        ec2 = EvohomeClient(token_manager)
        await ec2.setup()  # gets the config, but not the status

        loc = get_loc(ec2)
        last_fetched = loc.status_last_fetched
        assert last_fetched is None

        await loc.get_status()
        last_fetched = loc.status_last_fetched
        assert last_fetched is not None
        assert last_fetched == _T0
        assert last_fetched.tzinfo is UTC

        freezer.tick(_INTERVAL)
        assert loc.status_last_fetched == _T0  # is not the current time

        await loc.get_status()
        assert loc.status_last_fetched == _T1


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (exc.ApiConnectionFailedError(_ERR_MSG), exc.ApiConnectionFailedError),
        (
            exc.ApiCallFailedError(_ERR_MSG, status=HTTPStatus.UNAUTHORIZED),
            exc.StaleConfigError,  # the location itself is inaccessible
        ),
        (exc.BadApiResponseError(_ERR_MSG), exc.InvalidGetStatusError),
    ],
    ids=["no_response", "inaccessible", "invalid"],
)
async def test_status_if_get_fails(
    loc: Location,
    freezer: FrozenDateTimeFactory,
    error: exc.EvohomeError,
    expected: type[exc.EvohomeError],
) -> None:
    """Test the time is unchanged if the GET, or the validation of its JSON, fails."""

    freezer.move_to(_T0)
    await loc.get_status()

    freezer.tick(_INTERVAL)
    with (
        patch(_AUTH_GET, AsyncMock(side_effect=error)),
        pytest.raises(expected),
    ):
        await loc.get_status()

    assert loc.status_last_fetched == _T0


@pytest.mark.parametrize("raise_on_stale_config", [False, True])
async def test_status_if_zone_missing(
    loc: Location,
    zone: Zone,
    freezer: FrozenDateTimeFactory,
    *,
    raise_on_stale_config: bool,
) -> None:
    """Test the time is advanced even if a zone is missing (so keeps its old status)."""

    freezer.move_to(_T0)
    status = deepcopy(await loc.get_status())
    zone_status = zone.status

    tcs_status = status[SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0]
    del tcs_status[SZ_ZONES][0]

    freezer.tick(_INTERVAL)
    with patch(_AUTH_GET, AsyncMock(return_value=status)):
        if raise_on_stale_config:
            with pytest.raises(exc.StaleConfigError, match=zone.id):
                await loc.get_status(raise_on_stale_config=True)
        else:
            await loc.get_status()

    assert loc.status_last_fetched == _T1
    assert zone.status is zone_status


async def test_status_of_another_location(
    ec2: EvohomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling one location does not change the time of another."""

    polled, other, *_ = ec2.locations

    freezer.move_to(_T0)
    await polled.get_status()
    await other.get_status()

    freezer.tick(_INTERVAL)
    await polled.get_status()

    assert polled.status_last_fetched == _T1
    assert other.status_last_fetched == _T0


# Zone/HotWater.schedule_last_rcvd...


async def test_schedule(
    tcs: ControlSystem,
    entity: Zone | HotWater,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the time is None until the first fetch, and is advanced by each one.

    It is changed only for the entity whose schedule was fetched.
    """

    assert tcs.hotwater is not None
    entities: list[Zone | HotWater] = [*tcs.zones, tcs.hotwater]
    others = [e for e in entities if e is not entity]

    last_fetched = entity.schedule_last_rcvd
    assert last_fetched is None  # only its status has been fetched

    freezer.move_to(_T0)
    await entity.get_schedule()
    last_fetched = entity.schedule_last_rcvd
    assert last_fetched is not None
    assert last_fetched == _T0
    assert last_fetched.tzinfo is UTC

    freezer.tick(_INTERVAL)
    await entity.get_schedule()
    assert entity.schedule_last_rcvd == _T1

    assert others
    assert all(e.schedule_last_rcvd is None for e in others)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (exc.ApiConnectionFailedError(_ERR_MSG), exc.ApiConnectionFailedError),
        (
            exc.ApiCallFailedError(_ERR_MSG, status=HTTPStatus.BAD_REQUEST),
            exc.InvalidGetScheduleError,
        ),
        (exc.BadApiResponseError(_ERR_MSG), exc.InvalidGetScheduleError),
        (
            {SZ_DAILY_SCHEDULES: [{SZ_DAY_OF_WEEK: "monday", SZ_SWITCHPOINTS: []}]},
            exc.InvalidGetScheduleError,
        ),
    ],
    ids=["no_response", "no_schedule", "invalid", "no_switchpoints"],
)
async def test_schedule_if_get_fails(
    entity: Zone | HotWater,
    freezer: FrozenDateTimeFactory,
    response: exc.EvohomeError | dict[str, object],
    expected: type[exc.EvohomeError],
) -> None:
    """Test the time is unchanged if the GET fails, or its schedule is invalid."""

    freezer.move_to(_T0)
    await entity.get_schedule()

    freezer.tick(_INTERVAL)
    with (
        patch(_AUTH_GET, AsyncMock(side_effect=[response])),
        pytest.raises(expected),
    ):
        await entity.get_schedule()

    assert entity.schedule_last_rcvd == _T0


async def test_schedule_if_empty(
    entity: Zone | HotWater,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the time is set even if the DHW/zone has no schedule."""

    freezer.move_to(_T0)
    with patch(_AUTH_GET, AsyncMock(return_value={SZ_DAILY_SCHEDULES: []})):
        assert await entity.get_schedule() == []

    assert entity.schedule_last_rcvd == _T0


@pytest.mark.usefixtures("put_requests")
async def test_schedule_if_set(
    entity: Zone | HotWater,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the time is unchanged by set_schedule(), whether or not it was fetched."""

    value = (
        {"dhw_state": "on"} if isinstance(entity, HotWater) else {"heat_setpoint": 20.0}
    )
    days = [
        {"day_of_week": d, "switchpoints": [value | {"time_of_day": "06:30:00"}]}
        for d in DayOfWeek
    ]

    await entity.set_schedule(json.dumps(days))
    assert entity.schedule == days
    assert entity.schedule_last_rcvd is None

    freezer.move_to(_T0)
    schedule = await entity.get_schedule()

    freezer.tick(_INTERVAL)
    await entity.set_schedule(json.dumps(schedule))
    assert entity.schedule_last_rcvd == _T0


# Zone/HotWater.schedule_last_sent...


async def test_schedule_last_sent(
    put_requests: AsyncMock,
    entity: Zone | HotWater,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the time is None until the first set_schedule(), and only that changes it."""

    freezer.move_to(_T0)
    schedule = await entity.get_schedule()
    last_sent = entity.schedule_last_sent
    assert last_sent is None

    freezer.tick(_INTERVAL)
    await entity.set_schedule(json.dumps(schedule))
    put_requests.assert_awaited_once()

    last_sent = entity.schedule_last_sent
    assert last_sent is not None
    assert last_sent == _T1
    assert last_sent.tzinfo is UTC
    assert entity.schedule_last_rcvd == _T0

    freezer.tick(_INTERVAL)
    await entity.get_schedule()
    assert entity.schedule_last_sent == _T1
    assert entity.schedule_last_rcvd == _T1 + _INTERVAL


@pytest.mark.parametrize(
    "error",
    [
        exc.ApiConnectionFailedError(_ERR_MSG),
        exc.ApiCallFailedError(_ERR_MSG, status=HTTPStatus.BAD_GATEWAY),
        exc.CommTaskFailedError(_ERR_MSG),
    ],
    ids=["no_response", "bad_gateway", "not_a_comm_task"],
)
@pytest.mark.usefixtures("put_requests")
async def test_schedule_last_sent_if_put_fails(
    entity: Zone | HotWater,
    freezer: FrozenDateTimeFactory,
    error: exc.EvohomeError,
) -> None:
    """Test the time (and the schedule) is unchanged if the PUT fails."""

    freezer.move_to(_T0)
    schedule = await entity.get_schedule()
    await entity.set_schedule(json.dumps(schedule))

    freezer.tick(_INTERVAL)
    with (
        patch("evohomeasync2.CommTask.from_put", AsyncMock(side_effect=error)),
        pytest.raises(type(error)),
    ):
        await entity.set_schedule(json.dumps(schedule))

    assert entity.schedule == schedule
    assert entity.schedule_last_sent == _T0


async def test_schedule_last_sent_if_invalid(
    put_requests: AsyncMock,
    entity: Zone | HotWater,
) -> None:
    """Test the time is unchanged if the schedule is invalid, as it isn't sent."""

    with pytest.raises(exc.InvalidSetScheduleError):
        await entity.set_schedule([])

    put_requests.assert_not_awaited()
    assert entity.schedule_last_sent is None


async def test_schedule_last_fetched_is_deprecated(
    entity: Zone | HotWater,
) -> None:
    """Test the old name of schedule_last_rcvd."""

    await entity.get_schedule()
    assert entity.schedule_last_rcvd is not None

    with pytest.warns(DeprecationWarning, match=r"use \.schedule_last_rcvd"):
        last_fetched = entity.schedule_last_fetched  # ty: ignore[deprecated]

    assert last_fetched == entity.schedule_last_rcvd
