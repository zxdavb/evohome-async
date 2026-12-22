"""Test the vendor's v2 authentication: the token POST, and the bearer it gives.

  POST https://tccna.resideo.com/Auth/OAuth/Token  (off the base URL)

The POST is form-encoded (so its keys are as given, not camelCase), with a Basic
Authorization header (of the vendor's application id). Its scope is always
"EMEA-V1-Basic EMEA-V1-Anonymous". There are two grants:
  - password:       grant_type=password, scope, Username, Password
  - refresh token:  grant_type=refresh_token, scope, refresh_token

Either is answered 200 with a token, whose keys (unlike the rest of the API) are
snake_case, as per OAuth2:
  {"access_token": "...", "token_type": "bearer", "expires_in": 1799,
   "refresh_token": "...", "scope": "EMEA-V1-Basic EMEA-V1-Anonymous"}
(scope is not always present). The access token is then sent as the Authorization
header of every other request: "bearer {access_token}".

A failed POST is a 400 for bad credentials (a bad password, or a bad or expired
refresh token), and a 429 for too many attempts (without a Retry-After header), with
an OAuth2 error, e.g.:
  {"error": "invalid_grant"}, {"error": "attempt_limit_exceeded"}

Only these POSTs are rate-limited: GETs (e.g. of userAccount, with a valid token) were
not, at about 70 a second for 5,000 requests (probed 2026-11-13).

A bad (or expired) access token is a 401, whose message differs from that of a 401
for an id that is not the user's ("You are not allowed to perform this action."):
  [{"code": "Unauthorized", "message": "Unauthorized."}]

The client's handling of a rejected token (re-authenticating, and making the request
again) is tested in test_reauth.py.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final
from unittest.mock import AsyncMock, patch

import pytest

from _evohome.const import HINT_BAD_CREDS
from _evohome.helpers import redact_to_types
from evohomeasync2 import (
    ApiCallErrorReason,
    ApiConnectionFailedError,
    ApiRateLimitExceededError,
    AuthConnectionFailedError,
    AuthenticationFailedError,
    AuthRateLimitExceededError,
    BadUserCredentialsError,
)
from evohomeasync2.auth import Auth
from evohomeasync2.main import SCH_USR_ACCOUNT
from evohomeasync2.schemas.const import TccOAuthError
from tests.const import (
    HEADERS_BASE,
    HEADERS_CRED_V2,
    TEST_PASSWORD,
    TEST_USERNAME,
    URL_BASE_V2,
    URL_CRED_V2,
)
from tests.managers import TokenManager
from tests.restful.helpers import key, yield_to_others

from .vendor import TOKEN, USR_ACCOUNT, USR_ID

if TYPE_CHECKING:
    import aiohttp
    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2.schemas.account import TccOAuthErrorResponseT
    from tests.aioresponses import AioResponses


_NOW: Final = "2026-11-13T12:00:00+00:00"

_OLD_REFRESH: Final = "-- refresh token --"  # the one the client holds

_INVALID_GRANT: Final[TccOAuthErrorResponseT] = {"error": TccOAuthError.INVALID_GRANT}

_ATTEMPT_LIMIT_EXCEEDED: Final[TccOAuthErrorResponseT] = {
    "error": TccOAuthError.ATTEMPT_LIMIT_EXCEEDED
}

# the form of each grant, as POSTed
_PASSWORD_GRANT: Final = {
    "grant_type": "password",
    "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
    "Username": TEST_USERNAME,
    "Password": TEST_PASSWORD,
}
_REFRESH_GRANT: Final = {
    "grant_type": "refresh_token",
    "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
    "refresh_token": _OLD_REFRESH,
}

# the token manager's log records (its logger is that of evohomeasync2.auth)
_LOGGER: Final = "evohomeasync2.auth"
_LOG_FETCHING: Final = (_LOGGER, logging.DEBUG, "Fetching access_token...")
_LOG_REFRESH: Final = (
    _LOGGER,
    logging.DEBUG,
    " - authenticating with the refresh_token",
)
_LOG_REFRESH_INVALID: Final = (_LOGGER, logging.DEBUG, "Expired/invalid refresh_token")
_LOG_PASSWORD: Final = (
    _LOGGER,
    logging.DEBUG,
    " - authenticating with client_id/secret",
)


def _clear_tokens(
    manager: TokenManager,
    *,
    refresh_token: str = "",
) -> None:
    """Expire the access token, and set (or clear) the refresh token."""

    manager.import_access_token(
        {
            "access_token": "",
            "access_token_expires": dt.min.replace(tzinfo=UTC).isoformat(),
            "refresh_token": refresh_token,
        }
    )


async def test_password_grant(
    token_manager: TokenManager,
    mock: AioResponses,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Without a refresh token, the client POSTs the password grant (it is a 200)."""

    freezer.move_to(_NOW)
    _clear_tokens(token_manager)

    mock.post(URL_CRED_V2, payload=TOKEN)

    await token_manager.fetch_access_token()

    mock.assert_called_once_with(
        URL_CRED_V2, HTTPMethod.POST, headers=HEADERS_CRED_V2, data=_PASSWORD_GRANT
    )

    assert token_manager.access_token == TOKEN["access_token"]
    assert token_manager.refresh_token == TOKEN["refresh_token"]
    assert token_manager.access_token_expires == dt.fromisoformat(_NOW) + td(
        seconds=1799
    )


async def test_password_grant_first(
    credentials: tuple[str, str],
    client_session: aiohttp.ClientSession,
    mock: AioResponses,
) -> None:
    """A new token manager (it has imported no tokens) POSTs the password grant."""

    token_manager = TokenManager(*credentials, client_session)

    mock.post(URL_CRED_V2, payload=TOKEN)

    assert await token_manager.get_access_token() == TOKEN["access_token"]

    mock.assert_called_once_with(
        URL_CRED_V2, HTTPMethod.POST, headers=HEADERS_CRED_V2, data=_PASSWORD_GRANT
    )


async def test_refresh_grant(
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """With a refresh token, the client POSTs the refresh grant (it is a 200)."""

    _clear_tokens(token_manager, refresh_token=_OLD_REFRESH)

    mock.post(URL_CRED_V2, payload=TOKEN)

    await token_manager.fetch_access_token()

    mock.assert_called_once_with(
        URL_CRED_V2, HTTPMethod.POST, headers=HEADERS_CRED_V2, data=_REFRESH_GRANT
    )

    assert token_manager.access_token == TOKEN["access_token"]
    assert token_manager.refresh_token == TOKEN["refresh_token"]


async def test_get_access_token(
    token_manager: TokenManager,
    mock: AioResponses,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The client POSTs a grant only when its access token has expired.

    Then, it uses the refresh token that it was given with that access token.
    """

    freezer.move_to(_NOW)
    _clear_tokens(token_manager)

    mock.post(URL_CRED_V2, payload=TOKEN)

    assert await token_manager.get_access_token() == TOKEN["access_token"]
    mock.assert_called_once_with(
        URL_CRED_V2, HTTPMethod.POST, headers=HEADERS_CRED_V2, data=_PASSWORD_GRANT
    )

    # the access token is still valid (it expires after 1799 s), so is not fetched
    freezer.tick(td(minutes=10))
    mock.requests.clear()

    assert await token_manager.get_access_token() == TOKEN["access_token"]
    assert not mock.requests

    # the access token has expired, so it is fetched with the refresh token
    freezer.tick(td(minutes=20))
    assert token_manager.is_token_valid() is False

    mock.post(URL_CRED_V2, payload=TOKEN)

    assert await token_manager.get_access_token() == TOKEN["access_token"]
    mock.assert_called_once_with(
        URL_CRED_V2,
        HTTPMethod.POST,
        headers=HEADERS_CRED_V2,
        data=_REFRESH_GRANT | {"refresh_token": TOKEN["refresh_token"]},
    )

    token_manager.clear_access_token()
    assert token_manager.is_token_valid() is False


async def test_refresh_grant_invalid(
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A bad (or expired) refresh token is a 400 (invalid_grant).

    The client then falls back to the password grant. The refresh token is not one of
    the user's credentials, so this is not a BadUserCredentialsError (and there is no
    hint to check them).
    """

    _clear_tokens(token_manager, refresh_token=_OLD_REFRESH)

    mock.post(URL_CRED_V2, status=HTTPStatus.BAD_REQUEST, payload=_INVALID_GRANT)
    mock.post(URL_CRED_V2, payload=TOKEN)

    with caplog.at_level(logging.DEBUG):  # the hint would be logged at DEBUG
        await token_manager.fetch_access_token()

    posts = mock.requests[key(HTTPMethod.POST, URL_CRED_V2)]
    assert [p.kwargs["data"] for p in posts] == [_REFRESH_GRANT, _PASSWORD_GRANT]
    assert all(p.kwargs["headers"] == HEADERS_CRED_V2 for p in posts)
    assert token_manager.access_token == TOKEN["access_token"]

    assert caplog.record_tuples[:4] == [
        _LOG_FETCHING,
        _LOG_REFRESH,
        _LOG_REFRESH_INVALID,
        _LOG_PASSWORD,
    ]
    assert HINT_BAD_CREDS not in [r.message for r in caplog.records]


async def test_password_grant_invalid(
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Bad user credentials are a 400 (invalid_grant): a BadUserCredentialsError.

    An OAuth error is a dict (not a list), so the error has its code, but no errors.
    """

    _clear_tokens(token_manager)

    mock.post(URL_CRED_V2, status=HTTPStatus.BAD_REQUEST, payload=_INVALID_GRANT)

    with (
        caplog.at_level(logging.DEBUG),  # the hint is logged at DEBUG
        pytest.raises(BadUserCredentialsError) as err,
    ):
        await token_manager.fetch_access_token()

    mock.assert_called_once_with(
        URL_CRED_V2, HTTPMethod.POST, headers=HEADERS_CRED_V2, data=_PASSWORD_GRANT
    )

    assert err.value.status == HTTPStatus.BAD_REQUEST
    assert err.value.reason is ApiCallErrorReason.CREDENTIALS_INVALID
    assert err.value.details == {"code": TccOAuthError.INVALID_GRANT}
    assert err.value.errors == ()
    assert err.value.response is not None  # of the error it wraps
    assert err.value.response.status == HTTPStatus.BAD_REQUEST
    assert token_manager.access_token == ""

    assert caplog.record_tuples == [
        _LOG_FETCHING,
        _LOG_PASSWORD,
        (_LOGGER, logging.DEBUG, HINT_BAD_CREDS),
    ]


async def test_password_grant_invalid_concurrently(
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Concurrent callers share one (failed) POST, but later callers POST again."""

    _clear_tokens(token_manager)

    mock.post(
        URL_CRED_V2,
        status=HTTPStatus.BAD_REQUEST,
        payload=_INVALID_GRANT,
        callback=yield_to_others,  # so the other callers queue behind the first
    )

    with (
        caplog.at_level(logging.DEBUG),  # the hint is logged at DEBUG
        patch.object(
            token_manager, "save_access_token", new_callable=AsyncMock
        ) as save,
    ):
        results = await asyncio.gather(
            *(token_manager.get_access_token() for _ in range(5)),
            return_exceptions=True,
        )

        assert all(isinstance(r, BadUserCredentialsError) for r in results)
        assert len(mock.requests[key(HTTPMethod.POST, URL_CRED_V2)]) == 1
        save.assert_not_awaited()
        assert [r.message for r in caplog.records].count(HINT_BAD_CREDS) == 1

        # a failure is shared only with the callers queued behind it, not later ones
        mock.post(URL_CRED_V2, status=HTTPStatus.BAD_REQUEST, payload=_INVALID_GRANT)

        with pytest.raises(BadUserCredentialsError):
            await token_manager.get_access_token()

    posts = mock.requests[key(HTTPMethod.POST, URL_CRED_V2)]
    assert [p.kwargs["data"] for p in posts] == [
        _PASSWORD_GRANT,
        _PASSWORD_GRANT,
    ]  # 2 POSTs
    assert token_manager.is_token_valid() is False


@pytest.mark.parametrize(
    ("headers", "retry_after"),
    [
        (None, 900.0),  # the default, as the vendor's 429s have been (no header)
        ({"Retry-After": "120"}, 120.0),  # as delay-seconds
        ({"Retry-After": "Fri, 13 Nov 2026 12:02:00 GMT"}, 120.0),  # as HTTP-date
        ({"Retry-After": "Fri, 13 Nov 2026 12:02:00 -0000"}, 120.0),  # (is also UTC)
        ({"Retry-After": "a while"}, 900.0),  # not valid, so the default
    ],
    ids=["no-header", "delay-seconds", "http-date", "http-date-0000", "invalid"],
)
async def test_password_grant_rate_limited(
    token_manager: TokenManager,
    mock: AioResponses,
    freezer: FrozenDateTimeFactory,
    headers: dict[str, str] | None,
    retry_after: float,
) -> None:
    """Too many attempts are a 429 (attempt_limit_exceeded), without a Retry-After.

    As probed (2026-11-13, with the user's real credentials), after a day of tests: its
    content type was "application/json;charset=UTF-8", and it had no Retry-After header
    (so the client cannot say when to try again). Half an hour later, the limit had
    lifted: 6 tokens were given (within 1.5s), and the 7th POST was a 429. Another 429
    (20:55Z) had lifted 15 minutes later (the client's default retry_after).

    Were it to have a (valid) Retry-After header, the client would use it.
    """

    freezer.move_to(_NOW)
    _clear_tokens(token_manager)

    mock.post(
        URL_CRED_V2,
        status=HTTPStatus.TOO_MANY_REQUESTS,
        payload=_ATTEMPT_LIMIT_EXCEEDED,
        headers=headers,
    )

    with pytest.raises(AuthRateLimitExceededError) as err:
        await token_manager.fetch_access_token()

    mock.assert_called_once_with(
        URL_CRED_V2, HTTPMethod.POST, headers=HEADERS_CRED_V2, data=_PASSWORD_GRANT
    )

    assert isinstance(err.value, ApiRateLimitExceededError)
    assert isinstance(err.value, AuthenticationFailedError)

    assert err.value.status == HTTPStatus.TOO_MANY_REQUESTS
    assert err.value.reason is ApiCallErrorReason.RATE_LIMITED
    assert err.value.details == {"code": TccOAuthError.ATTEMPT_LIMIT_EXCEEDED}
    assert err.value.retry_after == retry_after
    assert token_manager.is_token_valid() is False


@pytest.mark.parametrize(
    ("headers", "retry_after"),
    [({"Retry-After": "120"}, 120.0), (None, None)],
    ids=["header", "no-header"],
)
async def test_password_grant_server_error(
    token_manager: TokenManager,
    mock: AioResponses,
    headers: dict[str, str] | None,
    retry_after: float | None,
) -> None:
    """A failed POST that is not a 429 (e.g. a 503, as plain text) has no default retry.

    It is an AuthenticationFailedError, whose retry_after is that of its Retry-After
    header, if any (only a 429 has a default: DEFAULT_RETRY_AFTER).
    """

    _clear_tokens(token_manager)

    mock.post(
        URL_CRED_V2,
        status=HTTPStatus.SERVICE_UNAVAILABLE,
        body="Service Unavailable",
        content_type="text/plain",
        headers=headers,
    )

    with pytest.raises(AuthenticationFailedError) as err:
        await token_manager.fetch_access_token()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.status == HTTPStatus.SERVICE_UNAVAILABLE
    assert err.value.reason is ApiCallErrorReason.SERVER_ERROR
    assert err.value.retry_after == retry_after
    assert token_manager.is_token_valid() is False


async def test_password_grant_timeout(
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """A timeout of the POST is an AuthConnectionFailedError (not a TimeoutError).

    So it is both an AuthenticationFailedError and an ApiConnectionFailedError. (A
    total timeout of an aiohttp request is a TimeoutError, which is not an
    aiohttp.ClientError, unlike its socket timeouts.)
    """

    _clear_tokens(token_manager)

    timeout = TimeoutError()
    mock.post(URL_CRED_V2, exception=timeout)

    with pytest.raises(AuthenticationFailedError) as err:
        await token_manager.fetch_access_token()

    assert type(err.value) is AuthConnectionFailedError
    assert isinstance(err.value, ApiConnectionFailedError)
    assert err.value.reason is ApiCallErrorReason.CONNECTION_FAILED
    assert err.value.status is None  # there was no response
    assert err.value.__cause__ is timeout
    assert str(err.value).endswith(": TimeoutError")  # str(TimeoutError()) is ''


@pytest.mark.parametrize(
    "payload",
    [
        {"token_type": "bearer"},
        {k: v for k, v in TOKEN.items() if k != "access_token"},
        {k: v for k, v in TOKEN.items() if k != "expires_in"},
        {k: v for k, v in TOKEN.items() if k != "refresh_token"},
        TOKEN | {"access_token": None},
        TOKEN | {"expires_in": "1799"},
        TOKEN | {"refresh_token": None},
    ],
    ids=[
        "none",
        "no-access_token",
        "no-expires_in",
        "no-refresh_token",
        "bad-access_token",
        "bad-expires_in",
        "bad-refresh_token",
    ],
)
async def test_password_grant_token_invalid(
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    payload: dict[str, object],
) -> None:
    """A 200 without all of a (valid) token is an AuthenticationFailedError.

    Its reason is AUTH_RESPONSE_INVALID (and the response is logged as invalid).
    """

    _clear_tokens(token_manager)

    mock.post(URL_CRED_V2, payload=payload)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AuthenticationFailedError) as err,
    ):
        await token_manager.fetch_access_token()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.reason is ApiCallErrorReason.AUTH_RESPONSE_INVALID
    assert token_manager.is_token_valid() is False

    assert "payload may be invalid" in caplog.text
    assert redact_to_types(payload) in caplog.text  # so it can be debugged

    for secret in (TOKEN["access_token"], TOKEN["refresh_token"]):
        assert str(secret) not in err.value.message
        assert str(secret) not in caplog.text


async def test_password_grant_null(
    token_manager: TokenManager,
    mock: AioResponses,
) -> None:
    """A 200 whose JSON is null is an AuthenticationFailedError (RESPONSE_NOT_JSON)."""

    _clear_tokens(token_manager)

    mock.post(URL_CRED_V2, body="null")

    with pytest.raises(AuthenticationFailedError, match="response is null") as err:
        await token_manager.fetch_access_token()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.reason is ApiCallErrorReason.RESPONSE_NOT_JSON
    assert token_manager.is_token_valid() is False


async def test_bearer(
    token_manager: TokenManager,
    client_session: aiohttp.ClientSession,
    mock: AioResponses,
) -> None:
    """The access token is sent as the bearer of every (other) request.

    Auth.get() returns the response with its keys in snake_case (so its schema is the
    client's, not the vendor's).
    """

    auth = Auth(token_manager, client_session)

    mock.get(f"{URL_BASE_V2}/userAccount", payload=USR_ACCOUNT)

    result = await auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    mock.assert_called_once_with(
        f"{URL_BASE_V2}/userAccount",
        HTTPMethod.GET,
        headers=HEADERS_BASE
        | {"Authorization": f"bearer {token_manager.access_token}"},
        json=None,
    )
    assert result["user_id"] == USR_ID


async def test_bearer_fetched(
    token_manager: TokenManager,
    client_session: aiohttp.ClientSession,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without a valid access token, the client fetches one before the request."""

    _clear_tokens(token_manager)

    auth = Auth(token_manager, client_session)

    mock.post(URL_CRED_V2, payload=TOKEN)
    mock.get(f"{URL_BASE_V2}/userAccount", payload=USR_ACCOUNT)

    with caplog.at_level(logging.WARNING):
        await auth.get("userAccount", schema=SCH_USR_ACCOUNT)

    assert list(mock.requests) == [  # in this order
        key(HTTPMethod.POST, URL_CRED_V2),
        key(HTTPMethod.GET, f"{URL_BASE_V2}/userAccount"),
    ]
    mock.assert_called_with(
        URL_CRED_V2, HTTPMethod.POST, headers=HEADERS_CRED_V2, data=_PASSWORD_GRANT
    )
    mock.assert_called_with(
        f"{URL_BASE_V2}/userAccount",
        HTTPMethod.GET,
        headers=HEADERS_BASE | {"Authorization": f"bearer {TOKEN['access_token']}"},
        json=None,
    )
    assert token_manager.is_token_valid() is True
    assert caplog.record_tuples == []  # e.g. the token is as expected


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
    token_manager: TokenManager,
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

    _clear_tokens(token_manager)

    mock.post(URL_CRED_V2, status=status, body=body)

    with pytest.raises(AuthenticationFailedError) as err:
        await token_manager.fetch_access_token()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.status == err_status
    assert err.value.reason is reason
    assert err.value.details == {}  # there is no code, as there is no JSON
    assert "not json" not in err.value.message  # the body can't be redacted
    assert token_manager.access_token == ""


@pytest.mark.parametrize(
    ("body", "type_"),
    [('["SECRET"]', "list"), ('"SECRET"', "str"), ("123", "int")],
    ids=["list", "str", "int"],
)
async def test_auth_response_not_object(
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    *,
    body: str,
    type_: str,
) -> None:
    """A 200 whose JSON is not an object is an AuthenticationFailedError.

    Its message has only the type of the JSON, as that can't be redacted.
    """

    _clear_tokens(token_manager)

    mock.post(URL_CRED_V2, body=body)

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(AuthenticationFailedError) as err,
    ):
        await token_manager.fetch_access_token()

    assert type(err.value) is AuthenticationFailedError
    assert err.value.status is None  # the request did not fail
    assert err.value.reason is ApiCallErrorReason.AUTH_RESPONSE_INVALID
    assert err.value.message == (
        f"Authenticator response is invalid: it is not a JSON object: <{type_}>"
    )
    assert "SECRET" not in caplog.text
    assert token_manager.access_token == ""
