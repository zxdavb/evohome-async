"""Test the commands of the CLI that output a status: dump-location, get-system-mode."""

from __future__ import annotations

import json
from datetime import UTC, datetime as dt
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from asyncclick.testing import CliRunner

from evohome_cli.client import dump_location, get_locations, get_system_mode
from tests.common import has_status
from tests.fakes import FIXTURES_V2

if TYPE_CHECKING:
    from pathlib import Path

    from asyncclick import Command

    from evohomeasync2 import ControlSystem, EvohomeClient, Location, Zone


# every system that has a location, as what is in a status (e.g. datetimes) varies
_SYSTEMS = sorted(
    p.name
    for p in FIXTURES_V2.iterdir()
    if p.is_dir() and has_status(p) and p.name != "null_system_0"
)


@pytest.fixture
def fixture_folder(request: pytest.FixtureRequest) -> Path:
    """Return the folder of a system, by its name (via indirect parametrization)."""
    folder: Path = FIXTURES_V2 / request.param
    return folder


@pytest.mark.parametrize("fixture_folder", _SYSTEMS, indirect=True)
async def test_dump_location(
    ec2: EvohomeClient,
) -> None:
    """The output is JSON, of the config and the status of the location."""

    loc = ec2.locations[0]

    result = await CliRunner().invoke(
        dump_location, ["--loc-idx", "0"], obj={"ec2": ec2}
    )

    assert result.exit_code == 0

    output = json.loads(result.stdout)
    assert output["config"]["location_info"]["location_id"] == loc.id
    assert len(output["config"]["gateways"]) == len(loc.gateways)
    assert len(output["status"]["gateways"]) == len(loc.gateways)


def _zones(output: str, key: str) -> list[dict[str, Any]]:
    """Return the zones of the first TCS, from the config or status of the output."""
    tcs = json.loads(output)[key]["gateways"][0]["temperature_control_systems"][0]
    zones: list[dict[str, Any]] = tcs["zones"]
    return zones


@pytest.mark.parametrize("fixture_folder", ["enums_unknown"], indirect=True)
async def test_dump_location_ghost_zones(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """The config includes the zones that the client ignores (ghost zones)."""

    result = await CliRunner().invoke(dump_location, [], obj={"ec2": ec2})

    zone_ids = {z["zone_id"] for z in _zones(result.stdout, "config")}
    assert zone_ids > set(tcs.zone_by_id)


@pytest.mark.parametrize("fixture_folder", ["default"], indirect=True)
@pytest.mark.parametrize("key", ["config", "status"])
async def test_dump_location_redacted(
    ec2: EvohomeClient,
    loc: Location,
    zone: Zone,
    key: str,
) -> None:
    """Names and MAC addresses are redacted, unless --no-redact (but ids never are)."""

    obj = {"ec2": ec2}
    secrets = {"config": ["My Home", "David", "00D02DEE4E56"], "status": []}[key]
    secrets.append(zone.name)

    default = (await CliRunner().invoke(dump_location, [], obj=obj)).stdout
    full = (await CliRunner().invoke(dump_location, ["--no-redact"], obj=obj)).stdout

    default_part = json.dumps(json.loads(default)[key])
    full_part = json.dumps(json.loads(full)[key])

    for secret in secrets:
        assert f'"{secret}"' not in default_part
        assert f'"{secret}"' in full_part

    assert loc.id in default_part
    assert zone.id in default_part


@pytest.mark.parametrize("fixture_folder", ["default"], indirect=True)
async def test_dump_location_removed(
    ec2: EvohomeClient,
    loc: Location,
) -> None:
    """If the location is no longer the user's, the error says so."""

    with patch.object(ec2.auth, "get", AsyncMock(return_value=[])):
        result = await CliRunner().invoke(dump_location, [], obj={"ec2": ec2})

    assert result.exit_code == 1
    assert f"{loc} is no longer one of the user's locations" in result.stderr


@pytest.mark.parametrize("fixture_folder", ["system_007"], indirect=True)
async def test_dump_location_by_idx(
    ec2: EvohomeClient,
) -> None:
    """The location is that of the --loc-idx."""

    result = await CliRunner().invoke(
        dump_location, ["--loc-idx", "1"], obj={"ec2": ec2}
    )

    assert result.exit_code == 0

    output = json.loads(result.stdout)
    assert output["config"]["location_info"]["location_id"] == ec2.locations[1].id
    assert output["status"]["location_id"] == ec2.locations[1].id


@pytest.mark.parametrize("fixture_folder", ["system_007"], indirect=True)
@pytest.mark.parametrize(
    "command", [dump_location, get_system_mode], ids=lambda c: c.name
)
async def test_loc_idx_required(
    ec2: EvohomeClient,
    command: Command,
) -> None:
    """If there is more than one location, it must be specified: the error lists them."""

    result = await CliRunner().invoke(command, [], obj={"ec2": ec2})

    assert result.exit_code == 1
    assert "There is more than one location, so use --loc-idx" in result.stderr
    for i, loc in enumerate(ec2.locations):
        assert f"{i}: {loc.name} ({loc.id})" in result.stderr
    assert not result.stdout  # which is for the JSON only


@pytest.mark.parametrize("fixture_folder", ["system_007"], indirect=True)
async def test_get_locations(
    ec2: EvohomeClient,
) -> None:
    """Each location is listed with its idx."""

    result = await CliRunner().invoke(get_locations, [], obj={"ec2": ec2})

    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        f"{i}: {loc.name} ({loc.id})" for i, loc in enumerate(ec2.locations)
    ]


@pytest.mark.parametrize("fixture_folder", ["hass_000000"], indirect=True)
async def test_get_system_mode_temporary(
    ec2: EvohomeClient,
) -> None:
    """The end of a temporary mode is output as an ISO 8601 datetime."""

    result = await CliRunner().invoke(get_system_mode, [], obj={"ec2": ec2})

    assert result.exit_code == 0

    output = json.loads(result.stdout)
    until = dt.fromisoformat(output.pop("time_until"))

    assert until == dt(2023, 10, 29, 23, 0, tzinfo=UTC)
    assert output == {"mode": "away", "is_permanent": False}


@pytest.mark.parametrize("fixture_folder", ["default"], indirect=True)
@pytest.mark.parametrize(
    "command", [dump_location, get_system_mode], ids=lambda c: c.name
)
async def test_loc_idx_out_of_range(
    ec2: EvohomeClient,
    command: Command,
) -> None:
    """A --loc-idx of no location is an error that says so."""

    result = await CliRunner().invoke(command, ["--loc-idx", "1"], obj={"ec2": ec2})

    assert result.exit_code == 1
    assert "loc-idx 1 is out of range (max idx: 0)" in result.stderr
    assert not result.stdout  # which is for the JSON only
