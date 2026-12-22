"""Fixtures for the tests of the vendor's v2 API: a client, set up from vendor.py."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from evohomeasync2 import EvohomeClient as EvohomeClientV2
from evohomeasync2.auth import Auth
from tests.const import URL_BASE_V2
from tests.managers import TokenManager, token_manager_with_valid_token

from .vendor import LOC_ID, LOC_STATUS, USR_ACCOUNT, USR_ID, USR_LOCATIONS

if TYPE_CHECKING:
    import aiohttp

    from evohomeasync2 import ControlSystem, HotWater, Location, Zone
    from tests.aioresponses import AioResponses


@pytest.fixture
def token_manager(
    credentials: tuple[str, str],
    client_session: aiohttp.ClientSession,
) -> TokenManager:
    """Return an in-memory token manager, with a valid access token (of the test's own)."""
    return token_manager_with_valid_token(credentials, client_session)


@pytest.fixture
def auth(
    token_manager: TokenManager,
    client_session: aiohttp.ClientSession,
) -> Auth:
    """Return an Auth (of the GETs & PUTs), whose access token is valid (see above).

    For a test of a request as such (rather than of a client's method that makes it).
    """
    return Auth(token_manager, client_session)


@pytest.fixture
async def ec2(
    token_manager: TokenManager,
    mock: AioResponses,
) -> EvohomeClientV2:
    """Return a v2 client, set up (config & status), with no record of its requests.

    Its access token is valid (see token_manager), so is not requested.
    """

    mock.get(f"{URL_BASE_V2}/userAccount", payload=USR_ACCOUNT)
    mock.get(
        f"{URL_BASE_V2}/location/installationInfo"
        f"?userId={USR_ID}&includeTemperatureControlSystems=True",
        payload=USR_LOCATIONS,
    )
    mock.get(
        f"{URL_BASE_V2}/location/{LOC_ID}/status?includeTemperatureControlSystems=True",
        payload=LOC_STATUS,
    )

    ec2 = EvohomeClientV2(token_manager)

    await ec2.setup()
    await ec2.locations[0].get_status()

    mock.requests.clear()  # so the test sees only its own requests
    return ec2


@pytest.fixture
def loc(
    ec2: EvohomeClientV2,
) -> Location:
    """Return the location (of vendor.py's LOC_ID)."""
    return ec2.location_by_id[LOC_ID]


@pytest.fixture
def tcs(
    loc: Location,
) -> ControlSystem:
    """Return the TCS (of vendor.py's TCS_ID)."""
    assert loc.tcs is not None  # mypy
    return loc.tcs


@pytest.fixture
def zone(
    tcs: ControlSystem,
) -> Zone:
    """Return the first zone (of vendor.py's ZON_ID)."""
    return tcs.zones[0]


@pytest.fixture
def dhw(
    tcs: ControlSystem,
) -> HotWater:
    """Return the DHW (of vendor.py's DHW_ID)."""
    assert tcs.hotwater is not None  # mypy
    return tcs.hotwater
