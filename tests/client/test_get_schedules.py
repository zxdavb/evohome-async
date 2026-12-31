"""Test the command of the CLI that backs up schedules: get-schedules."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from asyncclick.testing import CliRunner

from evohome_cli.client import get_schedules
from evohomeasync2 import ControlSystem, InvalidGetScheduleError
from tests.fakes import FIXTURES_V2

if TYPE_CHECKING:
    from pathlib import Path

    from evohomeasync2 import EvohomeClient


@pytest.fixture
def fixture_folder() -> Path:
    """Return the folder of a system."""
    folder: Path = FIXTURES_V2 / "default"
    return folder


async def test_get_schedules(ec2: EvohomeClient, tcs: ControlSystem) -> None:
    """The schedules are written as JSON."""

    result = await CliRunner().invoke(get_schedules, [], obj={"ec2": ec2})

    assert result.exit_code == 0
    assert json.loads(result.stdout) == await tcs.get_schedules()


async def test_get_schedules_none(ec2: EvohomeClient) -> None:
    """If there are no schedules, the user is told so (sans a traceback)."""

    err = InvalidGetScheduleError("There are no schedules")

    with patch.object(ControlSystem, "get_schedules", side_effect=err):
        result = await CliRunner().invoke(get_schedules, [], obj={"ec2": ec2})

    assert result.exit_code == 1
    assert "There are no schedules" in result.output
    assert isinstance(result.exception, SystemExit)
