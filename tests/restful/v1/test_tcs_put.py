"""Test the v1 PUT of a TCS's mode: the vendor has removed its URL.

  PUT /evoTouchSystems?locationId={loc_id}
    {"quickAction": "Away", "quickActionNextTime": "2026-07-01T22:00:00"}

This once set the mode of the location's TCS (the older, non-async, client sent
{"QuickAction": mode, "QuickActionNextTime": None | until}), but it is now a 404 (Not
Found, whose body is HTML, from IIS), for a GET or a PUT: so there is no longer any way
to set a TCS's mode via the v1 API (use the v2 API).

Its body was: a quickActionNextTime (if any) is the location's local time, without a Z.

So the v1 ControlSystem has no methods to set its mode (e.g. set_mode(), reset()).
"""

from __future__ import annotations

from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Final

import pytest

from evohomeasync import ApiCallErrorReason, ApiCallRejectedError
from tests.const import URL_BASE_V1
from tests.managers import HEADERS_AUTH_V1

from .vendor import HTML_NOT_FOUND, LOC_ID

if TYPE_CHECKING:
    from evohomeasync import ControlSystem
    from tests.aioresponses import AioResponses


URL_TCS_MODE: Final = f"{URL_BASE_V1}/evoTouchSystems?locationId={LOC_ID}"


async def test_put(
    tcs: ControlSystem,
    mock: AioResponses,
) -> None:
    """A PUT of a mode is a 404 (HTML): its URL was removed by the vendor."""

    body = {"quickAction": "Away", "quickActionNextTime": "2026-07-01T22:00:00"}

    mock.put(
        URL_TCS_MODE,
        status=HTTPStatus.NOT_FOUND,
        body=HTML_NOT_FOUND,
        content_type="text/html",
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await tcs._auth.request(
            HTTPMethod.PUT, f"evoTouchSystems?locationId={LOC_ID}", json=body
        )

    mock.assert_called_once_with(
        URL_TCS_MODE, HTTPMethod.PUT, headers=HEADERS_AUTH_V1, json=body
    )

    assert err.value.status == HTTPStatus.NOT_FOUND
    assert err.value.reason is ApiCallErrorReason.REQUEST_REJECTED
    assert err.value.details == {}  # there is no code, as there is no JSON


async def test_get(
    tcs: ControlSystem,
    mock: AioResponses,
) -> None:
    """A GET of the URL is a 404 (HTML) too."""

    mock.get(
        URL_TCS_MODE,
        status=HTTPStatus.NOT_FOUND,
        body=HTML_NOT_FOUND,
        content_type="text/html",
    )

    with pytest.raises(ApiCallRejectedError) as err:
        await tcs._auth.request(HTTPMethod.GET, f"evoTouchSystems?locationId={LOC_ID}")

    assert err.value.status == HTTPStatus.NOT_FOUND
