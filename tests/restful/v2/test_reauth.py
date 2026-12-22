"""Test that the client re-authenticates if the vendor rejects its access token (a 401).

A 401 is either because the access token was rejected, or because the request was not
allowed (e.g. an id that is not the user's: see test_get.py & test_tcs_put.py). The
client tells them apart via userAccount (a URL open to any authenticated user): if that
is a 401 too, the token was rejected, so it is cleared (another is fetched), and the
request is made again (once). So a 401 that the client raises means that the request
was not allowed.

A rejected token's 401 has the message "Unauthorized." (see test_auth.py).
"""

from __future__ import annotations

import json
import logging
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final

import aiohttp
import pytest

from _evohome.const import HINT_CHECK_NETWORK, HINT_WAIT_A_WHILE
from evohomeasync2 import (
    ApiCallErrorReason,
    ApiCallFailedError,
    AuthConnectionFailedError,
    AuthenticationFailedError,
    AuthRateLimitExceededError,
)
from evohomeasync2.auth import (
    SZ_ACCESS_TOKEN,
    SZ_ACCESS_TOKEN_EXPIRES,
    SZ_REFRESH_TOKEN,
)
from evohomeasync2.main import SCH_USR_ACCOUNT
from evohomeasync2.schemas.const import TccFailureCode, TccOAuthError
from tests.const import URL_BASE_V2, URL_CRED_V2
from tests.restful.helpers import key

from .vendor import TOKEN, USR_ACCOUNT, USR_ID, ZON_ID

if TYPE_CHECKING:
    from yarl import URL

    from evohomeasync2.auth import Auth
    from evohomeasync2.schemas.account import (
        TccFailureResponseT,
        TccOAuthErrorResponseT,
        TccTaskResponseT,
    )
    from tests.aioresponses import AioResponses, RequestCall
    from tests.managers import TokenManager


URL_PROBE: Final = f"{URL_BASE_V2}/userAccount"
URL_PUT: Final = f"{URL_BASE_V2}/temperatureZone/{ZON_ID}/heatSetpoint"

_UNAUTHORIZED: Final[list[TccFailureResponseT]] = [
    {"code": TccFailureCode.UNAUTHORIZED, "message": "Unauthorized."}
]
_ATTEMPT_LIMIT_EXCEEDED: Final[TccOAuthErrorResponseT] = {
    "error": TccOAuthError.ATTEMPT_LIMIT_EXCEEDED
}
TASK: Final[TccTaskResponseT] = {"id": "1668279943"}

# the client's log records (its logger is that of evohomeasync2.auth)
_LOGGER: Final = "evohomeasync2.auth"
_LOG_REJECTED: Final = (
    _LOGGER,
    logging.WARNING,
    (
        "The access_token has been rejected (will re-authenticate): "
        f"PUT {URL_PUT}: 401 Unauthorized, response={json.dumps(_UNAUTHORIZED)}"
    ),
)
_LOG_FETCHING: Final = (_LOGGER, logging.DEBUG, "Fetching access_token...")
_LOG_REFRESH: Final = (
    _LOGGER,
    logging.DEBUG,
    " - authenticating with the refresh_token",
)


def _bearers(
    calls: list[RequestCall],
) -> list[str]:
    """Return the access token that was sent with each request."""
    return [c.kwargs["headers"]["Authorization"].removeprefix("bearer ") for c in calls]


async def test_token_rejected(
    auth: Auth,
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the token is rejected, another is fetched, and the request made again."""

    old_bearer = token_manager.access_token

    mock.put(URL_PUT, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)
    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)
    mock.post(URL_CRED_V2, payload=TOKEN)
    mock.put(URL_PUT, status=HTTPStatus.CREATED, payload=TASK)

    with caplog.at_level(logging.WARNING):
        result = await auth.put(
            f"temperatureZone/{ZON_ID}/heatSetpoint",
            {"setpoint_mode": "FollowSchedule"},
        )

    assert result == TASK

    assert list(mock.requests) == [  # in this order
        key(HTTPMethod.PUT, URL_PUT),
        key(HTTPMethod.GET, URL_PROBE),
        key(HTTPMethod.POST, URL_CRED_V2),
    ]
    puts = mock.requests[key(HTTPMethod.PUT, URL_PUT)]
    assert _bearers(puts) == [old_bearer, TOKEN["access_token"]]
    assert (
        puts[0].kwargs["json"]
        == puts[1].kwargs["json"]
        == {"setpointMode": "FollowSchedule"}
    )

    assert token_manager.access_token == TOKEN["access_token"]
    assert caplog.record_tuples == [_LOG_REJECTED]


async def test_probe_url_rejected(
    auth: Auth,
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """A 401 of userAccount itself can only be of the token (so it is not probed)."""

    old_bearer = token_manager.access_token

    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)
    mock.post(URL_CRED_V2, payload=TOKEN)
    mock.get(URL_PROBE, payload=USR_ACCOUNT)

    result = await auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert result["user_id"] == USR_ID
    assert _bearers(mock.requests[key(HTTPMethod.GET, URL_PROBE)]) == [
        old_bearer,
        TOKEN["access_token"],
    ]


async def test_token_rejected_twice(
    auth: Auth,
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """If the new token is rejected too, the 401 is raised (it is retried only once).

    It is an ApiCallFailedError (not an AuthenticationFailedError).
    """

    old_bearer = token_manager.access_token

    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)
    mock.post(URL_CRED_V2, payload=TOKEN)
    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)

    with pytest.raises(ApiCallFailedError) as err:
        await auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert not isinstance(err.value, AuthenticationFailedError)
    assert err.value.status == HTTPStatus.UNAUTHORIZED
    assert err.value.reason is ApiCallErrorReason.UNAUTHORIZED
    assert err.value.details == {"code": TccFailureCode.UNAUTHORIZED}

    assert list(mock.requests) == [  # in this order
        key(HTTPMethod.GET, URL_PROBE),
        key(HTTPMethod.POST, URL_CRED_V2),
    ]
    assert _bearers(mock.requests[key(HTTPMethod.GET, URL_PROBE)]) == [
        old_bearer,
        TOKEN["access_token"],
    ]


async def test_probe_fails(
    auth: Auth,
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """If it can't be told why (e.g. userAccount is a 5xx), that error is raised.

    Not the 401, as that would mean that the request was not allowed.
    """

    old_bearer = token_manager.access_token

    mock.put(URL_PUT, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)
    mock.get(URL_PROBE, status=HTTPStatus.SERVICE_UNAVAILABLE, payload={})

    with pytest.raises(ApiCallFailedError) as err:
        await auth.put(f"temperatureZone/{ZON_ID}/heatSetpoint", {})

    assert err.value.status == HTTPStatus.SERVICE_UNAVAILABLE
    assert err.value.reason is ApiCallErrorReason.SERVER_ERROR
    assert token_manager.access_token == old_bearer  # not cleared


@pytest.mark.parametrize(
    ("exception", "expected", "status", "hint"),
    [
        (
            None,  # the POST is answered: a 429 (attempt_limit_exceeded)
            AuthRateLimitExceededError,
            HTTPStatus.TOO_MANY_REQUESTS,
            HINT_WAIT_A_WHILE,
        ),
        (
            aiohttp.ClientConnectionError("Connection refused"),
            AuthConnectionFailedError,
            None,  # there was no response
            HINT_CHECK_NETWORK,
        ),
    ],
    ids=["rate_limited", "connection_failed"],
)
async def test_unable_to_reauthenticate(
    auth: Auth,
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    *,
    exception: aiohttp.ClientConnectionError | None,
    expected: type[AuthenticationFailedError],
    status: HTTPStatus | None,
    hint: str,
) -> None:
    """If another token can't be fetched (e.g. a 429), that error is raised."""

    mock.put(URL_PUT, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)
    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=_UNAUTHORIZED)
    if exception is None:
        mock.post(
            URL_CRED_V2,
            status=HTTPStatus.TOO_MANY_REQUESTS,
            payload=_ATTEMPT_LIMIT_EXCEEDED,
        )
    else:
        mock.post(URL_CRED_V2, exception=exception)

    with (
        caplog.at_level(logging.DEBUG),  # the hints are logged at DEBUG
        pytest.raises(AuthenticationFailedError) as err,
    ):
        await auth.put(f"temperatureZone/{ZON_ID}/heatSetpoint", {})

    assert type(err.value) is expected
    assert err.value.status == status

    assert token_manager.is_token_valid() is False  # the rejected one was cleared
    assert caplog.record_tuples == [
        _LOG_REJECTED,
        _LOG_FETCHING,
        _LOG_REFRESH,  # the fixture's token manager has a refresh token
        (_LOGGER, logging.DEBUG, hint),
    ]


async def test_token_refreshed_meanwhile(
    auth: Auth,
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """A rejected token is not cleared if another task has since refreshed it.

    So the request is made again with the refreshed one (and none is fetched).
    """

    old_bearer = token_manager.access_token
    refreshed = "-- refreshed --"

    def refresh_token(
        url: URL,
        **kwargs: object,
    ) -> None:
        # while the request is in flight, another task refreshes the token
        token_manager.import_access_token(
            {
                SZ_ACCESS_TOKEN: refreshed,
                SZ_ACCESS_TOKEN_EXPIRES: token_manager.access_token_expires.isoformat(),
                SZ_REFRESH_TOKEN: token_manager.refresh_token,
            }
        )

    mock.get(
        URL_PROBE,
        status=HTTPStatus.UNAUTHORIZED,
        payload=_UNAUTHORIZED,
        callback=refresh_token,
    )
    mock.get(URL_PROBE, payload=USR_ACCOUNT)

    result = await auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert result["user_id"] == USR_ID

    assert list(mock.requests) == [key(HTTPMethod.GET, URL_PROBE)]  # so no POST
    assert _bearers(mock.requests[key(HTTPMethod.GET, URL_PROBE)]) == [
        old_bearer,
        refreshed,
    ]

    assert token_manager.access_token == refreshed  # not cleared
