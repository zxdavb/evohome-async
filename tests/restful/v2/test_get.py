"""Test the v2 GETs that the client uses: the user, their locations, and their status.

  GET /userAccount
  GET /location/installationInfo?userId={usr_id}&includeTemperatureControlSystems=True
  GET /location/{loc_id}/status?includeTemperatureControlSystems=True

setup() GETs the first two (the user's account, for its userId; then the config of all
the user's locations), and Location.get_status() the third (the status of a location,
including that of its gateways, TCSs, zones and DHW). Without
includeTemperatureControlSystems=True, the vendor omits the TCSs (so the client's
schemas would reject the response).

A location may have no gateways (e.g. one newly created), so no TCS: its parsing is
tested in tests/public (test_client_setup.py, test_v2_location_tcs_none).

The status reports a TCS's until as timeUntil, but a zone's (or a DHW's) as until. Its
datetimes are UTC (with a Z), except a fault's since, which is TZ-naive (the client
takes it as the location's local time), and may be fractional.

As for any URL (see vendor.py):
- an id that is not the user's is a 401 (Unauthorized), as is a bad access token; the
  userAccount URL is open to any authenticated user, so a 401 from it can only be due to
  the token: the client uses that to tell one 401 from the other
- an unknown path is a 404 (HTML); a known path without its required query key is a
  404 (JSON, but without a code)
- the vendor's own failure is a 500; GETs are not rate-limited (only the token POST
  is: see test_auth.py)
"""

from __future__ import annotations

from datetime import UTC, datetime as dt
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final

import pytest

from evohomeasync2 import (
    ApiCallErrorReason,
    ApiCallFailedError,
    ApiCallRejectedError,
    ApiConnectionFailedError,
    ApiRateLimitExceededError,
    AuthenticationFailedError,
    BadUserCredentialsError,
    ClientStateErrorReason,
    DhwState,
    EvohomeClient as EvohomeClientV2,
    FaultType,
    StaleConfigError,
    SystemMode,
    ZoneMode,
)
from evohomeasync2.auth import (
    SZ_ACCESS_TOKEN,
    SZ_ACCESS_TOKEN_EXPIRES,
    SZ_REFRESH_TOKEN,
)
from evohomeasync2.main import SCH_USR_ACCOUNT, SCH_USR_LOCATIONS
from evohomeasync2.schemas.const import TccFailureCode, TccOAuthError
from tests.const import HEADERS_BASE, URL_BASE_V2, URL_CRED_V2
from tests.managers import HEADERS_AUTH_V2
from tests.restful.helpers import key

from .vendor import (
    DHW_ID,
    GWY_ID,
    HTML_NOT_FOUND,
    LOC_ID,
    LOC_STATUS_OVERRIDDEN,
    NOT_THE_USERS_ID,
    TCS_ID,
    USR_ACCOUNT,
    USR_ID,
    USR_LOCATIONS,
    ZON_ID,
    ZON_ID_2,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from evohomeasync2 import ControlSystem, HotWater, Location, Zone
    from evohomeasync2.schemas.account import (
        TccFailureResponseT,
        TccOAuthErrorResponseT,
    )
    from tests.aioresponses import AioResponses
    from tests.managers import TokenManager


_RETRY_AFTER: Final = 60  # seconds

_INVALID_GRANT: Final[TccOAuthErrorResponseT] = {"error": TccOAuthError.INVALID_GRANT}

URL_USR_ACCOUNT = f"{URL_BASE_V2}/userAccount"
URL_USR_LOCATIONS = (
    f"{URL_BASE_V2}/location/installationInfo"
    f"?userId={USR_ID}&includeTemperatureControlSystems=True"
)
URL_LOC_STATUS = (
    f"{URL_BASE_V2}/location/{LOC_ID}/status?includeTemperatureControlSystems=True"
)


async def test_setup(
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """setup() GETs the user's account, then (with its userId) their locations."""

    mock.get(URL_USR_ACCOUNT, payload=USR_ACCOUNT)
    mock.get(URL_USR_LOCATIONS, payload=USR_LOCATIONS)

    ec2 = EvohomeClientV2(token_manager)
    await ec2.setup()

    headers = HEADERS_BASE | {"Authorization": f"bearer {token_manager.access_token}"}

    assert list(mock.requests) == [  # in this order
        key(HTTPMethod.GET, URL_USR_ACCOUNT),
        key(HTTPMethod.GET, URL_USR_LOCATIONS),
    ]
    mock.assert_called_with(URL_USR_ACCOUNT, HTTPMethod.GET, headers=headers, json=None)
    mock.assert_called_with(
        URL_USR_LOCATIONS, HTTPMethod.GET, headers=headers, json=None
    )

    # the config, as parsed (its keys snake_case, its enums the client's)...
    assert ec2.user_id == USR_ID
    assert [loc.id for loc in ec2.locations] == [LOC_ID]

    loc = ec2.locations[0]
    assert [gwy.id for gwy in loc.gateways] == [GWY_ID]

    tcs = loc.gateways[0].systems[0]
    zon_config = USR_LOCATIONS[0]["gateways"][0]["temperatureControlSystems"][0][
        "zones"
    ]

    assert tcs.id == TCS_ID
    assert SystemMode.AWAY in tcs.allowed_modes
    assert [z.id for z in tcs.zones] == [ZON_ID, ZON_ID_2]
    assert tcs.zones[0].name == "Main Room"
    assert (
        tcs.zones[0].min_heat_setpoint
        == (zon_config[0]["setpointCapabilities"]["minHeatSetpoint"])
    )
    assert tcs.zones[0].allowed_modes == (
        ZoneMode.PERMANENT_OVERRIDE,
        ZoneMode.FOLLOW_SCHEDULE,
        ZoneMode.TEMPORARY_OVERRIDE,
    )

    assert tcs.hotwater is not None
    assert tcs.hotwater.id == DHW_ID
    assert tcs.hotwater.allowed_states == (DhwState.ON, DhwState.OFF)


async def test_get_status(
    loc: Location,
    tcs: ControlSystem,
    zone: Zone,
    dhw: HotWater,
    mock: AioResponses,
) -> None:
    """Location.get_status() GETs its status, and updates that of its entities."""

    mock.get(URL_LOC_STATUS, payload=LOC_STATUS_OVERRIDDEN)

    await loc.get_status()

    mock.assert_called_once_with(
        URL_LOC_STATUS, HTTPMethod.GET, headers=HEADERS_AUTH_V2, json=None
    )

    # the TCS's until is its timeUntil...
    assert tcs.mode == SystemMode.AWAY
    assert tcs.is_permanent is False
    assert tcs.until == dt(2026, 11, 15, tzinfo=UTC)

    zon_status = LOC_STATUS_OVERRIDDEN["gateways"][0]["temperatureControlSystems"][0][
        "zones"
    ][0]

    assert zone.mode == ZoneMode.PERMANENT_OVERRIDE
    assert (
        zone.target_heat_temperature
        == (zon_status["setpointStatus"]["targetHeatTemperature"])
    )
    assert zone.temperature == zon_status["temperatureStatus"]["temperature"]
    assert zone.until is None

    # ...but a DHW's is its until (and so is a zone's)
    assert dhw.mode == ZoneMode.TEMPORARY_OVERRIDE
    assert dhw.state == DhwState.ON
    assert dhw.until == dt(2026, 11, 13, 18, tzinfo=UTC)

    # a fault's since is TZ-naive (so is taken as local time), and may be fractional
    faults = loc.gateways[0].active_faults
    assert [f["fault_type"] for f in faults] == [FaultType.GWY_X_CL]
    assert faults[0]["since"] == dt(2025, 2, 23, 22, 34, 25, 40000, tzinfo=loc.tzinfo)

    # a zone without a temperature (e.g. its sensor is lost) has isAvailable: false
    assert tcs.zones[1].temperature is None


async def test_get_status_location_inaccessible(
    loc: Location,
    mock: AioResponses,
) -> None:
    """A 401 of a location's status, but not of userAccount, is a StaleConfigError.

    That is, the location is no longer the user's (e.g. it was deleted, or unshared),
    as the userAccount URL accepts the access token.
    """

    unauthorized: list[TccFailureResponseT] = [
        {
            "code": TccFailureCode.UNAUTHORIZED,
            "message": "You are not allowed to perform this action.",
        }
    ]
    mock.get(URL_LOC_STATUS, status=HTTPStatus.UNAUTHORIZED, payload=unauthorized)
    mock.get(URL_USR_ACCOUNT, payload=USR_ACCOUNT)

    with pytest.raises(StaleConfigError) as err:
        await loc.get_status()

    assert list(mock.requests) == [
        key(HTTPMethod.GET, URL_LOC_STATUS),
        key(HTTPMethod.GET, URL_USR_ACCOUNT),
    ]
    assert err.value.reason is ClientStateErrorReason.LOCATION_INACCESSIBLE
    assert isinstance(err.value.__cause__, ApiCallFailedError)  # the 401
    assert err.value.__cause__.status == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize(
    ("register", "expected", "reason"),
    [
        pytest.param(
            lambda mock: mock.get(
                URL_LOC_STATUS,
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
                payload={"message": "An error has occurred."},
            ),
            ApiCallFailedError,
            ApiCallErrorReason.SERVER_ERROR,
            id="server_error",
        ),
        pytest.param(  # hypothetical: see test_get_rate_limited
            lambda mock: mock.get(
                URL_LOC_STATUS,
                status=HTTPStatus.TOO_MANY_REQUESTS,
                payload=[{"code": TccFailureCode.TOO_MANY_REQUESTS, "message": "..."}],
            ),
            ApiRateLimitExceededError,
            ApiCallErrorReason.RATE_LIMITED,
            id="rate_limited",
        ),
        pytest.param(
            lambda mock: mock.get(URL_LOC_STATUS, exception=TimeoutError()),
            ApiConnectionFailedError,
            ApiCallErrorReason.CONNECTION_FAILED,
            id="timeout",
        ),
    ],
)
async def test_get_status_failed(
    loc: Location,
    mock: AioResponses,
    register: Callable[[AioResponses], None],
    expected: type[ApiCallFailedError],
    reason: ApiCallErrorReason,
) -> None:
    """A failure of a location's status, other than a 401, is raised as is.

    It is not a StaleConfigError (only a 401 means that the location is no longer the
    user's), so userAccount is not probed.
    """

    register(mock)

    with pytest.raises(ApiCallFailedError) as err:
        await loc.get_status()

    assert type(err.value) is expected
    assert err.value.reason is reason
    assert list(mock.requests) == [key(HTTPMethod.GET, URL_LOC_STATUS)]  # no probe


async def test_get_status_unable_to_authenticate(
    loc: Location,
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """If the client can't authenticate, a location's status raises that as is.

    Even if the token POST is a 401, it is of the user's credentials, not of the
    location: so it is not a StaleConfigError (the status is not even requested).
    """

    token_manager.import_access_token(  # expired, and without a refresh token
        {
            SZ_ACCESS_TOKEN: "",
            SZ_ACCESS_TOKEN_EXPIRES: dt.min.replace(tzinfo=UTC).isoformat(),
            SZ_REFRESH_TOKEN: "",
        }
    )

    mock.post(URL_CRED_V2, status=HTTPStatus.UNAUTHORIZED, payload=_INVALID_GRANT)

    with pytest.raises(AuthenticationFailedError) as err:
        await loc.get_status()

    assert type(err.value) is BadUserCredentialsError
    assert err.value.status == HTTPStatus.UNAUTHORIZED
    assert list(mock.requests) == [key(HTTPMethod.POST, URL_CRED_V2)]


async def test_get_not_the_users(
    ec2: EvohomeClientV2,
    mock: AioResponses,
) -> None:
    """An id that is not the user's is a 401 (Unauthorized).

    The vendor does not say if the id exists (e.g. another user's, or a deleted one's).
    So the client probes userAccount, to tell it from a 401 of the access token.
    """

    url = (
        "location/installationInfo"
        f"?userId={NOT_THE_USERS_ID}&includeTemperatureControlSystems=True"
    )
    unauthorized: list[TccFailureResponseT] = [
        {
            "code": TccFailureCode.UNAUTHORIZED,
            "message": "You are not allowed to perform this action.",
        }
    ]
    mock.get(
        f"{URL_BASE_V2}/{url}", status=HTTPStatus.UNAUTHORIZED, payload=unauthorized
    )
    mock.get(URL_USR_ACCOUNT, payload=USR_ACCOUNT)  # the client's probe

    with pytest.raises(ApiCallFailedError) as err:
        await ec2.auth.get(url, schema=SCH_USR_LOCATIONS)

    assert not isinstance(err.value, ApiCallRejectedError)
    assert err.value.status == HTTPStatus.UNAUTHORIZED
    assert err.value.reason is ApiCallErrorReason.UNAUTHORIZED
    assert err.value.details == {"code": TccFailureCode.UNAUTHORIZED}


async def test_get_unknown_path(
    ec2: EvohomeClientV2,
    mock: AioResponses,
) -> None:
    """An unknown path is a 404 (Not Found), whose body is HTML, not JSON."""

    mock.get(
        f"{URL_BASE_V2}/userXxxxxxx",
        status=HTTPStatus.NOT_FOUND,
        body=HTML_NOT_FOUND,
        content_type="text/html",
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await ec2.auth.get("userXxxxxxx", schema=SCH_USR_ACCOUNT)

    assert err.value.status == HTTPStatus.NOT_FOUND
    assert err.value.reason is ApiCallErrorReason.REQUEST_REJECTED
    assert err.value.details == {}  # there is no code, as there is no JSON
    assert (
        f"<{len(HTML_NOT_FOUND)} characters of text/html, not shown>"
        in err.value.message
    )


async def test_get_without_query_key(
    ec2: EvohomeClientV2,
    mock: AioResponses,
) -> None:
    """A known path without its required query key is a 404 (Not Found), as JSON.

    Unlike other errors, its body is a dict (not a list), with no code (so the error
    has neither details nor errors).
    """

    url = "location/installationInfo?xxxxXx=xxxxxxx"  # i.e. without a userId
    mock.get(
        f"{URL_BASE_V2}/{url}",
        status=HTTPStatus.NOT_FOUND,
        payload={
            "message": "No HTTP resource was found that matches the request URI "
            f"'{URL_BASE_V2}/{url}'."
        },
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await ec2.auth.get(url, schema=SCH_USR_LOCATIONS)

    assert err.value.status == HTTPStatus.NOT_FOUND
    assert err.value.details == {}
    assert err.value.errors == ()
    assert "No HTTP resource was found" in err.value.message


async def test_get_rate_limited(
    ec2: EvohomeClientV2,
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """Were a GET a 429, the client would raise an ApiRateLimitExceededError.

    This response is hypothetical: only the authentication POSTs have been seen to be
    rate-limited (a GET of userAccount was not, at about 70 a second for 5,000 requests,
    probed 2026-11-13). Its body is as for the v1 API's 429 (and the Retry-After, which
    no 429 has had, shows that the client would use one). It is not of the access
    token, so that is kept.
    """

    bearer = token_manager.access_token

    too_many: list[TccFailureResponseT] = [
        {"code": TccFailureCode.TOO_MANY_REQUESTS, "message": "..."}
    ]
    mock.get(
        URL_USR_ACCOUNT,
        status=HTTPStatus.TOO_MANY_REQUESTS,
        payload=too_many,
        headers={"Retry-After": str(_RETRY_AFTER)},
    )

    with pytest.raises(ApiRateLimitExceededError) as err:
        await ec2.auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    mock.assert_called_once_with(
        URL_USR_ACCOUNT,
        HTTPMethod.GET,
        headers=HEADERS_BASE | {"Authorization": f"bearer {bearer}"},
        json=None,
    )

    assert not isinstance(err.value, AuthenticationFailedError)
    assert err.value.status == HTTPStatus.TOO_MANY_REQUESTS
    assert err.value.reason is ApiCallErrorReason.RATE_LIMITED
    assert err.value.retry_after == _RETRY_AFTER
    assert err.value.details == {"code": TccFailureCode.TOO_MANY_REQUESTS}
    assert token_manager.access_token == bearer  # it was not rejected
    assert token_manager.is_token_valid() is True


async def test_get_server_error(
    ec2: EvohomeClientV2,
    mock: AioResponses,
) -> None:
    """The vendor's own failure is a 500 (Internal Server Error), as a JSON dict."""

    mock.get(
        URL_USR_ACCOUNT,
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        payload={"message": "An error has occurred."},
    )

    with pytest.raises(ApiCallFailedError) as err:
        await ec2.auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert not isinstance(err.value, ApiCallRejectedError)
    assert err.value.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert err.value.reason is ApiCallErrorReason.SERVER_ERROR
    assert err.value.details == {}


@pytest.mark.parametrize("body", ["{not json", b"\xff{not json"], ids=["json", "utf8"])
@pytest.mark.parametrize(
    ("status", "err_status", "reason"),
    [
        (HTTPStatus.OK, None, ApiCallErrorReason.RESPONSE_NOT_JSON),
        (
            HTTPStatus.INTERNAL_SERVER_ERROR,
            HTTPStatus.INTERNAL_SERVER_ERROR,
            ApiCallErrorReason.SERVER_ERROR,
        ),
    ],
    ids=["200", "500"],
)
async def test_response_malformed(
    ec2: EvohomeClientV2,
    mock: AioResponses,
    *,
    status: HTTPStatus,
    err_status: HTTPStatus | None,
    reason: ApiCallErrorReason,
    body: str | bytes,
) -> None:
    """A response that is application/json, but malformed, is an ApiCallFailedError.

    E.g. a body that is not JSON, or not UTF-8. Its reason is RESPONSE_NOT_JSON (it has
    no status, as the request did not fail), unless the request failed (e.g. a 500),
    which is then its reason (as for any other body).
    """

    mock.get(URL_USR_ACCOUNT, status=status, body=body)

    with pytest.raises(ApiCallFailedError) as err:
        await ec2.auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert type(err.value) is ApiCallFailedError
    assert err.value.status == err_status
    assert err.value.reason is reason
    assert err.value.details == {}  # there is no code, as there is no JSON
    assert "not json" not in err.value.message  # the body can't be redacted
    assert err.value.message.endswith(
        f"<{len(body)} characters of application/json, not shown>"
    )

    # the body is still available to the caller
    assert err.value.response is not None
    assert "{not json" in await err.value.response.text(errors="replace")


async def test_response_not_json(
    ec2: EvohomeClientV2,
    mock: AioResponses,
) -> None:
    """A 200 that is not application/json is an ApiCallFailedError.

    Its message does not have the body, as that can't be redacted.
    """

    mock.get(URL_USR_ACCOUNT, body="Down for maintenance", content_type="text/plain")

    with pytest.raises(ApiCallFailedError) as err:
        await ec2.auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert err.value.status is None  # the request did not fail
    assert err.value.reason is ApiCallErrorReason.RESPONSE_NOT_JSON
    assert err.value.message.endswith(": <20 characters of text/plain, not shown>")

    # the body is still available to the caller
    assert err.value.response is not None
    assert await err.value.response.text() == "Down for maintenance"


async def test_response_null(
    ec2: EvohomeClientV2,
    mock: AioResponses,
) -> None:
    """A response that is (JSON) null is an ApiCallFailedError.

    Its reason is RESPONSE_NOT_JSON, as for a response that is not JSON at all.
    """

    mock.get(URL_USR_ACCOUNT, payload=None)

    with pytest.raises(ApiCallFailedError) as err:
        await ec2.auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert type(err.value) is ApiCallFailedError
    assert err.value.status is None  # the request did not fail
    assert err.value.reason is ApiCallErrorReason.RESPONSE_NOT_JSON
    assert err.value.details == {}
    assert "response is null" in err.value.message


async def test_get_timeout(
    ec2: EvohomeClientV2,
    mock: AioResponses,
) -> None:
    """A timeout of a GET (with a valid token) is an ApiConnectionFailedError.

    Not a TimeoutError (a total timeout of an aiohttp request is a TimeoutError, which
    is not an aiohttp.ClientError, unlike its socket timeouts), and not an
    AuthenticationFailedError (the access token was valid).
    """

    timeout = TimeoutError()
    mock.get(URL_USR_ACCOUNT, exception=timeout)

    with pytest.raises(ApiCallFailedError) as err:
        await ec2.auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert type(err.value) is ApiConnectionFailedError
    assert err.value.reason is ApiCallErrorReason.CONNECTION_FAILED
    assert err.value.status is None  # there was no response
    assert err.value.response is None
    assert err.value.retry_after is None
    assert err.value.__cause__ is timeout
    assert str(err.value).endswith(": TimeoutError")  # str(TimeoutError()) is ''
