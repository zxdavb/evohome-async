"""Test the get-schedule command of the CLI."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from asyncclick import UsageError
from asyncclick.testing import CliRunner

from evohome_cli.client import get_schedule
from tests.fakes import FIXTURES_V2

if TYPE_CHECKING:
    from pathlib import Path

    from asyncclick.testing import Result

    from evohomeasync2 import ControlSystem, EvohomeClient, HotWater, Zone


@pytest.fixture
def fixture_folder() -> Path:
    return FIXTURES_V2 / "default"


async def _get_schedule(ec2: EvohomeClient, *args: str) -> Result:
    """Invoke the command, as the CLI would once it has set up the client."""
    return await CliRunner().invoke(get_schedule, args, obj={"ec2": ec2})


async def test_zone(
    ec2: EvohomeClient,
    zone: Zone,
) -> None:
    """A zone is identified by the vendor's id."""

    result = await _get_schedule(ec2, zone.id)

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        zone.id: {"name": zone.name, "schedule": await zone.get_schedule()}
    }


@pytest.mark.parametrize("zone_id", ["HW", "hw"])
async def test_dhw(
    ec2: EvohomeClient,
    dhw: HotWater,
    zone_id: str,
) -> None:
    """The DHW is identified by HW, in either case."""

    result = await _get_schedule(ec2, zone_id)

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        dhw.id: {"name": dhw.name, "schedule": await dhw.get_schedule()}
    }


async def test_dhw_none(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """If there is no DHW, the error says so."""

    with patch.object(tcs, "hotwater", None):
        result = await _get_schedule(ec2, "HW")

    assert result.exit_code == 1
    assert "This system has no DHW" in result.stderr


async def test_zone_unknown(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """If there is no such zone, the error lists the ids (and names) there are."""

    result = await _get_schedule(ec2, "00")

    assert result.exit_code == 1
    assert "Zone '00' not found" in result.stderr
    assert all(f"{z.id} ({z.name})" in result.stderr for z in tcs.zones)
    assert "HW)" in result.stderr
    assert not result.stdout  # which is for the schedule only


@pytest.mark.parametrize("zone_id", ["", "Kitchen", "3432521x"])
async def test_zone_id_invalid(
    ec2: EvohomeClient,
    zone_id: str,
) -> None:
    """An argument that is neither an id nor HW is a usage error."""

    result = await _get_schedule(ec2, zone_id)

    assert result.exit_code == UsageError.exit_code
    assert "must be the ID of a zone" in result.stderr
