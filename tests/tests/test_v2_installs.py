"""Test the instantiation of the v2 entities."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import yaml

from _evohome import exceptions as exc
from evohomeasync2.const import SZ_DAILY_SCHEDULES, SZ_DHW_ID, SZ_NAME, SZ_ZONE_ID

from .common import serializable_attrs
from .conftest import FIXTURES_V2 as FIXTURES
from .const import PUT_RESPONSE_V2

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory
    from syrupy.assertion import SnapshotAssertion

    from evohomeasync2 import EvohomeClient as EvohomeClientV2
    from evohomeasync2.control_system import ControlSystem
    from evohomeasync2.gateway import Gateway
    from evohomeasync2.location import Location
    from evohomeasync2.typedefs import EvoScheduleDhwT, EvoScheduleZoneT


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    folders = [
        p for p in Path(FIXTURES).glob("*") if p.is_dir() and not p.name.startswith("_")
    ]

    if not folders:
        raise pytest.fail("Missing fixture folder(s)")

    metafunc.parametrize(
        "fixture_folder", sorted(folders), ids=(p.name for p in sorted(folders))
    )


def _first_system(
    ec2: EvohomeClientV2,
) -> tuple[Location, Gateway, ControlSystem] | None:
    for location in ec2.locations:
        for gateway in location.gateways:
            if gateway.systems:
                return location, gateway, gateway.systems[0]
    return None


async def test_system_snapshot(
    ec2: EvohomeClientV2,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the user account schema against the corresponding JSON."""

    freezer.move_to("2025-01-01T00:00:00+00:00")

    # architecture is: loc -> gwy -> tcs -> dhw|zon

    for loc in ec2.locations:  # is 0-many
        assert serializable_attrs(loc) == snapshot(name=f"loc_{loc.id}")

        for gwy in loc.gateways:  # is 0-1
            assert serializable_attrs(gwy) == snapshot(name=f"loc_{loc.id}_gwy")

            for tcs in gwy.systems:  # is 0-1 (may be exactly 1)
                assert serializable_attrs(tcs) == snapshot(name=f"loc_{loc.id}_tcs")

                if dhw := tcs.hotwater:  # is 0-1
                    await dhw.get_schedule()
                    assert serializable_attrs(dhw) == snapshot(name=f"loc_{loc.id}_dhw")

                errors = {}
                for z in tcs.zones:  # is 1-12
                    try:  # the schedule is needed for serializable_attrs(z), below
                        await z.get_schedule()
                    except exc.InvalidGetScheduleError as err:  # e.g. system_006
                        errors[z.id] = str(err)
                if errors:
                    assert errors == snapshot(name=f"loc_{loc.id}_zon_err")

                zones = {z.id: serializable_attrs(z) for z in tcs.zones}
                assert yaml.dump(zones, indent=4) == snapshot(name=f"loc_{loc.id}_zon")


async def test_system_schedules(
    ec2: EvohomeClientV2,
    freezer: FrozenDateTimeFactory,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the user account schema against the corresponding JSON."""

    freezer.move_to("2025-01-01T00:00:00+00:00")

    hierarchy = _first_system(ec2)
    if hierarchy is None:
        pytest.skip("Fixture has no location->gateway->TCS hierarchy")

    _, _, tcs = hierarchy

    schedules = await tcs.get_schedules()

    assert schedules == snapshot(name=f"{tcs.id}_schedules")  # needs freezer

    with patch("_evohome.auth.AbstractAuth.request", return_value=PUT_RESPONSE_V2):
        result = await tcs.set_schedules(schedules)
    assert result is True

    with patch("_evohome.auth.AbstractAuth.request", return_value=PUT_RESPONSE_V2):
        result = await tcs.set_schedules(schedules, match_by_name=True)
    assert result is True

    data = []
    for z in tcs.zones:
        with contextlib.suppress(exc.InvalidGetScheduleError):  # e.g. system_006
            data.append((z.this_switchpoint, z.next_switchpoint))
    if dhw := tcs.hotwater:
        data.append((dhw.this_switchpoint, dhw.next_switchpoint))

    assert data == snapshot(name="switchpoints")  # needs freezer


async def test_system_names(
    ec2: EvohomeClientV2,
) -> None:
    """Test that a TCS is named after its location, and a DHW after its TCS."""

    for loc in ec2.locations:
        if (tcs := loc.tcs) is None:
            continue

        assert tcs.name == loc.name
        if dhw := tcs.hotwater:
            assert dhw.name == f"{loc.name} DHW"


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
async def test_restore_schedules(
    ec2: EvohomeClientV2,
    *,
    match_by_name: bool,
) -> None:
    """Test that restoring by id ignores names, and restoring by name ignores ids.

    When restoring by name, the DHW is matched by type (a TCS has 0-1 DHW zones).
    """

    hierarchy = _first_system(ec2)
    if hierarchy is None or (dhw := hierarchy[2].hotwater) is None:
        pytest.skip("Fixture has no location->gateway->TCS->DHW hierarchy")

    _, _, tcs = hierarchy

    # change whichever of the ids/names is not matched: the DHW's name changes either way
    backup: list[EvoScheduleDhwT | EvoScheduleZoneT] = []
    for sch in await tcs.get_schedules():
        if SZ_ZONE_ID in sch:
            backup.append(
                {
                    SZ_ZONE_ID: f"9{sch[SZ_ZONE_ID]}"
                    if match_by_name
                    else sch[SZ_ZONE_ID],
                    SZ_NAME: sch[SZ_NAME] if match_by_name else "Renamed Zone",
                    SZ_DAILY_SCHEDULES: sch[SZ_DAILY_SCHEDULES],
                }
            )
        else:
            backup.append(
                {
                    SZ_DHW_ID: f"9{sch[SZ_DHW_ID]}"
                    if match_by_name
                    else sch[SZ_DHW_ID],
                    SZ_NAME: "Another Home DHW",
                    SZ_DAILY_SCHEDULES: sch[SZ_DAILY_SCHEDULES],
                }
            )

    with (
        patch("_evohome.auth.AbstractAuth.request", return_value=PUT_RESPONSE_V2),
        patch.object(dhw, "set_schedule", wraps=dhw.set_schedule) as mock,
    ):
        result = await tcs.set_schedules(backup, match_by_name=match_by_name)

    assert result is True
    mock.assert_awaited_once()
