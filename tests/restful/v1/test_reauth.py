"""Test that the client re-authenticates if the vendor rejects its session id (a 401).

A 401 is either because the session id was rejected, or because the request was not
allowed (e.g. an id that is not the user's, see test_get.py). Auth tells them apart
via accountInfo (a URL open to any authenticated user): if that is a 401 too, the
session id was rejected, so it is cleared (another is fetched), and the request is made
again (once). So a 401 that Auth raises means that the request was not allowed.

A bad (or expired) session id is a 401 (without the full stop of the v2 API's):
  [{"code": "Unauthorized", "message": "Unauthorized"}]

See also test_auth.py's test_session_id_invalid: a request of accountInfo itself is not
probed, and its 401 after a re-authentication is raised.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final
from unittest.mock import patch

import aiohttp
import pytest

from evohomeasync import (
    ApiCallErrorReason,
    ApiCallFailedError,
    AuthConnectionFailedError,
    AuthenticationFailedError,
)
from evohomeasync.auth import SZ_SESSION_ID, SZ_SESSION_ID_EXPIRES
from evohomeasync.main import SCH_GET_ACCOUNT_INFO
from evohomeasync.schemas import TccFailureCode, TccSetpointStatus, _TaskIdT
from tests.const import URL_BASE_V1, URL_CRED_V1

from .vendor import SESSION, USR_ID, USR_INFO, ZON_ID

if TYPE_CHECKING:
    from aiohttp.typedefs import StrOrURL

    from evohomeasync import EvohomeClient as EvohomeClientV1
    from evohomeasync.schemas import TccFailureResponseT, TccTaskResponseT
    from tests.aioresponses import AioResponses
    from tests.managers import SessionManager


URL_PROBE: Final = f"{URL_BASE_V1}/accountInfo"

_URL_ZON_MODE: Final = f"devices/{ZON_ID}/thermostat/changeableValues/heatSetpoint"
URL_ZON_MODE: Final = f"{URL_BASE_V1}/{_URL_ZON_MODE}"

TASK: Final[TccTaskResponseT] = {"id": _TaskIdT(1234567890)}

# provenance: probed 2026-11-13
UNAUTHORIZED: Final[list[TccFailureResponseT]] = [
    {"code": TccFailureCode.UNAUTHORIZED, "message": "Unauthorized"}
]


def _log_rejected(
    method: HTTPMethod,
    url: str,
) -> tuple[str, int, str]:
    """Return the record (a warning) of a session id rejected by a request (a 401)."""

    message = (
        f"The session_id has been rejected (will re-authenticate): {method} {url}: "
        '401 Unauthorized, response=[{"code": "Unauthorized", "message": "Unauthorized"}]'
    )
    return ("evohomeasync.auth", logging.WARNING, message)


def _session_ids(
    mock: AioResponses,
    method: HTTPMethod,
    url: str,
) -> list[str]:
    """Return the session id sent by each request of a URL, in order."""
    return [r["headers"]["sessionId"] for r in mock.requests[method, url]]


async def test_session_id_rejected(
    ec1: EvohomeClientV1,
    session_manager: SessionManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the session id is rejected, another is fetched, and the request made again.

    That it was rejected is logged as a warning.
    """

    old_session_id = session_manager.session_id

    mock.put(URL_ZON_MODE, status=HTTPStatus.UNAUTHORIZED, payload=UNAUTHORIZED)
    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=UNAUTHORIZED)
    mock.post(URL_CRED_V1, payload=SESSION)
    mock.put(URL_ZON_MODE, status=HTTPStatus.CREATED, payload=TASK)

    with caplog.at_level(logging.WARNING):
        result = await ec1.auth.put(
            _URL_ZON_MODE, {"status": TccSetpointStatus.SCHEDULED}
        )

    assert result == TASK

    assert list(mock.requests) == [  # in this order
        (HTTPMethod.PUT, URL_ZON_MODE),
        (HTTPMethod.GET, URL_PROBE),
        (HTTPMethod.POST, URL_CRED_V1),
    ]
    assert _session_ids(mock, HTTPMethod.PUT, URL_ZON_MODE) == [
        old_session_id,
        SESSION["sessionId"],
    ]
    assert _session_ids(mock, HTTPMethod.GET, URL_PROBE) == [old_session_id]
    mock.assert_called_with(URL_ZON_MODE, HTTPMethod.PUT, json={"status": "Scheduled"})

    assert session_manager.session_id == SESSION["sessionId"]

    assert caplog.record_tuples == [_log_rejected(HTTPMethod.PUT, URL_ZON_MODE)]


async def test_reauthentication_fails(
    ec1: EvohomeClientV1,
    session_manager: SessionManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If another session id can't be fetched (e.g. no connection), that is raised.

    The request is of accountInfo (the probe URL), so its 401 is not probed.
    """

    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=UNAUTHORIZED)
    mock.post(URL_CRED_V1, exception=aiohttp.ClientConnectionError("refused"))

    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(AuthenticationFailedError) as err,
    ):
        await ec1.auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    assert list(mock.requests) == [  # in this order
        (HTTPMethod.GET, URL_PROBE),
        (HTTPMethod.POST, URL_CRED_V1),
    ]

    assert type(err.value) is AuthConnectionFailedError
    assert err.value.status is None  # there was no response
    assert err.value.reason is ApiCallErrorReason.CONNECTION_FAILED

    assert session_manager.is_session_valid() is False

    assert caplog.record_tuples == [_log_rejected(HTTPMethod.GET, URL_PROBE)]


async def test_probe_fails(
    ec1: EvohomeClientV1,
    session_manager: SessionManager,
    mock: AioResponses,
) -> None:
    """If it can't be told why (e.g. accountInfo is a 5xx), that error is raised."""

    old_session_id = session_manager.session_id

    mock.put(URL_ZON_MODE, status=HTTPStatus.UNAUTHORIZED, payload=UNAUTHORIZED)
    mock.get(URL_PROBE, status=HTTPStatus.SERVICE_UNAVAILABLE, payload={})

    with pytest.raises(ApiCallFailedError) as err:
        await ec1.auth.put(_URL_ZON_MODE, {"status": TccSetpointStatus.SCHEDULED})

    assert list(mock.requests) == [  # in this order (so no POST)
        (HTTPMethod.PUT, URL_ZON_MODE),
        (HTTPMethod.GET, URL_PROBE),
    ]

    assert err.value.status == HTTPStatus.SERVICE_UNAVAILABLE
    assert err.value.reason is ApiCallErrorReason.SERVER_ERROR
    assert session_manager.session_id == old_session_id  # not cleared


async def test_session_id_refreshed_meanwhile(
    ec1: EvohomeClientV1,
    session_manager: SessionManager,
    mock: AioResponses,
) -> None:
    """A rejected session id is not cleared if another task has since refreshed it.

    So the request is made again with the refreshed one (and none is fetched).
    """

    old_session_id = session_manager.session_id
    refreshed = "C0FFEE00-1234-1234-1234-A708947D6399"

    real_is_credential_rejected = ec1.auth._is_credential_rejected

    async def is_credential_rejected(url: StrOrURL) -> bool:
        # while the request was in flight, another task refreshed the session id
        session_manager.import_session_id(
            {
                SZ_SESSION_ID: refreshed,
                SZ_SESSION_ID_EXPIRES: (dt.now(tz=UTC) + td(minutes=15)).isoformat(),
            }
        )
        return await real_is_credential_rejected(url)

    mock.get(URL_PROBE, status=HTTPStatus.UNAUTHORIZED, payload=UNAUTHORIZED)
    mock.get(URL_PROBE, payload=USR_INFO)

    with patch.object(
        ec1.auth, "_is_credential_rejected", side_effect=is_credential_rejected
    ):
        result = await ec1.auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    assert result["user_id"] == USR_ID

    assert list(mock.requests) == [(HTTPMethod.GET, URL_PROBE)]  # so no POST
    assert _session_ids(mock, HTTPMethod.GET, URL_PROBE) == [old_session_id, refreshed]

    assert session_manager.session_id == refreshed  # not cleared
