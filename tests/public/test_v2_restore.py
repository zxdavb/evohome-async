"""Test that restoring the schedules of a TCS follows the comm task of each."""

from __future__ import annotations

import asyncio
import logging
from http import HTTPStatus
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from evohomeasync2 import (
    ApiCallFailedError,
    ApiCallRejectedError,
    ApiConnectionFailedError,
    ApiRateLimitExceededError,
    AuthenticationFailedError,
    CommTask,
    CommTaskFailedError,
    EvohomeError,
)
from tests.fakes import FIXTURES_V2, PUT_RESPONSE_V2

if TYPE_CHECKING:
    from pathlib import Path

    from evohomeasync2 import ControlSystem
    from evohomeasync2.typedefs import EvoTcsSchedulesT


@pytest.fixture
def fixture_folder() -> Path:
    """Return the folder of a system that has a DHW."""
    folder: Path = FIXTURES_V2 / "default"
    return folder


@pytest.fixture
async def backup(
    tcs: ControlSystem,
) -> EvoTcsSchedulesT:
    """Return a backup of the TCS's schedules."""
    return await tcs.backup_schedules()


def _ids(tcs: ControlSystem) -> list[str]:
    """Return the IDs of the zones, then the DHW: the order they are restored in."""
    assert tcs.hotwater is not None
    return [*(z.id for z in tcs.zones), tcs.hotwater.id]


def _labels(tcs: ControlSystem) -> list[str]:
    """Return each as it is logged: only the zones have a name (in the same order)."""
    assert tcs.hotwater is not None
    return [*(f"{z} ({z.name})" for z in tcs.zones), str(tcs.hotwater)]


async def test_one_at_a_time(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each schedule is sent only once the comm task of the one before has ended."""

    puts_so_far: list[int] = []

    async def wait(*_: object, **__: object) -> None:
        puts_so_far.append(put_requests.await_count)

    with caplog.at_level(logging.INFO), patch.object(CommTask, "wait", wait):
        assert await tcs.restore_schedules(backup) is True

    labels = _labels(tcs)
    num = len(labels)
    assert puts_so_far == list(range(1, num + 1))

    assert [(r.levelno, r.message) for r in caplog.records] == [  # its progress
        (logging.INFO, f"{tcs} ({tcs.location.name}): {msg}")
        for msg in (
            f"Restoring {num} schedule(s), matched by ID...",
            *(
                f"Schedule sent to {label} ({i} of {num})"
                for i, label in enumerate(labels, start=1)
            ),
            f"{num} of {num} schedule(s) appear to have been restored",
        )
    ]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (CommTaskFailedError("has failed"), "Failed to restore"),
        (ApiCallFailedError("", status=HTTPStatus.BAD_GATEWAY), "Unable to confirm"),
        (ApiConnectionFailedError(""), "Unable to confirm"),
    ],
    ids=["failed", "bad_gateway", "connection"],
)
async def test_comm_task_error(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
    *,
    error: EvohomeError,
    message: str,
) -> None:
    """If a comm task fails, or can't be followed, the others are still restored."""

    ids = _ids(tcs)
    waits = [None, error, *[None] * (len(ids) - 2)]

    with patch.object(CommTask, "wait", side_effect=waits):
        assert await tcs.restore_schedules(backup) is False

    assert put_requests.await_count == len(ids)
    warnings = [r.message for r in caplog.records if message in r.message]
    assert len(warnings) == 1
    assert ids[1] in warnings[0]


async def test_rejected(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the vendor rejects a schedule, the others are still restored."""

    ids = _ids(tcs)
    error = ApiCallRejectedError("", status=HTTPStatus.BAD_REQUEST)
    put_requests.side_effect = [error, *[PUT_RESPONSE_V2] * (len(ids) - 1)]

    assert await tcs.restore_schedules(backup) is False

    assert put_requests.await_count == len(ids)
    assert f"Failed to restore schedule of {_labels(tcs)[0]}" in caplog.text


async def test_all_rejected(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
) -> None:
    """If the vendor rejects them all, the result is False (they are not invalid)."""

    put_requests.side_effect = ApiCallRejectedError("", status=HTTPStatus.BAD_REQUEST)

    assert await tcs.restore_schedules(backup) is False


@pytest.mark.parametrize(
    "error",
    [
        ApiConnectionFailedError(""),
        ApiRateLimitExceededError(""),
        AuthenticationFailedError(""),
        asyncio.CancelledError(),
    ],
    ids=["connection", "rate_limit", "authentication", "cancelled"],
)
async def test_raises_if_error_would_recur(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
    error: EvohomeError | asyncio.CancelledError,
) -> None:
    """An error that isn't because of the schedule is raised, and stops the restore.

    A warning says how far it got, as the system is left with only some restored.
    """

    ids = _ids(tcs)
    labels = _labels(tcs)
    put_requests.side_effect = [PUT_RESPONSE_V2, error]

    with pytest.raises(type(error)) as exc_info:
        await tcs.restore_schedules(backup)

    assert exc_info.value is error
    assert put_requests.await_count == len(ids[:2])  # not the others

    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        (
            f"{tcs} ({tcs.location.name}): Restore stopped at {labels[1]}, by {type(error).__name__};"
            f" appear to have been restored: {labels[0]};"
            f" not attempted: {', '.join(labels[2:])}"
        )
    ]


async def test_stops_if_no_result(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If a comm task takes too long, the others aren't sent (they'd be queued)."""

    ids = _ids(tcs)

    with patch.object(CommTask, "wait", side_effect=[None, TimeoutError()]):
        assert await tcs.restore_schedules(backup) is False

    assert put_requests.await_count == len(ids[:2])  # not the others
    assert f"Unable to confirm restore of schedule of {_labels(tcs)[1]}" in caplog.text

    (msg,) = (m for m in caplog.messages if "Restore stopped" in m)
    assert f"restored: {_labels(tcs)[0]};" in msg
    assert msg.endswith(f"not attempted: {', '.join(_labels(tcs)[2:])}")


@pytest.mark.parametrize(
    ("times", "expected"),
    [
        (("06:30:00", "22:00:00"), []),
        (
            ("06:30:00", "06:30:00"),
            ["has repeated times on monday: 06:30:00"],
        ),
        (
            ("06:33:00", "22:05:00"),
            ["has times that are not a multiple of 10 minutes: 06:33:00, 22:05:00"],
        ),
        (
            ("06:33:00", "06:33:00"),
            [
                "has repeated times on monday: 06:33:00",
                "has times that are not a multiple of 10 minutes: 06:33:00",
            ],
        ),
    ],
    ids=["valid", "repeated", "off_resolution", "both"],
)
@pytest.mark.parametrize("is_dhw", [False, True], ids=["zone", "dhw"])
async def test_warns_of_odd_times(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
    *,
    times: tuple[str, ...],
    expected: list[str],
    is_dhw: bool,
) -> None:
    """Schedules with times that may be a mistake are restored, with a warning."""

    child = tcs.hotwater if is_dhw else tcs.zones[0]
    assert child is not None

    monday = (backup["dhw"] if is_dhw else backup["zones"][0])["daily_schedules"][0]
    assert monday["day_of_week"] == "monday"
    for switchpoint, time_of_day in zip(monday["switchpoints"], times, strict=False):
        switchpoint["time_of_day"] = time_of_day
    del monday["switchpoints"][len(times) :]

    with patch.object(CommTask, "wait"):
        assert await tcs.restore_schedules(backup) is True

    assert put_requests.await_count == len(_ids(tcs))

    label = f"Schedule of {_labels(tcs)[-1 if is_dhw else 0]}"
    prefix = f"{tcs} ({tcs.location.name}): {label}"
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        f"{prefix} {text}" for text in expected
    ]


@pytest.mark.usefixtures("put_requests")
@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
async def test_warns_of_renamed_zone(
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
    *,
    match_by_name: bool,
) -> None:
    """A zone matched by ID that has another name is restored, with a warning."""

    zone = tcs.zones[0]
    if match_by_name:  # then, it is the ID that is ignored
        backup["zones"][0]["zone_id"] = "1234567"
    else:
        backup["zones"][0]["name"] = "Old Name"
        del backup["zones"][1]["name"]  # isn't a rename

    with patch.object(CommTask, "wait"):
        assert await tcs.restore_schedules(backup, match_by_name=match_by_name) is True

    prefix = f"{tcs} ({tcs.location.name}): Schedule of {zone} ({zone.name})"
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == (
        [] if match_by_name else [f"{prefix} has another name in the backup: Old Name"]
    )
