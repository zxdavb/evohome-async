"""Test that the v2 status JSON is consistent with the config JSON.

Every entity known from the config (gateway, TCS, DHW, zone) should be in the status. If
one is not, a warning is logged (the others are still updated). The converse is
tolerated: entities in the status, but not in the config, are only logged.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta as td
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import probatio as vol
import pytest

from evohomeasync2 import exceptions as exc
from evohomeasync2.const import (
    SZ_ACTIVE_FAULTS,
    SZ_DHW,
    SZ_FAULT_TYPE,
    SZ_GATEWAY_ID,
    SZ_GATEWAYS,
    SZ_SINCE,
    SZ_TEMPERATURE_CONTROL_SYSTEMS,
    SZ_ZONE_ID,
    SZ_ZONES,
)
from evohomeasync2.schemas.const import (
    S2_GATEWAYS,
    S2_TEMPERATURE_CONTROL_SYSTEMS,
    S2_ZONES,
)
from evohomeasync2.schemas.status import factory_loc_status
from tests.common import get_loc
from tests.fakes import FIXTURES_V2 as FIXTURES

if TYPE_CHECKING:
    from collections.abc import Callable

    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2 import EvohomeClient
    from evohomeasync2.typedefs import EvoLocStatusResponseT, EvoZonStatusResponseT


# A fixture with a single location, gateway & TCS that has both zones and a DHW
def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    folders = [Path(FIXTURES) / "default"]

    if missing := [p for p in folders if not p.is_dir()]:
        raise pytest.fail(
            f"Missing fixture folder(s): {', '.join(str(p) for p in missing)}"
        )

    metafunc.parametrize(
        "fixture_folder", sorted(folders), ids=(p.name for p in sorted(folders))
    )


def test_tcs_status_requires_zones(
    fixture_folder: Path,
) -> None:
    """A TCS status with no zones should fail validation, as does its config."""

    (status_file,) = fixture_folder.glob("status_*.json")
    status = json.loads(status_file.read_text())

    SCH_STATUS = factory_loc_status()
    _ = SCH_STATUS(status)  # the unaltered fixture is valid

    status[S2_GATEWAYS][0][S2_TEMPERATURE_CONTROL_SYSTEMS][0][S2_ZONES] = []

    with pytest.raises(vol.Invalid):
        SCH_STATUS(status)


def _drop_gateway(status: EvoLocStatusResponseT) -> None:
    status[SZ_GATEWAYS].clear()


def _drop_tcs(status: EvoLocStatusResponseT) -> None:
    status[SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS].clear()


def _drop_dhw(status: EvoLocStatusResponseT) -> None:
    del status[SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0][SZ_DHW]


def _drop_zone(status: EvoLocStatusResponseT) -> None:
    status[SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0][SZ_ZONES].pop()


@pytest.mark.parametrize(
    ("mutate", "entity", "is_updated"),
    [
        (_drop_gateway, "gateway_id", False),
        (_drop_tcs, "system_id", False),
        (_drop_dhw, "dhw_id", True),
        (_drop_zone, "zone_id", True),
    ],
    ids=["gateway", "tcs", "dhw", "zone"],
)
async def test_status_missing_known_entity(
    ec2: EvohomeClient,
    *,
    mutate: Callable[[EvoLocStatusResponseT], None],
    entity: str,
    is_updated: bool,
) -> None:
    """A status that omits a configured entity should raise, after updating the rest."""

    loc = get_loc(ec2)
    zone = loc.gateways[0].systems[0].zones[0]  # is never the one dropped

    status = await loc._get_status(_update=False)
    mutate(status)

    zone._status = None

    with pytest.raises(exc.StaleConfigError, match=entity):
        loc._update_status(status)

    assert (zone._status is not None) is is_updated


async def test_status_missing_known_entity_warns_once(
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A status that omits a configured entity should log a warning, but only once."""

    loc = get_loc(ec2)

    status = await loc._get_status(_update=False)
    stale_status = await loc._get_status(_update=False)
    _drop_zone(stale_status)

    def warnings() -> list[str]:
        return [r.message for r in caplog.records if r.levelno == logging.WARNING]

    with caplog.at_level(logging.WARNING):
        with patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=stale_status)):
            await loc.get_status()
            await loc.get_status()

        (warning,) = warnings()  # i.e. is logged only once
        assert "has no entry for zone_id=" in warning

        with patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=status)):
            await loc.get_status()  # the entity is back, so no warning

        assert warnings() == [warning]

        with patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=stale_status)):
            await loc.get_status()  # the entity is absent again, so warn again

        assert warnings() == [warning, warning]


async def test_status_missing_known_entity_raises_if_asked(
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A status that omits a configured entity should raise, if asked to do so."""

    loc = get_loc(ec2)
    zone = loc.gateways[0].systems[0].zones[0]  # is never the one dropped

    stale_status = await loc._get_status(_update=False)
    _drop_zone(stale_status)

    with (
        caplog.at_level(logging.WARNING),
        patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=stale_status)),
    ):
        zone._status = None

        with pytest.raises(exc.StaleConfigError, match="zone_id="):
            await loc.get_status(raise_on_stale_config=True)

        _ = zone.status  # the others were updated before the raise (else would raise)

    assert not caplog.records  # it is raised, and not logged


async def test_status_missing_known_entity_raises_if_asked_via_update(
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The deprecated update() methods should pass raise_on_stale_config on."""

    loc = get_loc(ec2)

    stale_status = await loc._get_status(_update=False)
    _drop_zone(stale_status)

    with (
        caplog.at_level(logging.WARNING),
        patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=stale_status)),
    ):
        with (
            pytest.warns(DeprecationWarning, match=r"use \.get_status\(\)"),
            pytest.raises(exc.StaleConfigError, match="zone_id="),
        ):
            await loc.update(raise_on_stale_config=True)  # ty: ignore[deprecated]

        with (
            pytest.warns(
                DeprecationWarning,
                match=r"use \.setup\(\), then Location\.get_status\(\)",
            ),
            pytest.raises(exc.StaleConfigError, match="zone_id="),
        ):
            await ec2.update(raise_on_stale_config=True)  # ty: ignore[deprecated]

    assert not caplog.records  # it is raised, and not logged


async def test_status_unknown_entity_is_tolerated(
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A status that has an entity absent from the config should only log a warning."""

    loc = get_loc(ec2)
    tcs = loc.gateways[0].systems[0]

    status = await loc._get_status(_update=False)
    zones = status[SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0][SZ_ZONES]
    zones.append(zones[0] | {SZ_ZONE_ID: "9999999"})

    loc._update_status(status)

    assert "zone_id='9999999' not known" in caplog.text
    assert len(tcs.zones) == len(zones) - 1


async def test_status_unknown_gateway_is_tolerated(
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A status that has a gateway absent from the config should only log a warning."""

    loc = get_loc(ec2)

    status = await loc._get_status(_update=False)
    status[SZ_GATEWAYS].append(status[SZ_GATEWAYS][0] | {SZ_GATEWAY_ID: "9999999"})

    loc._update_status(status)

    msg = (
        f"{loc}: gateway_id='9999999' not known"
        ", (has the location configuration changed?)"
    )
    assert [r.message for r in caplog.records] == [msg]
    assert len(loc.gateways) == 1


# The time of the last status (see also tests/public/test_v2_last_fetched.py)...


async def test_status_last_fetched_if_not_updated(
    ec2: EvohomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A status that is fetched, but not applied, should not change the time."""

    loc = get_loc(ec2)

    await loc.get_status()
    last_fetched = loc.status_last_fetched
    assert last_fetched is not None

    freezer.tick(td(minutes=5))
    await loc._get_status(_update=False)

    assert loc.status_last_fetched == last_fetched


async def test_status_last_fetched_if_cascade_raises(
    ec2: EvohomeClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A status that is only partly applied should not change the time."""

    loc = get_loc(ec2)
    zone = loc.gateways[0].systems[0].zones[1]  # so the first is updated

    await loc.get_status()
    last_fetched = loc.status_last_fetched
    assert last_fetched is not None

    freezer.tick(td(minutes=5))
    with (
        patch.object(zone, "_update_status", side_effect=KeyError("test")),
        pytest.raises(KeyError, match="test"),
    ):
        await loc.get_status()

    assert loc.status_last_fetched == last_fetched


# A zone's faults: each is logged (as a warning) when it becomes active, again daily
# while it stays active, and (as info) when it clears...


def _zone_status(
    status: EvoLocStatusResponseT,
    zone_id: str,
) -> EvoZonStatusResponseT:
    """Return the status of a zone, from that of its location."""

    tcs = status[SZ_GATEWAYS][0][SZ_TEMPERATURE_CONTROL_SYSTEMS][0]
    (zone,) = (z for z in tcs[SZ_ZONES] if z[SZ_ZONE_ID] == zone_id)
    return zone


async def test_zone_fault_cleared(
    ec2: EvohomeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A fault that is no longer active is dropped, and its clearing is logged."""

    loc = get_loc(ec2)
    zone = loc.gateways[0].systems[0].zones[0]

    (fault,) = zone.active_faults  # the fixture's zone has one fault
    since = fault[SZ_SINCE].isoformat()

    status = await loc._get_status(_update=False)
    _zone_status(status, zone.id)[SZ_ACTIVE_FAULTS] = []

    with (
        caplog.at_level(logging.INFO),
        patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=status)),
    ):
        await loc.get_status()

    assert zone.active_faults == ()
    assert [r.message for r in caplog.records if r.levelno == logging.INFO] == [
        f"{zone}: Fault cleared: {since} {fault[SZ_FAULT_TYPE]}"
    ]


async def test_zone_fault_logged_daily(
    ec2: EvohomeClient,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A fault that stays active is logged again, but only once a day."""

    loc = get_loc(ec2)
    zone = loc.gateways[0].systems[0].zones[0]

    (fault,) = zone.active_faults  # the fixture's zone has one fault, logged at setup
    since = fault[SZ_SINCE].isoformat()

    status = await loc._get_status(_update=False)  # the fault is still active

    def warnings() -> list[str]:  # another zone has a fault too
        return [
            r.message
            for r in caplog.records
            if r.levelno == logging.WARNING and r.message.startswith(f"{zone}: ")
        ]

    with (
        caplog.at_level(logging.WARNING),
        patch("evohomeasync2.auth.Auth.get", AsyncMock(return_value=status)),
    ):
        freezer.tick(td(hours=23))
        await loc.get_status()
        assert warnings() == []  # it has not been a day

        freezer.tick(td(hours=2))
        await loc.get_status()
        assert warnings() == [
            f"{zone}: Active fault: {since} {fault[SZ_FAULT_TYPE]}"
        ]  # it has been over a day

        await loc.get_status()
        assert len(warnings()) == 1  # it has not been a day since then

    assert zone.active_faults == (fault,)
