"""Test the command of the CLI that restores schedules: set-schedules."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from asyncclick.testing import CliRunner

from evohome_cli.client import set_schedules
from evohomeasync2 import CommTask, CommTaskFailedError
from tests.fakes import FIXTURES_V2

if TYPE_CHECKING:
    from pathlib import Path

    from evohomeasync2 import ControlSystem, EvohomeClient, Zone


@pytest.fixture
def fixture_folder() -> Path:
    """Return the folder of a system."""
    folder: Path = FIXTURES_V2 / "default"
    return folder


async def _invoke(ec2: EvohomeClient, backup: Any) -> Any:
    return await CliRunner().invoke(
        set_schedules, ["-i", "-"], obj={"ec2": ec2}, input=json.dumps(backup)
    )


@pytest.mark.usefixtures("put_requests")
async def test_set_schedules(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """A backup is restored."""

    result = await _invoke(ec2, await tcs.get_schedules())

    assert result.exit_code == 0


@pytest.mark.usefixtures("put_requests")
async def test_set_schedules_failed(
    ec2: EvohomeClient,
    tcs: ControlSystem,
    zone: Zone,
) -> None:
    """If a schedule is not restored, the user is told which (sans a traceback)."""

    backup = await tcs.get_schedules()

    with patch.object(CommTask, "wait", side_effect=CommTaskFailedError("")):
        result = await _invoke(ec2, backup)

    assert result.exit_code == 1
    assert f"failed: {zone.id}" in result.stderr


@pytest.mark.usefixtures("put_requests")
async def test_set_schedules_invalid(
    ec2: EvohomeClient,
) -> None:
    """If the backup is invalid, the user is told why (sans a traceback)."""

    result = await _invoke(ec2, {})

    assert result.exit_code == 1
    assert "Invalid schedules" in result.stderr
