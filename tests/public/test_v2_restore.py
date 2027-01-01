"""Test that restoring the schedules of a TCS follows the comm task of each."""

from __future__ import annotations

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

    with caplog.at_level(logging.DEBUG), patch.object(CommTask, "wait", wait):
        assert await tcs.restore_schedules(backup) is True

    num = len(_ids(tcs))
    assert puts_so_far == list(range(1, num + 1))

    assert f"{num} of {num} appear to have been restored" in caplog.text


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
    warnings = [r.message for r in caplog.records if r.message.startswith(message)]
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
    assert f"Failed to restore schedule of {ids[0]}" in caplog.text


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
    ],
    ids=["connection", "rate_limit", "authentication"],
)
async def test_raises_if_error_would_recur(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    error: EvohomeError,
) -> None:
    """An error that isn't because of the schedule is raised, and stops the restore."""

    ids = _ids(tcs)
    put_requests.side_effect = [PUT_RESPONSE_V2, error]

    with pytest.raises(type(error)) as exc_info:
        await tcs.restore_schedules(backup)

    assert exc_info.value is error
    assert put_requests.await_count == len(ids[:2])  # not the others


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
    assert f"Unable to confirm restore of schedule of {ids[1]}" in caplog.text

    not_attempted = [m for m in caplog.messages if "not attempted" in m]
    assert len(not_attempted) == len(ids[2:])
    assert all(i in m for i, m in zip(ids[2:], not_attempted, strict=True))
