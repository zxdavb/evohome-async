"""Test the vendor's v1 authentication: the session POST, and the id it gives.

  POST /session  (https://tccna.resideo.com/WebAPI/api/session)

The POST is form-encoded (so its keys are as given): applicationId (the vendor's id of
this application), username and password. It is answered 200 with a session id (a
GUID), and the user's account:
  {"sessionId": "BE5F40A6-...", "userInfo": {"userID": 2263181, ...}}

The session id is then sent as the sessionId header of every other request. Only the
POST is rate-limited: GETs (e.g. of accountInfo) were not, at about 35 a second for 600
requests (probed 2026-11-13). Its
lifetime is not documented, but has been seen to be 15 minutes (the client assumes so).

A failed POST is a 401 for bad credentials, and a 429 for too many attempts (e.g. a 5th
within a second; without a Retry-After header), each with a list of errors (unlike the
v2 API's OAuth2 error), e.g.:
  [{"code": "EmailOrPasswordIncorrect",
    "message": "The email or password provided is incorrect."}]
  [{"code": "TooManyRequests",
    "message": "Request count limitation exceeded, please try again later."}]

A bad (or expired) session id is a 401 (without the full stop of the v2 API's):
  [{"code": "Unauthorized", "message": "Unauthorized"}]

A session id is fetched only when there is no valid one, and concurrent callers share
one fetch (and its failure). The client's re-authenticating when a session id is
rejected is tested in test_reauth.py.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime as dt, timedelta as td
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final
from unittest.mock import AsyncMock, patch

import pytest

from _evohome.const import HINT_BAD_CREDS, HINT_CHECK_NETWORK
from _evohome.exceptions import DEFAULT_RETRY_AFTER
from evohomeasync import (
    ApiCallErrorReason,
    ApiCallFailedError,
    ApiConnectionFailedError,
    ApiRateLimitExceededError,
    AuthConnectionFailedError,
    AuthenticationFailedError,
    AuthRateLimitExceededError,
    BadUserCredentialsError,
)
from evohomeasync.auth import _APPLICATION_ID, _SESSION_ID_LIFETIME, Auth
from evohomeasync.main import SCH_GET_ACCOUNT_INFO
from evohomeasync.schemas import TccFailureCode
from tests.const import (
    HEADERS_BASE,
    HEADERS_CRED_V1,
    TEST_PASSWORD,
    TEST_USERNAME,
    URL_BASE_V1,
    URL_CRED_V1,
)
from tests.restful.helpers import key, yield_to_others

from .vendor import SESSION, USR_ID, USR_INFO

if TYPE_CHECKING:
    import aiohttp
    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync.schemas import TccFailureResponseT, TccSessionResponseT
    from tests.aioresponses import AioResponses
    from tests.managers import SessionManager


_NOW: Final = "2026-11-13T12:00:00+00:00"

# the form of the POST
_CREDENTIALS: Final = {
    "applicationId": _APPLICATION_ID,
    "username": TEST_USERNAME,
    "password": TEST_PASSWORD,
}

# what the session manager logs (at DEBUG) before each POST
_LOG_FETCHING: Final = ("evohomeasync.auth", logging.DEBUG, "Fetching session_id...")
_LOG_AUTHENTICATING: Final = (
    "evohomeasync.auth",
    logging.DEBUG,
    " - authenticating with client_id/secret",
)

# provenance: probed 2026-11-13
_EMAIL_OR_PASSWORD_INCORRECT: Final[list[TccFailureResponseT]] = [
    {
        "code": TccFailureCode.EMAIL_OR_PASSWORD_INCORRECT,
        "message": "The email or password provided is incorrect.",
    }
]
_TOO_MANY_REQUESTS: Final[list[TccFailureResponseT]] = [
    {
        "code": TccFailureCode.TOO_MANY_REQUESTS,
        "message": "Request count limitation exceeded, please try again later.",
    }
]


async def test_session(
    session_manager: SessionManager,
    mock: AioResponses,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The POST of good credentials is a 200, with a session id (and userInfo).

    Nothing is logged above DEBUG, other than (once) that the user has not accepted
    the latest EULA (as is so of this userInfo).
    """

    freezer.move_to(_NOW)
    session_manager.clear_session_id()

    mock.post(URL_CRED_V1, payload=SESSION)

    with caplog.at_level(logging.INFO):
        await session_manager.fetch_session_id()

    mock.assert_called_once_with(
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )

    assert session_manager.session_id == SESSION["sessionId"]
    assert session_manager.session_id_expires == (
        dt.fromisoformat(_NOW) + _SESSION_ID_LIFETIME
    )

    assert SESSION["userInfo"]["latestEulaAccepted"] is False
    assert caplog.record_tuples == [
        (
            "evohomeasync.auth",
            logging.INFO,
            "The latest EULA has not been accepted by the user",
        )
    ]


async def test_session_lifetime(
    session_manager: SessionManager,
    mock: AioResponses,
    freezer: FrozenDateTimeFactory,
) -> None:
    """get_session_id() POSTs only if there is no valid session id (it lasts 15 min)."""

    freezer.move_to(_NOW)
    session_manager.clear_session_id()
    assert session_manager.is_session_valid() is False

    mock.post(URL_CRED_V1, payload=SESSION)

    assert await session_manager.get_session_id() == SESSION["sessionId"]

    mock.assert_called_once_with(
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )
    assert session_manager.is_session_valid() is True

    # some time has passed, but the session id is still valid: so there is no POST
    mock.requests.clear()
    freezer.tick(td(minutes=10))

    assert await session_manager.get_session_id() == SESSION["sessionId"]
    assert not mock.requests

    # the session id has expired: so there is another POST, for another session id
    freezer.tick(td(minutes=5))
    assert session_manager.is_session_valid() is False

    session: TccSessionResponseT = {
        "sessionId": "C0FFEE00-1234-1234-1234-A708947D6399",
        "userInfo": SESSION["userInfo"],
    }
    mock.post(URL_CRED_V1, payload=session)

    assert await session_manager.get_session_id() == session["sessionId"]

    mock.assert_called_once_with(
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )
    assert session_manager.is_session_valid() is True

    session_manager.clear_session_id()
    assert session_manager.is_session_valid() is False


async def test_session_fetched_by_request(
    session_manager: SessionManager,
    client_session: aiohttp.ClientSession,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A request without a valid session id first POSTs for one, then sends it.

    Nothing is logged at WARNING (or above).
    """

    auth = Auth(session_manager, client_session)
    session_manager.clear_session_id()

    mock.post(URL_CRED_V1, payload=SESSION)
    mock.get(f"{URL_BASE_V1}/accountInfo", payload=USR_INFO)

    with caplog.at_level(logging.WARNING):
        await auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    assert list(mock.requests) == [  # in this order
        key(HTTPMethod.POST, URL_CRED_V1),
        key(HTTPMethod.GET, f"{URL_BASE_V1}/accountInfo"),
    ]
    mock.assert_called_with(
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )
    mock.assert_called_with(
        f"{URL_BASE_V1}/accountInfo",
        HTTPMethod.GET,
        headers=HEADERS_BASE | {"sessionId": SESSION["sessionId"]},
        json=None,
    )

    assert session_manager.is_session_valid() is True
    assert caplog.record_tuples == []


async def test_session_invalid(
    session_manager: SessionManager,
    client_session: aiohttp.ClientSession,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Bad user credentials are a 401 (EmailOrPasswordIncorrect).

    So the request that needed the session id (here, of accountInfo) is not sent, and
    the error is raised as is. A hint (to check the username/password) is logged at
    DEBUG.
    """

    auth = Auth(session_manager, client_session)
    session_manager.clear_session_id()

    body = _EMAIL_OR_PASSWORD_INCORRECT
    mock.post(URL_CRED_V1, status=HTTPStatus.UNAUTHORIZED, payload=body)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(BadUserCredentialsError) as err,
    ):
        await auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    mock.assert_called_once_with(  # so no GET
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )

    assert err.value.status == HTTPStatus.UNAUTHORIZED
    assert err.value.reason is ApiCallErrorReason.CREDENTIALS_INVALID
    assert err.value.details == {"code": TccFailureCode.EMAIL_OR_PASSWORD_INCORRECT}
    assert err.value.errors == tuple(body)
    assert session_manager.session_id == ""

    assert caplog.record_tuples == [
        _LOG_FETCHING,
        _LOG_AUTHENTICATING,
        ("evohomeasync.auth", logging.DEBUG, HINT_BAD_CREDS),
    ]


@pytest.mark.parametrize(
    ("headers", "retry_after"),
    [
        pytest.param(None, DEFAULT_RETRY_AFTER, id="without_retry_after"),
        pytest.param({"Retry-After": "120"}, 120, id="with_retry_after"),
    ],
)
async def test_session_rate_limited(
    session_manager: SessionManager,
    mock: AioResponses,
    headers: dict[str, str] | None,
    retry_after: float,
) -> None:
    """Too many attempts are a 429 (TooManyRequests).

    As probed (2026-11-13, with the user's real credentials): 4 sessions were given, and
    the 5th POST (all within a second) was a 429, without a Retry-After header. Half an
    hour later, the limit had lifted: 6 were given, and the 7th was a 429. Another
    429 (20:55Z) had lifted 15 minutes later (the client's default retry_after).

    So its retry_after is that default, unless the 429 has a Retry-After header (none
    has had one, but a client would honour it).
    """

    session_manager.clear_session_id()

    body = _TOO_MANY_REQUESTS
    mock.post(
        URL_CRED_V1, status=HTTPStatus.TOO_MANY_REQUESTS, payload=body, headers=headers
    )

    with pytest.raises(AuthRateLimitExceededError) as err:
        await session_manager.fetch_session_id()

    mock.assert_called_once_with(
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )

    assert isinstance(err.value, ApiRateLimitExceededError)
    assert err.value.status == HTTPStatus.TOO_MANY_REQUESTS
    assert err.value.reason is ApiCallErrorReason.RATE_LIMITED
    assert err.value.details == {"code": TccFailureCode.TOO_MANY_REQUESTS}
    assert err.value.errors == tuple(body)
    assert err.value.retry_after == retry_after
    assert session_manager.session_id == ""


async def test_session_response_invalid(
    session_manager: SessionManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A 200 without all of a (valid) session is an AuthenticationFailedError.

    Its message does not have the response, as that may include a session id (it is
    logged at debug level, but redacted).
    """

    session_manager.clear_session_id()

    # there is a session id, but no (valid) user info
    mock.post(URL_CRED_V1, payload={"sessionId": "SECRET-ID", "userInfo": None})

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AuthenticationFailedError) as err,
    ):
        await session_manager.fetch_session_id()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.status is None  # the request did not fail
    assert err.value.reason is ApiCallErrorReason.AUTH_RESPONSE_INVALID
    assert "SECRET-ID" not in err.value.message
    assert "SECRET-ID" not in caplog.text
    assert "{'sessionId': <str>, 'userInfo': None}" in caplog.text
    assert session_manager.session_id == ""


async def test_session_timeout(
    session_manager: SessionManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A timeout of the POST is an AuthConnectionFailedError (not a TimeoutError).

    So it is both an AuthenticationFailedError and an ApiConnectionFailedError. A total
    timeout of an aiohttp request (e.g. ClientTimeout(total=...)) is a TimeoutError that
    is not an aiohttp.ClientError (unlike its socket timeouts, ServerTimeoutError): it
    is a failure to get a reply, like a ClientConnectionError. A hint (to check the
    network) is logged at DEBUG.
    """

    session_manager.clear_session_id()

    timeout = TimeoutError()
    mock.post(URL_CRED_V1, exception=timeout)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AuthenticationFailedError) as err,
    ):
        await session_manager.fetch_session_id()

    assert type(err.value) is AuthConnectionFailedError
    assert isinstance(err.value, ApiConnectionFailedError)
    assert err.value.reason is ApiCallErrorReason.CONNECTION_FAILED
    assert err.value.status is None  # there was no response
    assert err.value.__cause__ is timeout
    assert str(err.value).endswith(": TimeoutError")  # str(TimeoutError()) is ''
    assert session_manager.session_id == ""

    assert caplog.record_tuples == [
        _LOG_FETCHING,
        _LOG_AUTHENTICATING,
        ("evohomeasync.auth", logging.DEBUG, HINT_CHECK_NETWORK),
    ]


async def test_session_concurrent_failure(
    session_manager: SessionManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Concurrent callers of get_session_id() share a failed POST (so its hint too).

    A failure is shared only with the callers queued behind it, not with later ones.
    """

    session_manager.clear_session_id()

    body = _EMAIL_OR_PASSWORD_INCORRECT
    mock.post(
        URL_CRED_V1,
        status=HTTPStatus.UNAUTHORIZED,
        payload=body,
        callback=yield_to_others,  # so the other callers queue behind the first
    )

    with (
        caplog.at_level(logging.DEBUG),  # the hint is logged at DEBUG
        patch.object(
            session_manager, "save_session_id", new_callable=AsyncMock
        ) as save,
    ):
        results = await asyncio.gather(
            *(session_manager.get_session_id() for _ in range(5)),
            return_exceptions=True,
        )

    assert all(isinstance(r, BadUserCredentialsError) for r in results)
    mock.assert_called_once_with(  # i.e. only one POST
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )
    save.assert_not_awaited()
    assert [r.message for r in caplog.records].count(HINT_BAD_CREDS) == 1

    # a later caller POSTs again
    mock.requests.clear()
    mock.post(URL_CRED_V1, status=HTTPStatus.UNAUTHORIZED, payload=body)

    with pytest.raises(BadUserCredentialsError):
        await session_manager.get_session_id()

    mock.assert_called_once_with(
        URL_CRED_V1, HTTPMethod.POST, headers=HEADERS_CRED_V1, data=_CREDENTIALS
    )
    assert session_manager.is_session_valid() is False


async def test_session_id(
    session_manager: SessionManager,
    client_session: aiohttp.ClientSession,
    mock: AioResponses,
) -> None:
    """The session id is sent as the sessionId header of every (other) request."""

    auth = Auth(session_manager, client_session)

    mock.get(f"{URL_BASE_V1}/accountInfo", payload=USR_INFO)

    result = await auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    mock.assert_called_once_with(
        f"{URL_BASE_V1}/accountInfo",
        HTTPMethod.GET,
        headers=HEADERS_BASE | {"sessionId": session_manager.session_id},
        json=None,
    )
    assert result["user_id"] == USR_ID


async def test_session_id_invalid(
    session_manager: SessionManager,
    client_session: aiohttp.ClientSession,
    mock: AioResponses,
) -> None:
    """A bad (or expired) session id is a 401 (Unauthorized, 'Unauthorized').

    The client then fetches another session id (once), and makes the request again: if
    that is a 401 too, it is an ApiCallFailedError (not an AuthenticationFailedError).
    """

    auth = Auth(session_manager, client_session)
    old_session_id = session_manager.session_id

    body: list[TccFailureResponseT] = [
        {"code": TccFailureCode.UNAUTHORIZED, "message": "Unauthorized"}
    ]
    mock.get(f"{URL_BASE_V1}/accountInfo", status=HTTPStatus.UNAUTHORIZED, payload=body)
    mock.post(URL_CRED_V1, payload=SESSION)
    mock.get(f"{URL_BASE_V1}/accountInfo", status=HTTPStatus.UNAUTHORIZED, payload=body)

    with pytest.raises(ApiCallFailedError) as err:
        await auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    gets = mock.requests[key(HTTPMethod.GET, f"{URL_BASE_V1}/accountInfo")]
    assert [g.kwargs["headers"]["sessionId"] for g in gets] == [
        old_session_id,
        SESSION["sessionId"],
    ]

    assert not isinstance(err.value, AuthenticationFailedError)
    assert err.value.status == HTTPStatus.UNAUTHORIZED
    assert err.value.reason is ApiCallErrorReason.UNAUTHORIZED
    assert err.value.details == {"code": TccFailureCode.UNAUTHORIZED}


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
async def test_auth_response_malformed(
    session_manager: SessionManager,
    mock: AioResponses,
    *,
    status: HTTPStatus,
    err_status: HTTPStatus | None,
    reason: ApiCallErrorReason,
    body: str | bytes,
) -> None:
    """A POST answered as application/json, but malformed, is an AuthenticationFailedError.

    E.g. a body that is not JSON, or not UTF-8. Its reason is RESPONSE_NOT_JSON (it has
    no status, as the request did not fail), unless the request failed (e.g. a 500),
    which is then its reason (as for any other body).
    """

    session_manager.clear_session_id()

    mock.post(URL_CRED_V1, status=status, body=body)

    with pytest.raises(AuthenticationFailedError) as err:
        await session_manager.fetch_session_id()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.status == err_status
    assert err.value.reason is reason
    assert err.value.details == {}  # there is no code, as there is no JSON
    assert "not json" not in err.value.message  # the body can't be redacted
    assert session_manager.session_id == ""


@pytest.mark.parametrize(
    ("body", "type_"),
    [('["SECRET"]', "list"), ('"SECRET"', "str"), ("123", "int")],
    ids=["list", "str", "int"],
)
async def test_auth_response_not_object(
    session_manager: SessionManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    *,
    body: str,
    type_: str,
) -> None:
    """A 200 whose JSON is not an object is an AuthenticationFailedError.

    Its message has only the type of the JSON, as that can't be redacted.
    """

    session_manager.clear_session_id()

    mock.post(URL_CRED_V1, body=body)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AuthenticationFailedError) as err,
    ):
        await session_manager.fetch_session_id()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.status is None  # the request did not fail
    assert err.value.reason is ApiCallErrorReason.AUTH_RESPONSE_INVALID
    assert err.value.message == (
        f"Authenticator response is invalid: it is not a JSON object: <{type_}>"
    )
    assert "SECRET" not in caplog.text
    assert session_manager.session_id == ""
