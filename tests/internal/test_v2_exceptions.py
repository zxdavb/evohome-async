"""Test the exceptions raised by the v2 client."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime as dt
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from _evohome import exceptions as _exc
from _evohome.exceptions import DEFAULT_RETRY_AFTER
from _evohome.helpers import Case, convert_keys_to_snake_case
from evohomeasync2 import ControlSystem, EvohomeClient, Zone, exceptions as exc
from evohomeasync2.const import (
    SZ_GATEWAYS,
    SZ_MIN_HEAT_SETPOINT,
    SZ_MODEL_TYPE,
    SZ_SETPOINT_CAPABILITIES,
    SZ_TEMPERATURE_CONTROL_SYSTEMS,
    SZ_ZONE_ID,
    SZ_ZONES,
    ZoneModelType,
)
from evohomeasync2.schemas.config import factory_zon_config
from tests.common import exceptions_constructed, get_zon
from tests.const import TEST_LOC_IDX
from tests.fakes import FIXTURES_V2 as FIXTURES

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory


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


async def test_schedule_not_fetched(
    zone: Zone,
) -> None:
    """Test the schedule attrs raise NotFetchedError until get_schedule() is called."""

    assert zone._schedule_last_fetched is None

    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = zone.schedule
    assert exc_info.value.reason is exc.ClientStateErrorReason.SCHEDULE_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = zone.this_switchpoint
    assert exc_info.value.reason is exc.ClientStateErrorReason.SCHEDULE_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = zone.next_switchpoint
    assert exc_info.value.reason is exc.ClientStateErrorReason.SCHEDULE_NOT_FETCHED


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        # the schedule failed validation, or there is no schedule
        (exc.BadApiResponseError(_ERR_MSG), exc.InvalidGetScheduleError),
        (
            exc.ApiCallFailedError(_ERR_MSG, status=HTTPStatus.BAD_REQUEST),
            exc.InvalidGetScheduleError,
        ),
        # all other failures are not about the schedule, and so are left as they are
        (
            exc.ApiCallFailedError(_ERR_MSG, status=HTTPStatus.INTERNAL_SERVER_ERROR),
            exc.ApiCallFailedError,
        ),
        (
            exc.BadUserCredentialsError(_ERR_MSG, status=HTTPStatus.BAD_REQUEST),
            exc.BadUserCredentialsError,
        ),
        (exc.AuthRateLimitExceededError(_ERR_MSG), exc.AuthRateLimitExceededError),
    ],
    ids=lambda v: v.__name__ if isinstance(v, type) else type(v).__name__,
)
async def test_get_schedule_failures(
    zone: Zone,
    error: exc.EvohomeError,
    expected: type[exc.EvohomeError],
) -> None:
    """Test get_schedule() raises InvalidGetScheduleError only for a bad schedule."""

    with (
        patch("evohomeasync2.auth.Auth.get", AsyncMock(side_effect=error)),
        pytest.raises(expected) as err,
    ):
        await zone.get_schedule()

    assert type(err.value) is expected
    assert zone._schedule_last_fetched is None


async def test_empty_schedule(
    zone: Zone,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an empty schedule is valid, and has no switchpoints."""

    freezer.move_to("2025-01-01T00:00:00+00:00")

    with patch(
        "evohomeasync2.auth.Auth.get", AsyncMock(return_value={"daily_schedules": []})
    ):
        assert await zone.get_schedule() == []

    assert zone._schedule_last_fetched == dt(2025, 1, 1, tzinfo=UTC)
    assert zone.schedule == []
    assert zone.this_switchpoint is None
    assert zone.next_switchpoint is None


async def test_invalid_schedule_not_stored(
    ec2: EvohomeClient,
) -> None:
    """Test a schedule whose switchpoints can't be found is not stored.

    A zone keeps its earlier schedule & switchpoints (if any), else it still has none.
    """

    fetched = get_zon(ec2)
    unfetched = get_zon(ec2, 1)  # its schedule will not have been fetched
    assert fetched is not None  # the default/ fixture has 2+ zones
    assert unfetched is not None

    schedule = await fetched.get_schedule()
    switchpoints = (fetched.this_switchpoint, fetched.next_switchpoint)
    last_fetched = fetched._schedule_last_fetched
    assert last_fetched is not None

    with (
        patch(
            "evohomeasync2.auth.Auth.get",
            AsyncMock(return_value={"daily_schedules": schedule}),
        ),
        patch.object(
            Zone,
            "_find_switchpoints",
            side_effect=exc.InvalidGetScheduleError("No switchpoints for next day"),
        ),
    ):
        for zone in (fetched, unfetched):
            with pytest.raises(exc.InvalidGetScheduleError):
                await zone.get_schedule()

    assert fetched.schedule == schedule
    assert (fetched.this_switchpoint, fetched.next_switchpoint) == switchpoints
    assert fetched._schedule_last_fetched == last_fetched

    assert unfetched._schedule_last_fetched is None
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = unfetched.schedule
    assert exc_info.value.reason is exc.ClientStateErrorReason.SCHEDULE_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = unfetched.this_switchpoint
    assert exc_info.value.reason is exc.ClientStateErrorReason.SCHEDULE_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = unfetched.next_switchpoint
    assert exc_info.value.reason is exc.ClientStateErrorReason.SCHEDULE_NOT_FETCHED


async def test_switchpoints_error_names_the_entity(
    zone: Zone,
) -> None:
    """Test an invalid schedule's error names its zone, whichever the path to it.

    The switchpoints are found by a module-level function (so its messages have no
    entity), via get_schedule() or the this/next_switchpoint properties.
    """

    with pytest.raises(exc.InvalidGetScheduleError) as exc_info:
        zone._find_switchpoints([], dt.now(tz=UTC))  # no daily schedules

    assert exc_info.value.message.startswith(f"{zone}: Schedule is invalid: ")
    assert exc_info.value.reason is exc.ResponseErrorReason.SCHEDULE_MISSING


async def test_ghost_zone(
    zone: Zone,
) -> None:
    """Test a zone without a (known) model type raises GhostZoneError."""

    config = zone._config.copy()
    config[SZ_MODEL_TYPE] = ZoneModelType.UNKNOWN

    with pytest.raises(exc.GhostZoneError) as exc_info:
        Zone(zone.tcs, config)

    assert exc_info.value.reason is exc.ResponseErrorReason.ZONE_MODEL_UNKNOWN


def test_ghost_zone_min_setpoint() -> None:
    """Test a ghost zone's config is valid, even with a min_heat_setpoint of 0 (#391).

    If it were not, none of the user's config would load.
    """

    file = Path(FIXTURES) / "hass_110065" / "user_locations.json"
    config = convert_keys_to_snake_case(json.loads(file.read_text()))

    ghost = config[0][SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0][SZ_ZONES][-1]
    ghost[SZ_SETPOINT_CAPABILITIES][SZ_MIN_HEAT_SETPOINT] = 0.0

    zone = factory_zon_config(Case.PYTHONIC)(ghost)
    assert zone[SZ_MODEL_TYPE] is ZoneModelType.UNKNOWN


async def test_ghost_zone_skipped(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """Test a TCS skips a ghost zone, and only that zone."""

    assert ec2._user_locs is not None  # mypy

    config = copy.deepcopy(
        ec2._user_locs[TEST_LOC_IDX][SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0]
    )
    ghost = config[SZ_ZONES][1]
    ghost[SZ_MODEL_TYPE] = ZoneModelType.UNKNOWN

    new_tcs = ControlSystem(tcs.gateway, config)

    assert [z.id for z in new_tcs.zones] == [
        z.id for z in tcs.zones if z.id != ghost[SZ_ZONE_ID]
    ]
    assert len(new_tcs.zones) == len(tcs.zones) - 1


async def test_ghost_zone_other_errors(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """Test a TCS skips only a GhostZoneError: any other InvalidGetConfigError is raised."""

    assert ec2._user_locs is not None  # mypy

    config = ec2._user_locs[TEST_LOC_IDX][SZ_GATEWAYS][0][
        SZ_TEMPERATURE_CONTROL_SYSTEMS
    ][0]
    error = exc.InvalidGetConfigError("Not a ghost zone")

    with (
        patch("evohomeasync2.control_system.Zone", side_effect=error),
        pytest.raises(exc.InvalidGetConfigError) as err,
    ):
        ControlSystem(tcs.gateway, config)

    assert err.value is error


def test_exceptions_are_exported() -> None:
    """Test every exception the client can raise is exported by its exceptions module.

    That is, any that its code (or the shared code) constructs, as the very same class,
    so a consumer can catch it as evohomeasync2.exceptions.<name>.
    """

    constructed = exceptions_constructed("_evohome", "evohomeasync2")
    assert "BadUserCredentialsError" in constructed  # i.e. the scan finds them

    assert not (missing := constructed - set(exc.__all__)), f"not exported: {missing}"
    for name in constructed:
        assert getattr(exc, name) is getattr(_exc, name)


def test_retry_after_of_api_call_failures() -> None:
    """Test every ApiCallFailedError has a retry_after: the one given, else a default.

    The default is None, other than for an AuthRateLimitExceededError (even if it is
    raised without a response, as HA's tests do).
    """

    retry_after = 120.0

    assert exc.ApiCallFailedError(_ERR_MSG).retry_after is None
    rejected = exc.ApiCallRejectedError(_ERR_MSG, retry_after=retry_after)
    assert rejected.retry_after == retry_after

    err = exc.ApiRateLimitExceededError(_ERR_MSG, retry_after=retry_after)
    assert err.retry_after == retry_after
    assert err.status == HTTPStatus.TOO_MANY_REQUESTS

    assert exc.ApiRateLimitExceededError(_ERR_MSG).retry_after is None

    assert exc.AuthRateLimitExceededError(_ERR_MSG).retry_after == DEFAULT_RETRY_AFTER
    err = exc.AuthRateLimitExceededError(_ERR_MSG, retry_after=retry_after)
    assert err.retry_after == retry_after
