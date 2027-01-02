"""Test the commands of the CLI that backup/restore: get-schedules, set-schedules."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest
from asyncclick.testing import CliRunner

from evohome_cli.client import cli, get_schedules, main, set_schedules
from evohomeasync2 import CommTask, CommTaskFailedError, InvalidSetScheduleError
from tests.fakes import FIXTURES_V2

if TYPE_CHECKING:
    from pathlib import Path

    from asyncclick.testing import Result

    from evohomeasync2 import ControlSystem, EvohomeClient


@pytest.fixture
def fixture_folder() -> Path:
    """Return the folder of a system."""
    folder: Path = FIXTURES_V2 / "default"
    return folder


async def _set_schedules(ec2: EvohomeClient, content: str, *args: str) -> Result:
    """Invoke the command, as the CLI would once it has set up the client."""
    return await CliRunner().invoke(
        set_schedules, ["-", *args], obj={"ec2": ec2}, input=content
    )


async def test_get_schedules(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """The schedules are written as JSON."""

    result = await CliRunner().invoke(get_schedules, [], obj={"ec2": ec2})

    assert result.exit_code == 0
    assert json.loads(result.stdout) == await tcs.backup_schedules()

    num = len(tcs.zones) + 1  # and the DHW
    assert result.stderr == (
        f"Retrieving the schedules of {tcs.location.name}...\n"
        f"Retrieved {num} schedule(s).\n"
    )


async def test_get_schedules_to_file(
    ec2: EvohomeClient,
    tcs: ControlSystem,
    tmp_path: Path,
) -> None:
    """If the schedules are written to a file, the user is told so."""

    file = tmp_path / "backup.json"
    result = await CliRunner().invoke(get_schedules, [str(file)], obj={"ec2": ec2})

    assert result.exit_code == 0
    assert json.loads(file.read_text()) == await tcs.backup_schedules()
    assert result.stderr.endswith(f" schedule(s), saved to {file}.\n")
    assert not result.stdout


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
async def test_set_schedules(
    put_requests: AsyncMock,
    ec2: EvohomeClient,
    tcs: ControlSystem,
    *,
    match_by_name: bool,
) -> None:
    """A backup is restored, with its schedules matched by ID, or by name."""

    backup = await tcs.backup_schedules()
    for sch in backup["zones"]:  # whichever isn't used is ignored
        sch["zone_id" if match_by_name else "name"] = "9999999"

    args = ["--match-by-name"] if match_by_name else []
    result = await _set_schedules(ec2, json.dumps(backup), *args)

    assert result.exit_code == 0
    assert result.stderr.endswith("The schedules appear to have been restored.\n")
    assert put_requests.await_count == len(tcs.zones) + 1  # and the DHW


@pytest.mark.usefixtures("put_requests")
async def test_set_schedules_shows_progress(
    ec2: EvohomeClient,
    tcs: ControlSystem,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The library's log of its progress is enabled, but only during the restore."""

    backup = await tcs.backup_schedules()
    num = len(tcs.zones) + 1  # and the DHW

    caplog.set_level(logging.WARNING, logger=ec2.logger.name)
    caplog.handler.setLevel(logging.NOTSET)  # or, it would drop any info

    await _set_schedules(ec2, json.dumps(backup))

    assert ec2.logger.level == logging.WARNING
    assert f"({num} of {num})" in caplog.text


@pytest.mark.usefixtures("put_requests")
async def test_set_schedules_failed(
    ec2: EvohomeClient,
    tcs: ControlSystem,
) -> None:
    """If a schedule is not restored, the user is told so."""

    backup = await tcs.backup_schedules()
    del backup["zones"][1]["zone_id"]  # so, it has no match

    waits = [CommTaskFailedError(""), *[None] * (len(tcs.zones) - 2), TimeoutError()]
    with patch.object(CommTask, "wait", side_effect=waits):
        result = await _set_schedules(ec2, json.dumps(backup))

    assert result.exit_code == 1
    assert result.stderr.endswith(
        "Some schedules may not have been restored (see the warnings, above):\n"
        f"- {tcs.zones[0].id}: failed\n"
        "- (no id): unmatched\n"
        "- DHW: unconfirmed\n"
    )


async def test_set_schedules_not_json(
    put_requests: AsyncMock,
    ec2: EvohomeClient,
) -> None:
    """If the input is not JSON, the user is told so."""

    result = await _set_schedules(ec2, "{'zones': []}")

    assert result.exit_code == 1
    assert "not valid JSON" in result.stderr
    put_requests.assert_not_awaited()


async def test_help_without_authenticating() -> None:
    """The help of a command is shown without asking for the user's credentials."""

    with patch("evohome_cli.client.EvohomeClient") as mock:
        result = await CliRunner().invoke(cli, ["set-schedules", "--help"], obj={})

    assert result.exit_code == 0
    assert "--loc-idx" in result.stdout
    assert "Username" not in result.output
    mock.assert_not_called()


def test_main_library_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """If the library raises, the user is shown its message (and not a traceback)."""

    err = InvalidSetScheduleError("Invalid schedules: ...")

    with (
        patch("evohome_cli.client.cli", AsyncMock(side_effect=err)),
        pytest.raises(SystemExit) as exc_info,
    ):
        main()

    assert exc_info.value.code == 1
    assert capsys.readouterr().err == "Error: Invalid schedules: ...\n"
