"""Test the v1 GETs that the client uses: the user, and their locations (with status).

  GET /accountInfo
  GET /locations?userId={usr_id}&allData=True

setup() GETs both (the user's account, for its userID; then all the user's locations,
with their devices: in v1, a location's config and status are the one response), and
get_status() GETs the second again. With allData=True, each location has its devices,
and each device its thermostat (with its changeableValues); without it, the vendor
omits them (see test_get_device.py).

The ids are ints (the client keeps them as strs), and are cased inconsistently (e.g.
userID, locationID, deviceID, but a device's gatewayId). A device's indoorTemperature
is 128.0 if it has none (its indoorTemperatureStatus is then not Measured): e.g. a lost
zone (its isAlive is false). A device's thermostatModelType is a str (e.g. EMEA_ZONE,
DOMESTIC_HOT_WATER), but some (e.g. a Honeywell TH9320WF3003) send an int. Its datetimes (e.g. a nextTime) are the location's local
time, without a Z.

As for any URL (see vendor.py), an id that is not the user's is a 401; an unknown path
is a 404 (HTML), as is a GET of a PUT-only URL; a known path without its required
query key is a 404 (JSON, but without a code).
"""

from __future__ import annotations

from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING

import pytest

from evohomeasync import (
    ApiCallErrorReason,
    ApiCallFailedError,
    ApiCallRejectedError,
    ApiConnectionFailedError,
    EvohomeClient as EvohomeClientV1,
)
from evohomeasync.main import SCH_GET_ACCOUNT_INFO, SCH_GET_ACCOUNT_LOCS
from evohomeasync.schemas import TccFailureCode
from tests.const import HEADERS_BASE, URL_BASE_V1
from tests.managers import HEADERS_AUTH_V1
from tests.restful.helpers import key

from .vendor import (
    DHW_ID,
    HTML_NOT_FOUND,
    LOC_ID,
    NOT_THE_USERS_ID,
    USR_ID,
    USR_INFO,
    USR_LOCS,
    ZON_ID,
    ZON_ID_2,
)

if TYPE_CHECKING:
    from evohomeasync import ControlSystem
    from evohomeasync.schemas import TccFailureResponseT
    from tests.aioresponses import AioResponses
    from tests.managers import SessionManager


URL_ACCOUNT_INFO = f"{URL_BASE_V1}/accountInfo"
URL_LOCATIONS = f"{URL_BASE_V1}/locations?userId={USR_ID}&allData=True"


async def test_setup(
    session_manager: SessionManager,
    mock: AioResponses,
) -> None:
    """setup() GETs the user's account, then (with its userID) their locations."""

    mock.get(URL_ACCOUNT_INFO, payload=USR_INFO)
    mock.get(URL_LOCATIONS, payload=USR_LOCS)

    ec1 = EvohomeClientV1(session_manager)
    await ec1.setup()

    headers = HEADERS_BASE | {"sessionId": session_manager.session_id}

    assert list(mock.requests) == [  # in this order
        key(HTTPMethod.GET, URL_ACCOUNT_INFO),
        key(HTTPMethod.GET, URL_LOCATIONS),
    ]
    mock.assert_called_with(
        URL_ACCOUNT_INFO, HTTPMethod.GET, headers=headers, json=None
    )
    mock.assert_called_with(URL_LOCATIONS, HTTPMethod.GET, headers=headers, json=None)

    # the config, as parsed (its int ids are kept as strs)...
    assert ec1.user_id == str(USR_ID)
    assert [loc.id for loc in ec1.locations] == [str(LOC_ID)]

    tcs = ec1.locations[0].tcs
    assert tcs is not None
    assert [z.id for z in tcs.zones] == [str(ZON_ID), str(ZON_ID_2)]
    assert tcs.hotwater is not None
    assert tcs.hotwater.id == str(DHW_ID)


async def test_get_status(
    ec1: EvohomeClientV1,
    tcs: ControlSystem,
    mock: AioResponses,
) -> None:
    """get_status() GETs the user's locations (again), but not their account.

    A device's indoorTemperature is 128.0 if it has none (e.g. a lost zone).
    """

    mock.get(URL_LOCATIONS, payload=USR_LOCS)

    temps = await tcs.get_temperatures()  # calls get_status()

    mock.assert_called_once_with(
        URL_LOCATIONS, HTTPMethod.GET, headers=HEADERS_AUTH_V1, json=None
    )

    zon_dev = USR_LOCS[0]["devices"][1]  # its 128.0 is not available
    assert temps == {
        str(ZON_ID): zon_dev["thermostat"]["indoorTemperature"],
        str(ZON_ID_2): None,
    }
    assert ec1.location_by_id[str(LOC_ID)].weather is not None


async def test_get_not_the_users(
    ec1: EvohomeClientV1,
    session_manager: SessionManager,
    mock: AioResponses,
) -> None:
    """An id that is not the user's is a 401 (Unauthorized).

    Its message differs from that of a bad session id ("Unauthorized"). The client
    probes accountInfo, to tell it from a 401 of the session id: as that is a 200, the
    session id is kept (see test_reauth.py), and the 401 is raised.
    """

    old_session_id = session_manager.session_id

    url = f"locations?userId={NOT_THE_USERS_ID}&allData=True"
    # provenance: probed 2026-11-13
    body: list[TccFailureResponseT] = [
        {
            "code": TccFailureCode.UNAUTHORIZED,
            "message": "You are not allowed to perform this action.",
        }
    ]
    mock.get(f"{URL_BASE_V1}/{url}", status=HTTPStatus.UNAUTHORIZED, payload=body)
    mock.get(URL_ACCOUNT_INFO, payload=USR_INFO)  # the client's probe

    with pytest.raises(ApiCallFailedError) as err:
        await ec1.auth.get(url, schema=SCH_GET_ACCOUNT_LOCS)

    assert list(mock.requests) == [  # in this order (so no POST)
        key(HTTPMethod.GET, f"{URL_BASE_V1}/{url}"),
        key(HTTPMethod.GET, URL_ACCOUNT_INFO),
    ]

    assert err.value.status == HTTPStatus.UNAUTHORIZED
    assert err.value.reason is ApiCallErrorReason.UNAUTHORIZED
    assert err.value.details == {"code": TccFailureCode.UNAUTHORIZED}
    assert session_manager.session_id == old_session_id  # not cleared


async def test_get_timeout(
    ec1: EvohomeClientV1,
    mock: AioResponses,
) -> None:
    """A timeout of a GET is an ApiConnectionFailedError (not a TimeoutError).

    A total timeout of an aiohttp request (e.g. ClientTimeout(total=...)) is a TimeoutError
    that is not an aiohttp.ClientError: it is a failure to get a reply, like a
    ClientConnectionError. It is not an AuthenticationFailedError (the session id was
    valid).
    """

    timeout = TimeoutError()
    mock.get(URL_ACCOUNT_INFO, exception=timeout)

    with pytest.raises(ApiCallFailedError) as err:
        await ec1.auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    mock.assert_called_once_with(
        URL_ACCOUNT_INFO, HTTPMethod.GET, headers=HEADERS_AUTH_V1, json=None
    )

    assert type(err.value) is ApiConnectionFailedError
    assert err.value.reason is ApiCallErrorReason.CONNECTION_FAILED
    assert err.value.status is None  # there was no response
    assert err.value.__cause__ is timeout
    assert str(err.value).endswith(": TimeoutError")  # str(TimeoutError()) is ''


async def test_get_unknown_path(
    ec1: EvohomeClientV1,
    mock: AioResponses,
) -> None:
    """An unknown path is a 404 (Not Found), whose body is HTML, not JSON."""

    mock.get(
        f"{URL_BASE_V1}/xxxxxxx",
        status=HTTPStatus.NOT_FOUND,
        body=HTML_NOT_FOUND,
        content_type="text/html",
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await ec1.auth.get("xxxxxxx", schema=SCH_GET_ACCOUNT_INFO)

    assert err.value.status == HTTPStatus.NOT_FOUND
    assert err.value.details == {}  # there is no code, as there is no JSON
    assert (
        f"<{len(HTML_NOT_FOUND)} characters of text/html, not shown>"
        in err.value.message
    )


async def test_get_without_query_key(
    ec1: EvohomeClientV1,
    mock: AioResponses,
) -> None:
    """A known path without its required query key is a 404 (Not Found), as JSON."""

    url = f"locations?noSuchKey={USR_ID}"  # i.e. without a userId
    mock.get(
        f"{URL_BASE_V1}/{url}",
        status=HTTPStatus.NOT_FOUND,
        payload={
            "message": "No HTTP resource was found that matches the request URI "
            f"'{URL_BASE_V1}/{url}'."
        },
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await ec1.auth.get(url, schema=SCH_GET_ACCOUNT_LOCS)

    assert err.value.status == HTTPStatus.NOT_FOUND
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
    ec1: EvohomeClientV1,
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

    mock.get(URL_ACCOUNT_INFO, status=status, body=body)

    with pytest.raises(ApiCallFailedError) as err:
        await ec1.auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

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
    ec1: EvohomeClientV1,
    mock: AioResponses,
) -> None:
    """A 200 that is not application/json is an ApiCallFailedError.

    Its message does not have the body, as that can't be redacted.
    """

    mock.get(URL_ACCOUNT_INFO, body="Down for maintenance", content_type="text/plain")

    with pytest.raises(ApiCallFailedError) as err:
        await ec1.auth.get("accountInfo", schema=SCH_GET_ACCOUNT_INFO)

    assert err.value.status is None  # the request did not fail
    assert err.value.reason is ApiCallErrorReason.RESPONSE_NOT_JSON
    assert err.value.message.endswith(": <20 characters of text/plain, not shown>")

    # the body is still available to the caller
    assert err.value.response is not None
    assert await err.value.response.text() == "Down for maintenance"
