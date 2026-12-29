"""Test whether an entity can keep an old status after a v2 Location.get_status().

An entity reports what was in the latest status response (including an override with an
until that has passed), unless:
 - that response had no entry for it (a warning is logged, or StaleConfigError raised)
 - get_status() raised, or
 - an older response was processed after a newer one (i.e. by overlapping calls)
"""

from __future__ import annotations

import asyncio
import json
import logging
from copy import deepcopy
from datetime import UTC, datetime as dt
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import probatio as vol
import pytest

from _evohome.helpers import convert_keys_to_snake_case
from evohomeasync2 import exceptions as exc
from evohomeasync2.const import ZoneMode
from evohomeasync2.schemas.const import (
    S2_GATEWAYS,
    S2_SETPOINT_MODE,
    S2_SETPOINT_STATUS,
    S2_TARGET_HEAT_TEMPERATURE,
    S2_TEMPERATURE_CONTROL_SYSTEMS,
    S2_UNTIL,
    S2_ZONES,
    TccZoneMode,
)
from tests.common import get_loc
from tests.fakes import FIXTURES_V2 as FIXTURES

if TYPE_CHECKING:
    from collections.abc import Callable

    from _evohome.helpers import Validator
    from evohomeasync2 import EvohomeClient, Zone

type _Json = dict[str, Any]

_UNTIL = "2020-12-09T09:04:00Z"  # long past
_UNTIL_DTM = dt(2020, 12, 9, 9, 4, tzinfo=UTC)

_OVERRIDE = {
    S2_TARGET_HEAT_TEMPERATURE: 21.0,
    S2_SETPOINT_MODE: TccZoneMode.TEMPORARY_OVERRIDE.value,
    S2_UNTIL: _UNTIL,
}
_SCHEDULE = {
    S2_TARGET_HEAT_TEMPERATURE: 15.0,
    S2_SETPOINT_MODE: TccZoneMode.FOLLOW_SCHEDULE.value,
}


# A fixture with a single location, gateway & TCS that has several zones
def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    folder = Path(FIXTURES) / "default"
    metafunc.parametrize("fixture_folder", [folder], ids=[folder.name])


@pytest.fixture
def raw(fixture_folder: Path) -> _Json:
    """Return the vendor's status JSON, with all zones following their schedule."""

    (status_file,) = fixture_folder.glob("status_*.json")
    status: _Json = json.loads(status_file.read_text())
    for zone in _zones(status):
        zone[S2_SETPOINT_STATUS] = dict(_SCHEDULE)
    return status


def _tcs(status: _Json) -> _Json:
    tcs: _Json = status[S2_GATEWAYS][0][S2_TEMPERATURE_CONTROL_SYSTEMS][0]
    return tcs


def _zones(status: _Json) -> list[_Json]:
    zones: list[_Json] = _tcs(status)[S2_ZONES]
    return zones


def _overridden(raw: _Json) -> _Json:
    """Return a copy of the vendor's JSON, with all its zones overridden."""
    status = deepcopy(raw)
    for zone in _zones(status):
        zone[S2_SETPOINT_STATUS] = dict(_OVERRIDE)
    return status


async def _poll(
    ec2: EvohomeClient,
    raw: _Json,
) -> None:
    """Call get_status(), with the vendor responding with the given (raw) JSON."""

    async def get[T](_self: object, url: str, /, schema: Validator[T]) -> T:
        try:  # as does Auth.get()
            return schema(convert_keys_to_snake_case(deepcopy(raw)))
        except vol.Invalid as err:
            raise exc.BadApiResponseError(f"GET {url}: is invalid: {err}") from err

    with patch("evohomeasync2.auth.Auth.get", get):
        await get_loc(ec2).get_status()


def _all_zones(ec2: EvohomeClient) -> list[Zone]:
    return get_loc(ec2).gateways[0].systems[0].zones


def _is_overridden(zone: Zone) -> bool:
    return zone.mode is ZoneMode.TEMPORARY_OVERRIDE and zone.until == _UNTIL_DTM


def _is_scheduled(zone: Zone) -> bool:
    return zone.mode is ZoneMode.FOLLOW_SCHEDULE and zone.until is None


async def test_status_replaced(
    ec2: EvohomeClient,
    raw: _Json,
) -> None:
    """Once the vendor says a zone follows its schedule, so should the zone."""

    await _poll(ec2, _overridden(raw))
    assert all(_is_overridden(z) for z in _all_zones(ec2))

    await _poll(ec2, raw)
    assert all(_is_scheduled(z) for z in _all_zones(ec2))
    assert all(S2_UNTIL not in z.setpoint_status for z in _all_zones(ec2))


async def test_status_past_until_is_as_vendor_reports(
    ec2: EvohomeClient,
    raw: _Json,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An override that the vendor reports after its until is not second-guessed."""

    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            await _poll(ec2, _overridden(raw))

    assert all(_is_overridden(z) for z in _all_zones(ec2))
    assert "has no entry for" not in caplog.text  # i.e. it is not logged


def _drop_gateway(status: _Json) -> None:
    status[S2_GATEWAYS].clear()


def _drop_tcs(status: _Json) -> None:
    status[S2_GATEWAYS][0][S2_TEMPERATURE_CONTROL_SYSTEMS].clear()


def _drop_zone(status: _Json) -> None:
    _zones(status).pop(0)


@pytest.mark.parametrize(
    ("mutate", "others_updated"),
    [(_drop_gateway, False), (_drop_tcs, False), (_drop_zone, True)],
    ids=["gateway", "tcs", "zone"],
)
async def test_status_kept_if_entity_missing(
    ec2: EvohomeClient,
    raw: _Json,
    caplog: pytest.LogCaptureFixture,
    mutate: Callable[[_Json], None],
    *,
    others_updated: bool,
) -> None:
    """A zone absent from the response keeps its old status (get_status() succeeds)."""

    await _poll(ec2, _overridden(raw))

    mutate(raw)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            await _poll(ec2, raw)

    first, *others = _all_zones(ec2)
    assert _is_overridden(first)
    assert all(_is_scheduled(z) is others_updated for z in others)

    assert caplog.text.count("status has no entry for") == 1  # is logged only once


def _unknown_mode(status: _Json) -> None:
    _zones(status)[-1][S2_SETPOINT_STATUS][S2_SETPOINT_MODE] = "NoSuchMode"


def _unknown_key(status: _Json) -> None:
    _zones(status)[-1][S2_SETPOINT_STATUS]["noSuchKey"] = None


def _null_until(status: _Json) -> None:
    _zones(status)[-1][S2_SETPOINT_STATUS][S2_UNTIL] = None


@pytest.mark.parametrize("mutate", [_unknown_mode, _unknown_key, _null_until])
async def test_status_kept_if_response_invalid(
    ec2: EvohomeClient,
    raw: _Json,
    mutate: Callable[[_Json], None],
) -> None:
    """An invalid field should reject the whole response (not be dropped, or kept)."""

    await _poll(ec2, _overridden(raw))

    mutate(raw)
    with pytest.raises(exc.EvohomeError):
        await _poll(ec2, raw)

    assert all(_is_overridden(z) for z in _all_zones(ec2))  # none were updated


async def test_status_kept_if_cascade_raises(
    ec2: EvohomeClient,
    raw: _Json,
) -> None:
    """An exception part way through the cascade should not be hidden."""

    await _poll(ec2, _overridden(raw))

    first, second, *others = _all_zones(ec2)

    with (
        patch.object(second, "_update_faults", side_effect=KeyError("test")),
        pytest.raises(KeyError, match="test"),
    ):
        await _poll(ec2, raw)

    assert _is_scheduled(first)
    assert all(_is_overridden(z) for z in (second, *others))


async def test_status_of_overlapping_calls(
    ec2: EvohomeClient,
    raw: _Json,
) -> None:
    """The last response processed wins, even if it was requested first."""

    loc = get_loc(ec2)
    release_first = asyncio.Event()
    responses = [_overridden(raw), raw]  # in the order requested

    async def get[T](_self: object, _url: str, /, schema: Validator[T]) -> T:
        response = responses.pop(0)
        if responses:  # i.e. is the first request
            await release_first.wait()
        return schema(convert_keys_to_snake_case(deepcopy(response)))

    with patch("evohomeasync2.auth.Auth.get", get):
        first = asyncio.create_task(loc.get_status())
        await asyncio.sleep(0)  # so the first is requested first
        await loc.get_status()
        assert all(_is_scheduled(z) for z in _all_zones(ec2))

        release_first.set()
        await first
        assert all(_is_overridden(z) for z in _all_zones(ec2))

    await _poll(ec2, raw)  # is corrected by the next poll
    assert all(_is_scheduled(z) for z in _all_zones(ec2))
