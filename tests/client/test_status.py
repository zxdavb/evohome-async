"""Test the commands of the CLI that output a status: dump-location, get-system-mode."""

from __future__ import annotations

import json
from datetime import UTC, datetime as dt
from typing import TYPE_CHECKING

import pytest
from asyncclick.testing import CliRunner

from evohome_cli.client import dump_location, get_system_mode
from tests.common import has_status
from tests.fakes import FIXTURES_V2

if TYPE_CHECKING:
    from pathlib import Path

    from asyncclick import Command

    from evohomeasync2 import EvohomeClient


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

    result = await CliRunner().invoke(dump_location, [], obj={"ec2": ec2})

    assert result.exit_code == 0

    output = json.loads(result.stdout)
    assert output["config"]["location_id"] == loc.id
    assert len(output["status"]["gateways"]) == len(loc.gateways)


@pytest.mark.parametrize("fixture_folder", ["system_007"], indirect=True)
async def test_dump_location_by_idx(
    ec2: EvohomeClient,
) -> None:
    """The location is that of the --loc-idx."""

    result = await CliRunner().invoke(
        dump_location, ["--loc-idx", "1"], obj={"ec2": ec2}
    )

    assert result.exit_code == 0
    assert json.loads(result.stdout)["status"]["location_id"] == ec2.locations[1].id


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
