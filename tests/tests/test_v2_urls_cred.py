"""Test the v2 authentication flow."""

from __future__ import annotations

import logging
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING

import pytest

from _evohome.exceptions import DEFAULT_RETRY_AFTER
from evohome_cli.auth import TokenCacheManager
from evohomeasync2 import EvohomeClient, exceptions as exc
from tests.const import (
    HEADERS_BASE,
    HEADERS_CRED_V2,
    TEST_PASSWORD,
    TEST_USERNAME,
    URL_CRED_V2,
)

from .aioresponses import aioresponses
from .const import LOG_01, LOG_02, LOG_03, LOG_04, LOG_20, LOG_90, LOG_99

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

    from freezegun.api import FrozenDateTimeFactory

    from evohome_cli.auth import TokenCacheManager


URL_BASE_V2 = "https://tccna.resideo.com/WebAPI/emea/api/v1"

_TEST_ACCESS_TOKEN = "-- access token --"  # noqa: S105
_TEST_REFRESH_TOKEN = "-- refresh token --"  # noqa: S105


POST_CREDS = (
    "https://tccna.resideo.com/Auth/OAuth/Token",
    HTTPMethod.POST,
    {
        "headers": HEADERS_CRED_V2,
        "data": {
            "grant_type": "password",
            "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
            "Username": TEST_USERNAME,
            "Password": TEST_PASSWORD,
        },
    },
)

POST_REFRESH = (
    "https://tccna.resideo.com/Auth/OAuth/Token",
    HTTPMethod.POST,
    {
        "headers": HEADERS_CRED_V2,
        "data": {
            "grant_type": "refresh_token",
            "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
            "refresh_token": _TEST_REFRESH_TOKEN,
        },
    },
)

GET_ACCOUNT = (
    "https://tccna.resideo.com/WebAPI/emea/api/v1/userAccount",
    HTTPMethod.GET,
    {
        "headers": HEADERS_BASE | {"Authorization": f"bearer {_TEST_ACCESS_TOKEN}"},
    },
)


@pytest.fixture(scope="module")
def cache_path(
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    """Return the path to the token cache."""
    return tmp_path_factory.mktemp(__name__) / ".evo-cache.tst"


# NOTE: using fixture_folder will break these tests; we don't want ec2.update() either
@pytest.fixture
async def ec2(
    credentials_manager: TokenCacheManager,
) -> AsyncGenerator[EvohomeClient]:
    """Yield a client with an vailla credentials manager."""

    ec2 = EvohomeClient(credentials_manager)

    try:
        yield ec2
    finally:
        pass


async def test_bad1(  # bad credentials (client_id/secret)
    credentials: tuple[str, str],
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test authentication flow with bad credentials (client_id/secret)."""

    # pre-requisite data (no session_id)
    assert ec2._token_manager.is_token_valid() is False

    # TEST 1: bad credentials (client_id/secret) -> HTTPStatus.UNAUTHORIZED
    with aioresponses() as rsp, caplog.at_level(logging.DEBUG):
        rsp.post(
            URL_CRED_V2,
            status=HTTPStatus.BAD_REQUEST,
            payload={"error": "invalid_grant"},
        )

        with pytest.raises(exc.BadUserCredentialsError) as err:
            await ec2.setup()  # raises at its first API call

        assert err.value.status == HTTPStatus.BAD_REQUEST
        assert err.value.reason is exc.ApiCallErrorReason.CREDENTIALS_INVALID
        assert err.value.details == {"code": "invalid_grant"}  # the vendor's code
        assert err.value.response is not None  # of the error it wraps
        assert err.value.response.status == HTTPStatus.BAD_REQUEST
        assert caplog.record_tuples == [LOG_01, LOG_04, LOG_90]
        assert len(rsp.requests) == 1

        # response 0: Unauthorized (bad credentials)
        rsp.assert_called_once_with(POST_CREDS[0], POST_CREDS[1], **POST_CREDS[2])

    assert ec2._token_manager.is_token_valid() is False


async def test_bad2(  # bad access token
    credentials: tuple[str, str],
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test authentication flow with an invalid/expired access token."""

    # pre-requisite data (a valid access token that will nonetheless be rejected)
    ec2._token_manager._access_token = _TEST_ACCESS_TOKEN
    ec2._token_manager._access_token_expires = dt.now(tz=UTC) + td(minutes=15)
    ec2._token_manager._refresh_token = _TEST_REFRESH_TOKEN

    assert ec2._token_manager.is_token_valid() is True

    # TEST 9: bad access token -> HTTPStatus.UNAUTHORIZED
    with aioresponses() as rsp, caplog.at_level(logging.DEBUG):
        rsp.get(
            "https://tccna.resideo.com/WebAPI/emea/api/v1/userAccount",
            status=HTTPStatus.UNAUTHORIZED,
            payload=[{"code": "Unauthorized", "message": "Unauthorized"}],
        )

        with pytest.raises(exc.AuthenticationFailedError) as err:
            await ec2.setup()  # raises at its first API call

        assert type(err.value) is exc.AuthConnectionFailedError
        assert err.value.status is None  # Connection refused
        assert err.value.reason is exc.ApiCallErrorReason.CONNECTION_FAILED
        assert caplog.record_tuples == [LOG_20, LOG_01, LOG_02, LOG_99]
        assert len(rsp.requests) == 2  # noqa: PLR2004

        # response 0: Unauthorized (bad access token)
        rsp.assert_called_with(GET_ACCOUNT[0], GET_ACCOUNT[1], **GET_ACCOUNT[2])

        # response 1: Connection refused (as no response provided by us)
        rsp.assert_called_with(POST_REFRESH[0], POST_REFRESH[1], **POST_REFRESH[2])

    assert ec2._token_manager.is_token_valid() is False


async def test_bad3(  # bad credentials (refresh token)
    credentials: tuple[str, str],
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test authentication flow with invalid/unknown credentials (refresh token)."""

    # pre-requisite data (an expired access token, with a bad refresh token)
    ec2._token_manager._access_token = _TEST_ACCESS_TOKEN
    ec2._token_manager._access_token_expires = dt.now(tz=UTC) - td(minutes=15)
    ec2._token_manager._refresh_token = _TEST_REFRESH_TOKEN

    assert ec2._token_manager.is_token_valid() is False

    # TEST 9: bad session ID -> HTTPStatus.BAD_REQUEST
    with aioresponses() as rsp, caplog.at_level(logging.DEBUG):
        rsp.post(
            URL_CRED_V2,
            status=HTTPStatus.BAD_REQUEST,
            payload={"error": "invalid_grant"},
        )

        with pytest.raises(exc.AuthenticationFailedError) as err:
            await ec2.setup()  # raises at its first API call

        assert type(err.value) is exc.AuthConnectionFailedError
        assert err.value.status is None  # Connection refused
        assert err.value.reason is exc.ApiCallErrorReason.CONNECTION_FAILED
        assert caplog.record_tuples == [LOG_01, LOG_02, LOG_03, LOG_04, LOG_99]
        assert len(rsp.requests) == 1

        # response 0: invalid_grant (bad refresh token)
        rsp.assert_any_call(POST_REFRESH[0], POST_REFRESH[1], **POST_REFRESH[2])

        # response 1: Connection refused (as no response provided by us)
        rsp.assert_called_with(POST_CREDS[0], POST_CREDS[1], **POST_CREDS[2])

    assert ec2._token_manager.is_token_valid() is False


@pytest.mark.parametrize(
    ("headers", "retry_after"),
    [
        (None, DEFAULT_RETRY_AFTER),  # as the vendor's 429s have been (no header)
        ({"Retry-After": "120"}, 120.0),  # as delay-seconds
        ({"Retry-After": "Wed, 01 Jan 2025 00:02:00 GMT"}, 120.0),  # as HTTP-date
        ({"Retry-After": "a while"}, DEFAULT_RETRY_AFTER),  # not valid
    ],
)
async def test_bad4(  # rate limit exceeded (authentication)
    credentials: tuple[str, str],
    ec2: EvohomeClient,
    freezer: FrozenDateTimeFactory,
    headers: dict[str, str] | None,
    retry_after: float | None,
) -> None:
    """Test authentication flow when the vendor's rate limit is exceeded."""

    freezer.move_to("2025-01-01T00:00:00+00:00")

    # pre-requisite data (no access token)
    ec2._token_manager.clear_access_token()

    assert ec2._token_manager.is_token_valid() is False

    # TEST 4: too many authentications -> HTTPStatus.TOO_MANY_REQUESTS
    with aioresponses() as rsp:
        rsp.post(
            URL_CRED_V2,
            status=HTTPStatus.TOO_MANY_REQUESTS,
            payload={"error": "attempt_limit_exceeded"},
            headers=headers,
        )

        with pytest.raises(exc.AuthRateLimitExceededError) as err:
            await ec2.setup()  # raises at its first API call

        assert isinstance(err.value, exc.ApiRateLimitExceededError)
        assert isinstance(err.value, exc.AuthenticationFailedError)

        assert err.value.status == HTTPStatus.TOO_MANY_REQUESTS
        assert err.value.retry_after == retry_after
        assert err.value.reason is exc.ApiCallErrorReason.RATE_LIMITED
        assert err.value.details == {"code": "attempt_limit_exceeded"}
        assert len(rsp.requests) == 1

    assert ec2._token_manager.is_token_valid() is False


async def test_bad5(  # rate limit exceeded (authorization)
    credentials: tuple[str, str],
    ec2: EvohomeClient,
) -> None:
    """Test authorization flow when the vendor's rate limit is exceeded."""

    retry_after = 60

    # pre-requisite data (a valid access token)
    ec2._token_manager._access_token = _TEST_ACCESS_TOKEN
    ec2._token_manager._access_token_expires = dt.now(tz=UTC) + td(minutes=15)
    ec2._token_manager._refresh_token = _TEST_REFRESH_TOKEN

    assert ec2._token_manager.is_token_valid() is True

    # TEST 5: too many requests -> HTTPStatus.TOO_MANY_REQUESTS
    with aioresponses() as rsp:
        rsp.get(
            "https://tccna.resideo.com/WebAPI/emea/api/v1/userAccount",
            status=HTTPStatus.TOO_MANY_REQUESTS,
            payload=[{"code": "TooManyRequests", "message": "..."}],
            headers={"Retry-After": str(retry_after)},
        )

        with pytest.raises(exc.ApiRateLimitExceededError) as err:
            await ec2.setup()  # raises at its first API call

        assert not isinstance(err.value, exc.AuthenticationFailedError)

        assert err.value.status == HTTPStatus.TOO_MANY_REQUESTS
        assert err.value.retry_after == retry_after
        assert err.value.reason is exc.ApiCallErrorReason.RATE_LIMITED
        assert err.value.details == {"code": "TooManyRequests"}
        assert len(rsp.requests) == 1

        # response 0: Too many requests (the access token is not rejected)
        rsp.assert_called_once_with(GET_ACCOUNT[0], GET_ACCOUNT[1], **GET_ACCOUNT[2])

    assert ec2._token_manager.is_token_valid() is True

    ec2._token_manager.clear_access_token()  # is cached; don't leak to next test


_REJECTED = exc.ApiCallErrorReason.REQUEST_REJECTED
_UNAUTHORIZED = exc.ApiCallErrorReason.UNAUTHORIZED
_5XX = exc.ApiCallErrorReason.SERVER_ERROR


@pytest.mark.parametrize(
    ("method", "status", "expected", "reason"),
    [
        (HTTPMethod.GET, HTTPStatus.BAD_REQUEST, exc.ApiCallRejectedError, _REJECTED),
        (HTTPMethod.GET, HTTPStatus.FORBIDDEN, exc.ApiCallRejectedError, _REJECTED),
        (HTTPMethod.GET, HTTPStatus.NOT_FOUND, exc.ApiCallRejectedError, _REJECTED),
        (
            HTTPMethod.GET,
            HTTPStatus.UNAUTHORIZED,
            exc.ApiCallFailedError,
            _UNAUTHORIZED,
        ),
        (
            HTTPMethod.GET,
            HTTPStatus.INTERNAL_SERVER_ERROR,
            exc.ApiCallFailedError,
            _5XX,
        ),
        (HTTPMethod.PUT, HTTPStatus.BAD_REQUEST, exc.ApiCallRejectedError, _REJECTED),
        (HTTPMethod.PUT, HTTPStatus.NOT_FOUND, exc.ApiCallRejectedError, _REJECTED),
        (
            HTTPMethod.PUT,
            HTTPStatus.UNAUTHORIZED,
            exc.ApiCallFailedError,
            _UNAUTHORIZED,
        ),
        (HTTPMethod.PUT, HTTPStatus.SERVICE_UNAVAILABLE, exc.ApiCallFailedError, _5XX),
    ],
    ids=lambda v: str(v.value) if isinstance(v, HTTPStatus) else None,
)
async def test_rejected(  # the vendor rejects a request (a 4xx, but not a 401/429)
    ec2: EvohomeClient,
    method: HTTPMethod,
    status: HTTPStatus,
    expected: type[exc.ApiCallFailedError],
    reason: exc.ApiCallErrorReason,
) -> None:
    """Test a 4xx (other than a 401/429) is an ApiCallRejectedError, GET or PUT.

    Also test the reason (by status), and that the vendor's error code is its details.

    A 401 is raised only if the access token is accepted (so it is first checked, via
    userAccount): see test_v2_auth_rejected.py for when it is not.
    """

    # pre-requisite data (a valid access token)
    ec2._token_manager._access_token = _TEST_ACCESS_TOKEN
    ec2._token_manager._access_token_expires = dt.now(tz=UTC) + td(minutes=15)
    ec2._token_manager._refresh_token = _TEST_REFRESH_TOKEN

    url = "temperatureControlSystem/1234567/mode"
    payload = [{"code": "SystemModeChangeTimeUntilNotSet", "message": "..."}]

    with aioresponses() as rsp:
        if method == HTTPMethod.GET:
            rsp.get(f"{URL_BASE_V2}/{url}", status=status, payload=payload)
        else:
            rsp.put(f"{URL_BASE_V2}/{url}", status=status, payload=payload)

        is_401 = status == HTTPStatus.UNAUTHORIZED
        if is_401:  # the access token is then checked (here, it is accepted)
            rsp.get(f"{URL_BASE_V2}/userAccount", payload={})

        with pytest.raises(exc.ApiCallFailedError) as err:
            await ec2.auth.request(
                method,
                url,
                **(
                    {"json": {"systemMode": "Auto"}} if method == HTTPMethod.PUT else {}
                ),
            )

        assert type(err.value) is expected
        assert err.value.status == status
        assert err.value.reason is reason
        assert err.value.details == {"code": "SystemModeChangeTimeUntilNotSet"}

        assert (response := err.value.response) is not None  # the vendor's response
        assert response.status == status
        assert await response.json() == payload  # its body has been read
        assert len(rsp.requests) == 1 + is_401

    ec2._token_manager.clear_access_token()  # is cached; don't leak to next test


@pytest.mark.parametrize(
    ("status", "headers", "expected", "retry_after"),
    [
        (
            HTTPStatus.SERVICE_UNAVAILABLE,
            {"Retry-After": "120"},
            exc.ApiCallFailedError,
            120.0,
        ),
        (HTTPStatus.SERVICE_UNAVAILABLE, None, exc.ApiCallFailedError, None),
        (
            HTTPStatus.INTERNAL_SERVER_ERROR,
            {"Retry-After": "a while"},  # not valid
            exc.ApiCallFailedError,
            None,
        ),
        (
            HTTPStatus.BAD_REQUEST,
            {"Retry-After": "60"},
            exc.ApiCallRejectedError,
            60.0,
        ),
        (HTTPStatus.BAD_REQUEST, None, exc.ApiCallRejectedError, None),
        (HTTPStatus.TOO_MANY_REQUESTS, None, exc.ApiRateLimitExceededError, None),
    ],
    ids=["503-header", "503", "500-invalid", "400-header", "400", "429"],
)
async def test_retry_after(  # a response may have a Retry-After
    ec2: EvohomeClient,
    status: HTTPStatus,
    headers: dict[str, str] | None,
    expected: type[exc.ApiCallFailedError],
    retry_after: float | None,
) -> None:
    """Test the retry_after of an error response that is not of authentication.

    It is that of the response's Retry-After header (e.g. of a 503), else None, even
    for a 429: only a 429 of authentication has a default (DEFAULT_RETRY_AFTER).
    """

    # pre-requisite data (a valid access token)
    ec2._token_manager._access_token = _TEST_ACCESS_TOKEN
    ec2._token_manager._access_token_expires = dt.now(tz=UTC) + td(minutes=15)
    ec2._token_manager._refresh_token = _TEST_REFRESH_TOKEN

    try:
        with aioresponses() as rsp:
            rsp.get(f"{URL_BASE_V2}/userAccount", status=status, headers=headers)

            with pytest.raises(exc.ApiCallFailedError) as err:
                await ec2.auth.request(HTTPMethod.GET, "userAccount")

        assert type(err.value) is expected
        assert err.value.status == status
        assert err.value.retry_after == retry_after

    finally:
        ec2._token_manager.clear_access_token()  # is cached; don't leak to next test


@pytest.mark.parametrize(
    ("headers", "retry_after"),
    [({"Retry-After": "120"}, 120.0), (None, None)],
    ids=["header", "no-header"],
)
async def test_retry_after_of_authentication(  # e.g. a 503 of the token POST
    credentials: tuple[str, str],
    ec2: EvohomeClient,
    headers: dict[str, str] | None,
    retry_after: float | None,
) -> None:
    """Test the retry_after of a failed authentication that is not a 429."""

    # pre-requisite data (no access token)
    ec2._token_manager.clear_access_token()

    with aioresponses() as rsp:
        rsp.post(
            URL_CRED_V2,
            status=HTTPStatus.SERVICE_UNAVAILABLE,
            body="Service Unavailable",
            content_type="text/plain",
            headers=headers,
        )

        with pytest.raises(exc.AuthenticationFailedError) as err:
            await ec2.setup()  # raises at its first API call

        assert type(err.value) is exc.AuthenticationFailedError
        assert err.value.status == HTTPStatus.SERVICE_UNAVAILABLE
        assert err.value.reason is exc.ApiCallErrorReason.SERVER_ERROR
        assert err.value.retry_after == retry_after

    assert ec2._token_manager.is_token_valid() is False


async def test_response_null(
    ec2: EvohomeClient,
) -> None:
    """Test a response that is (JSON) null is an ApiCallFailedError.

    Its reason is RESPONSE_NOT_JSON, as for a response that is not JSON at all (which
    the mock cannot send, as its responses are always application/json).
    """

    # pre-requisite data (a valid access token)
    ec2._token_manager._access_token = _TEST_ACCESS_TOKEN
    ec2._token_manager._access_token_expires = dt.now(tz=UTC) + td(minutes=15)
    ec2._token_manager._refresh_token = _TEST_REFRESH_TOKEN

    try:
        with aioresponses() as rsp:
            rsp.get(f"{URL_BASE_V2}/userAccount", status=HTTPStatus.OK, payload=None)

            with pytest.raises(exc.ApiCallFailedError) as err:
                await ec2.auth.request(HTTPMethod.GET, "userAccount")

        assert type(err.value) is exc.ApiCallFailedError
        assert err.value.reason is exc.ApiCallErrorReason.RESPONSE_NOT_JSON
        assert err.value.details == {}

    finally:
        ec2._token_manager.clear_access_token()  # is cached; don't leak to next test


@pytest.mark.parametrize("body", ["{not json", b"\xff{not json"], ids=["json", "utf8"])
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (HTTPStatus.OK, exc.ApiCallErrorReason.RESPONSE_NOT_JSON),
        (HTTPStatus.INTERNAL_SERVER_ERROR, exc.ApiCallErrorReason.SERVER_ERROR),
    ],
    ids=["200", "500"],
)
async def test_response_malformed(
    ec2: EvohomeClient,
    status: HTTPStatus,
    reason: exc.ApiCallErrorReason,
    body: str | bytes,
) -> None:
    """Test a response that is application/json, but malformed, is an ApiCallFailedError.

    Its reason is RESPONSE_NOT_JSON, unless its status is an error (e.g. a 500), which
    is then its reason (as for any other body of such a response).
    """

    # pre-requisite data (a valid access token)
    ec2._token_manager._access_token = _TEST_ACCESS_TOKEN
    ec2._token_manager._access_token_expires = dt.now(tz=UTC) + td(minutes=15)
    ec2._token_manager._refresh_token = _TEST_REFRESH_TOKEN

    try:
        with aioresponses() as rsp:
            rsp.get(f"{URL_BASE_V2}/userAccount", status=status, body=body)

            with pytest.raises(exc.ApiCallFailedError) as err:
                await ec2.auth.request(HTTPMethod.GET, "userAccount")

        assert type(err.value) is exc.ApiCallFailedError
        assert err.value.reason is reason
        assert err.value.details == {}
        assert "{not json" in str(err.value)  # the body, as is

    finally:
        ec2._token_manager.clear_access_token()  # is cached; don't leak to next test


@pytest.mark.parametrize("body", ["{not json", b"\xff{not json"], ids=["json", "utf8"])
@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (HTTPStatus.OK, exc.ApiCallErrorReason.RESPONSE_NOT_JSON),
        (HTTPStatus.INTERNAL_SERVER_ERROR, exc.ApiCallErrorReason.SERVER_ERROR),
    ],
    ids=["200", "500"],
)
async def test_auth_response_malformed(
    credentials: tuple[str, str],
    ec2: EvohomeClient,
    status: HTTPStatus,
    reason: exc.ApiCallErrorReason,
    body: str | bytes,
) -> None:
    """Test an auth response that is application/json, but malformed, is as above."""

    assert ec2._token_manager.is_token_valid() is False

    with aioresponses() as rsp:
        rsp.post(URL_CRED_V2, status=status, body=body)

        with pytest.raises(exc.AuthenticationFailedError) as err:
            await ec2.setup()  # raises at its first API call

        assert type(err.value) is exc.AuthenticationFailedError
        assert err.value.reason is reason
        assert "{not json" in str(err.value)  # the body, as is

    assert ec2._token_manager.is_token_valid() is False


async def test_auth_response_invalid(
    credentials: tuple[str, str],
    ec2: EvohomeClient,
) -> None:
    """Test an auth response without an access token is AUTH_RESPONSE_INVALID."""

    assert ec2._token_manager.is_token_valid() is False

    with aioresponses() as rsp:
        rsp.post(
            URL_CRED_V2,
            status=HTTPStatus.OK,
            payload={"token_type": "bearer"},  # no access_token, etc.
        )

        with pytest.raises(exc.AuthenticationFailedError) as err:
            await ec2.setup()  # raises at its first API call

        assert type(err.value) is exc.AuthenticationFailedError
        assert err.value.reason is exc.ApiCallErrorReason.AUTH_RESPONSE_INVALID

    assert ec2._token_manager.is_token_valid() is False


async def test_good(  # good credentials
    credentials: tuple[str, str],
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test authentication flow (and authorization) with good credentials."""

    # pre-requisite data (no session_id)
    assert ec2._token_manager.is_token_valid() is False

    #
    # TEST 1: good credentials (client_id/secret) -> HTTPStatus.OK
    with aioresponses() as rsp, caplog.at_level(logging.WARNING):
        rsp.post(
            URL_CRED_V2,
            status=HTTPStatus.OK,
            payload={
                "access_token": _TEST_ACCESS_TOKEN,
                "token_type": "bearer",
                "expires_in": 1799,
                "refresh_token": _TEST_REFRESH_TOKEN,
                # "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",  # optional
            },
        )

        with pytest.raises(exc.ApiCallFailedError) as err:
            await ec2.setup()  # raises at its first API call

        assert type(err.value) is exc.ApiConnectionFailedError
        assert err.value.status is None  # Connection refused
        assert err.value.reason is exc.ApiCallErrorReason.CONNECTION_FAILED
        assert err.value.response is None  # there was no response
        assert err.value.retry_after is None
        assert caplog.record_tuples == []  # the hint is logged at DEBUG
        assert len(rsp.requests) == 2  # noqa: PLR2004

        # response 0: Successful authentication
        rsp.assert_called_with(POST_CREDS[0], POST_CREDS[1], **POST_CREDS[2])

        # response 1: Connection refused (as no response provided by us)
        rsp.assert_called_with(GET_ACCOUNT[0], GET_ACCOUNT[1], **GET_ACCOUNT[2])

    assert ec2._token_manager.is_token_valid() is True
