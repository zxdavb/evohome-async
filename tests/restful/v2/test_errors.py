"""Test the client's errors of a failed request (a GET or a PUT), by its status.

These responses are synthetic (the vendor's own, by URL, are in the other test_*.py
files): they test how the client handles each kind of failure, whatever the URL:
- a 4xx (other than a 401 or a 429) is an ApiCallRejectedError (REQUEST_REJECTED)
- a 5xx is an ApiCallFailedError (SERVER_ERROR)
- a 401 is an ApiCallFailedError (UNAUTHORIZED), unless it is of the access token (see
  test_reauth.py, and the *_not_the_users tests of test_get.py & test_tcs_put.py)
- a 429 is an ApiRateLimitExceededError (RATE_LIMITED)

Each has the vendor's response (whose body has been read), its first error's code as
its details, and the response's Retry-After (if any) as its retry_after.
"""

from __future__ import annotations

from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final

import pytest

from evohomeasync2 import (
    ApiCallErrorReason,
    ApiCallFailedError,
    ApiCallRejectedError,
    ApiRateLimitExceededError,
)
from evohomeasync2.schemas.const import TccFailureCode
from tests.const import URL_BASE_V2
from tests.managers import HEADERS_AUTH_V2

from .vendor import TCS_ID

if TYPE_CHECKING:
    from evohomeasync2.auth import Auth
    from evohomeasync2.schemas.account import TccFailureResponseT
    from tests.aioresponses import AioResponses


URL: Final = f"temperatureControlSystem/{TCS_ID}/mode"

_FAILURE: Final[list[TccFailureResponseT]] = [
    {"code": TccFailureCode.SYSTEM_MODE_CHANGE_TIME_UNTIL_NOT_SET, "message": "..."}
]

_REJECTED: Final = ApiCallErrorReason.REQUEST_REJECTED
_5XX: Final = ApiCallErrorReason.SERVER_ERROR


@pytest.mark.parametrize(
    ("method", "status", "expected", "reason"),
    [
        (HTTPMethod.GET, HTTPStatus.BAD_REQUEST, ApiCallRejectedError, _REJECTED),
        (HTTPMethod.GET, HTTPStatus.FORBIDDEN, ApiCallRejectedError, _REJECTED),
        (HTTPMethod.GET, HTTPStatus.NOT_FOUND, ApiCallRejectedError, _REJECTED),
        (HTTPMethod.GET, HTTPStatus.INTERNAL_SERVER_ERROR, ApiCallFailedError, _5XX),
        (HTTPMethod.PUT, HTTPStatus.BAD_REQUEST, ApiCallRejectedError, _REJECTED),
        (HTTPMethod.PUT, HTTPStatus.NOT_FOUND, ApiCallRejectedError, _REJECTED),
        (HTTPMethod.PUT, HTTPStatus.SERVICE_UNAVAILABLE, ApiCallFailedError, _5XX),
    ],
    ids=lambda v: str(v.value) if isinstance(v, HTTPStatus) else None,
)
async def test_request_failed(
    auth: Auth,
    mock: AioResponses,
    *,
    method: HTTPMethod,
    status: HTTPStatus,
    expected: type[ApiCallFailedError],
    reason: ApiCallErrorReason,
) -> None:
    """A 4xx (other than a 401/429) is an ApiCallRejectedError, and a 5xx is not."""

    json = {"systemMode": "Auto"} if method == HTTPMethod.PUT else None

    if method == HTTPMethod.GET:
        mock.get(f"{URL_BASE_V2}/{URL}", status=status, payload=_FAILURE)
    else:
        mock.put(f"{URL_BASE_V2}/{URL}", status=status, payload=_FAILURE)

    with pytest.raises(ApiCallFailedError) as err:
        await auth.request(method, URL, json=json)

    mock.assert_called_once_with(
        f"{URL_BASE_V2}/{URL}", method, headers=HEADERS_AUTH_V2, json=json
    )

    assert type(err.value) is expected
    assert err.value.status == status
    assert err.value.reason is reason
    assert err.value.details == {
        "code": TccFailureCode.SYSTEM_MODE_CHANGE_TIME_UNTIL_NOT_SET
    }

    assert (response := err.value.response) is not None  # the vendor's response
    assert response.status == status
    assert await response.json() == _FAILURE  # its body has been read


@pytest.mark.parametrize(
    ("status", "headers", "expected", "retry_after"),
    [
        (
            HTTPStatus.SERVICE_UNAVAILABLE,
            {"Retry-After": "120"},
            ApiCallFailedError,
            120.0,
        ),
        (HTTPStatus.SERVICE_UNAVAILABLE, None, ApiCallFailedError, None),
        (
            HTTPStatus.INTERNAL_SERVER_ERROR,
            {"Retry-After": "a while"},  # not valid
            ApiCallFailedError,
            None,
        ),
        (
            HTTPStatus.BAD_REQUEST,
            {"Retry-After": "60"},
            ApiCallRejectedError,
            60.0,
        ),
        (HTTPStatus.BAD_REQUEST, None, ApiCallRejectedError, None),
        (HTTPStatus.TOO_MANY_REQUESTS, None, ApiRateLimitExceededError, None),
    ],
    ids=["503-header", "503", "500-invalid", "400-header", "400", "429"],
)
async def test_retry_after(
    auth: Auth,
    mock: AioResponses,
    *,
    status: HTTPStatus,
    headers: dict[str, str] | None,
    expected: type[ApiCallFailedError],
    retry_after: float | None,
) -> None:
    """The retry_after of a failed request is that of its Retry-After header (if any).

    Else it is None, even for a 429: only a 429 of authentication has a default
    (DEFAULT_RETRY_AFTER: see test_auth.py).
    """

    mock.get(f"{URL_BASE_V2}/userAccount", status=status, headers=headers)

    with pytest.raises(ApiCallFailedError) as err:
        await auth.request(HTTPMethod.GET, "userAccount")

    assert type(err.value) is expected
    assert err.value.status == status
    assert err.value.retry_after == retry_after


async def test_errors_incomplete(
    auth: Auth,
    mock: AioResponses,
) -> None:
    """The errors of a failed request exclude any that lack a (valid) code or message."""

    mock.get(
        f"{URL_BASE_V2}/userAccount",
        status=HTTPStatus.BAD_REQUEST,
        payload=[
            {"code": "First", "message": "1st"},
            "not a dict",
            {"code": "NoMessage"},
            {"message": "has no code"},
            {"code": 400, "message": "its code is not a string"},
            {"code": "NullMessage", "message": None},
            {"code": "Last", "message": "2nd", "parameterName": "SystemMode"},
        ],
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await auth.request(HTTPMethod.GET, "userAccount")

    assert err.value.errors == (
        {"code": "First", "message": "1st"},
        {"code": "Last", "message": "2nd", "parameter_name": "SystemMode"},
    )


async def test_message_is_redacted(
    auth: Auth,
    mock: AioResponses,
) -> None:
    """The message of a failed request has its (JSON) body, but redacted."""

    mock.get(
        f"{URL_BASE_V2}/userAccount",
        status=HTTPStatus.BAD_REQUEST,
        payload=[
            {
                "code": "SomeCode",
                "message": "Some message",
                "parameterName": "SystemMode",
                "username": "user@example.com",
                "streetAddress": "1 Main Street",
                "city": None,
            }
        ],
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await auth.request(HTTPMethod.GET, "userAccount")

    for expected in ("SomeCode", "Some message", "SystemMode"):
        assert expected in err.value.message

    for secret in ("user@example.com", "Main Street"):
        assert secret not in err.value.message
