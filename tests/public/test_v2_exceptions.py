"""Test the exceptions raised by the v2 client."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from evohomeasync2 import EvohomeClient, exceptions as exc
from evohomeasync2.const import SZ_USER_ID
from tests.common import get_dhw, get_loc, get_tcs, get_zon
from tests.fakes import FIXTURES_V2 as FIXTURES, auth_get

if TYPE_CHECKING:
    from tests.managers import TokenManager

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


async def test_config_not_fetched(
    token_manager: TokenManager,
) -> None:
    """Test the config attrs raise NotFetchedError until update() is called."""

    ec2 = EvohomeClient(token_manager)

    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = ec2.tzinfo
    assert exc_info.value.reason is exc.ClientStateErrorReason.CONFIG_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = ec2.user_account
    assert exc_info.value.reason is exc.ClientStateErrorReason.CONFIG_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = ec2.user_id
    assert exc_info.value.reason is exc.ClientStateErrorReason.CONFIG_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = ec2.locations
    assert exc_info.value.reason is exc.ClientStateErrorReason.CONFIG_NOT_FETCHED
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = ec2.location_by_id
    assert exc_info.value.reason is exc.ClientStateErrorReason.CONFIG_NOT_FETCHED


async def test_status_not_fetched(
    token_manager: TokenManager,
    fixture_folder: Path,
) -> None:
    """Test the status attrs raise NotFetchedError until the status is fetched."""

    ec2 = EvohomeClient(token_manager)

    with patch("evohomeasync2.auth.Auth.get", auth_get(fixture_folder)):
        await ec2.setup()  # i.e. the config only

    # not the tcs/zone/dhw fixtures: they come from the ec2 fixture, which has fetched the
    # status (so nothing would raise), whereas this client has fetched only the config
    tcs = get_tcs(ec2)

    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = tcs.status
    assert exc_info.value.reason is exc.ClientStateErrorReason.STATUS_NOT_FETCHED
    zone = get_zon(ec2)
    assert zone is not None  # the default/ fixture has zones
    with pytest.raises(exc.NotFetchedError) as exc_info:
        _ = zone.status
    assert exc_info.value.reason is exc.ClientStateErrorReason.STATUS_NOT_FETCHED
    if dhw := get_dhw(ec2):  # not the dhw fixture (see above)
        with pytest.raises(exc.NotFetchedError) as exc_info:
            _ = dhw.status
        assert exc_info.value.reason is exc.ClientStateErrorReason.STATUS_NOT_FETCHED


async def test_invalid_account(
    token_manager: TokenManager,
) -> None:
    """Test setup() raises InvalidGetConfigError if the account fails validation."""

    ec2 = EvohomeClient(token_manager)
    error = exc.BadApiResponseError(_ERR_MSG)

    with (
        patch("evohomeasync2.auth.Auth.get", AsyncMock(side_effect=error)),
        pytest.raises(exc.InvalidGetConfigError) as err,
    ):
        await ec2.setup()  # the first GET is of the account

    assert err.value.message == _ERR_MSG
    assert err.value.__cause__ is error
    assert err.value.reason is exc.ResponseErrorReason.ACCOUNT_INVALID


async def test_invalid_config(
    token_manager: TokenManager,
) -> None:
    """Test setup() raises InvalidGetConfigError if the config fails validation."""

    ec2 = EvohomeClient(token_manager)
    error = exc.BadApiResponseError(_ERR_MSG)
    account = {SZ_USER_ID: "1234567"}  # the GET of the account is OK

    with (
        patch("evohomeasync2.auth.Auth.get", AsyncMock(side_effect=[account, error])),
        pytest.raises(exc.InvalidGetConfigError) as err,
    ):
        await ec2.setup()  # the second GET is of the locations (their config)

    assert err.value.message == _ERR_MSG
    assert err.value.__cause__ is error
    assert err.value.reason is exc.ResponseErrorReason.CONFIG_INVALID


async def test_invalid_status(
    ec2: EvohomeClient,
) -> None:
    """Test update() raises InvalidGetStatusError if the status fails validation."""

    loc = get_loc(ec2)
    error = exc.BadApiResponseError(_ERR_MSG)

    with (
        patch("evohomeasync2.auth.Auth.get", AsyncMock(side_effect=error)),
        pytest.raises(exc.InvalidGetStatusError) as err,
    ):
        await loc.get_status()

    assert err.value.message == _ERR_MSG
    assert err.value.__cause__ is error
    assert err.value.reason is exc.ResponseErrorReason.STATUS_INVALID


async def test_set_schedule_before_get(
    put_requests: AsyncMock,
    ec2: EvohomeClient,
) -> None:
    """Test the switchpoints are available after set_schedule(), without a get."""

    fetched = get_zon(ec2)
    zone = get_zon(ec2, 1)  # its schedule will not have been fetched
    assert fetched is not None  # the default/ fixture has 2+ zones
    assert zone is not None

    schedule = await fetched.get_schedule()

    await zone.set_schedule(schedule)

    assert zone.schedule == schedule
    assert zone.this_switchpoint is not None
    assert zone.next_switchpoint is not None
    assert zone.this_switchpoint[0] < zone.next_switchpoint[0]


@pytest.mark.parametrize(
    "error",
    [
        exc.ApiConnectionFailedError(_ERR_MSG),
        exc.AuthConnectionFailedError(_ERR_MSG),
    ],
    ids=lambda e: type(e).__name__,
)
def test_connection_failed_is_an_api_call_failure(
    error: exc.ApiConnectionFailedError,
) -> None:
    """Test a connection failure is caught as before (as an ApiCallFailedError).

    So it can be caught by its own class, or by the handlers that already exist.
    """

    with pytest.raises(exc.ApiCallFailedError) as err:
        raise error

    assert err.value.reason is exc.ApiCallErrorReason.CONNECTION_FAILED
    assert err.value.status is None
    assert err.value.retry_after is None

    if isinstance(error, exc.AuthConnectionFailedError):  # as AuthRateLimitExceeded
        assert isinstance(error, exc.AuthenticationFailedError)
