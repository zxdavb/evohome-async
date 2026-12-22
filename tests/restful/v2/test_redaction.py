"""Test that the client's DEBUG logs of the vendor's responses have no personal data.

Users post their debug logs (e.g. in bug reports), so the client redacts, as it logs:
- the response of a token POST: its access & refresh tokens (only their types)
- the response of a GET: any value whose key names a person or a place (e.g. their
  username, streetAddress & postcode, or a location's or a zone's name), or a gateway
  (its mac & crc)

These tests look for the values of the recordings (see vendor.py) in what is logged,
as the client logs them (a dict's repr, so each a quoted str: e.g. a CRC of '0000' is
not found in an id of 2000001). The keys that they look under are their own (not the
client's), so a key that the client fails to redact is a failure here.
"""

from __future__ import annotations

import logging
from http import HTTPMethod
from typing import TYPE_CHECKING, Final

import pytest

from tests.const import URL_BASE_V2, URL_CRED_V2

from .vendor import LOC_ID, LOC_STATUS, TOKEN, USR_ACCOUNT, USR_ID, USR_LOCATIONS

if TYPE_CHECKING:
    from evohomeasync2.auth import Auth
    from tests.aioresponses import AioResponses
    from tests.managers import TokenManager


_LOGGER: Final = "evohomeasync2.auth"

# the keys of the vendor's JSON whose values are personal (in lower case)
_PERSONAL_KEYS: Final = frozenset(
    {
        "username",
        "firstname",
        "lastname",
        "streetaddress",
        "city",
        "postcode",
        "name",  # e.g. of a location, or a zone
        "mac",
        "crc",
    }
)

_PATH_USR_ACCOUNT: Final = "userAccount"
_PATH_USR_LOCATIONS: Final = (
    f"location/installationInfo?userId={USR_ID}&includeTemperatureControlSystems=True"
)
_PATH_LOC_STATUS: Final = (
    f"location/{LOC_ID}/status?includeTemperatureControlSystems=True"
)


def _personal_values(
    data: object,
) -> set[str]:
    """Return the (non-empty) values of the personal keys of a JSON response."""

    values: set[str] = set()

    if isinstance(data, list):
        for item in data:
            values |= _personal_values(item)

    elif isinstance(data, dict):
        for key, value in data.items():
            if key.lower() in _PERSONAL_KEYS and isinstance(value, str) and value:
                values.add(value)
            else:
                values |= _personal_values(value)

    return values


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        pytest.param(_PATH_USR_ACCOUNT, USR_ACCOUNT, id="user_account"),
        pytest.param(_PATH_USR_LOCATIONS, USR_LOCATIONS, id="installation_info"),
        pytest.param(_PATH_LOC_STATUS, LOC_STATUS, id="location_status"),
    ],
)
async def test_get_is_redacted(
    auth: Auth,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    path: str,
    payload: object,
) -> None:
    """A GET's response is logged (at DEBUG), but without its personal values."""

    secrets = _personal_values(payload)
    assert secrets  # else the test is vacuous

    mock.get(f"{URL_BASE_V2}/{path}", payload=payload)

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        await auth.request(HTTPMethod.GET, path)

    logged = [r for r in caplog.records if r.name == _LOGGER]
    assert any(r.message.startswith(f"GET {URL_BASE_V2}/{path}: ") for r in logged)

    assert not [s for s in secrets if repr(s) in caplog.text]


async def test_token_post_is_redacted(
    token_manager: TokenManager,
    mock: AioResponses,
    caplog: pytest.LogCaptureFixture,
    credentials: tuple[str, str],
) -> None:
    """A token POST's response is logged (at DEBUG), but without its tokens.

    Nor are the user's credentials logged.
    """

    token_manager.clear_access_token()  # so a token is POSTed for

    mock.post(URL_CRED_V2, payload=TOKEN)

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        await token_manager.get_access_token()

    logged = [r for r in caplog.records if r.name == _LOGGER]
    assert any(r.message.startswith(f"POST {URL_CRED_V2}: ") for r in logged)

    # the tokens would be logged as quoted strs, but the credentials are never logged
    tokens = {TOKEN["access_token"], TOKEN["refresh_token"]}
    assert not [s for s in tokens if repr(s) in caplog.text]
    assert not [s for s in credentials if s in caplog.text]
