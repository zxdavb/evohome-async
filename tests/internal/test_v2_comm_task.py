"""Test the handling of comm tasks (the result of a PUT)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime as dt, timedelta as td
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest

from _evohome.auth import AbstractAuth
from evohomeasync2 import (
    ApiCallErrorReason,
    BadApiResponseError,
    CommTask,
    CommTaskFailedError,
)
from tests.fakes import FIXTURES_V2 as FIXTURES, PUT_RESPONSE_V2

if TYPE_CHECKING:
    from collections.abc import Generator
    from unittest.mock import AsyncMock as AsyncMockT

    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync2 import Zone
    from evohomeasync2.auth import Auth


TASK_ID = PUT_RESPONSE_V2["id"]


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    folders = [
        p for p in Path(FIXTURES).glob("*") if p.is_dir() and p.name == "default"
    ]

    if not folders:
        raise pytest.fail("Missing fixture folder(s)")

    metafunc.parametrize(
        "fixture_folder", sorted(folders), ids=(p.name for p in sorted(folders))
    )


@contextmanager
def patch_request(
    *, return_value: object = None, side_effect: list[object] | None = None
) -> Generator[AsyncMockT]:
    """Mock AbstractAuth.request(), and undo the ec2 fixture's patch of get()."""

    with (
        patch("evohomeasync2.auth.Auth.get", AbstractAuth.get),
        patch(
            "_evohome.auth.AbstractAuth.request",
            new_callable=AsyncMock,
            return_value=return_value,
            side_effect=side_effect,
        ) as mock,
    ):
        yield mock


def _task(state: str) -> dict[str, str]:
    """Return a comm task's state, as returned by AbstractAuth.request()."""
    return {"commtask_id": TASK_ID, "state": state}  # NOTE: is snake_case


async def test_put_returns_comm_task(
    zone: Zone,
) -> None:
    """Check a set_* method returns the PUT's comm task, without polling it."""

    with patch(
        "_evohome.auth.AbstractAuth.request",
        new_callable=AsyncMock,
        return_value=PUT_RESPONSE_V2,
    ) as mock_request:
        task = await zone.set_temperature(19.5)

    assert isinstance(task, CommTask)
    assert task.id == TASK_ID
    mock_request.assert_awaited_once()  # the PUT only (no GET of the task's state)

    # the task knows its PUT (so its errors can say which request has failed)
    assert str(task) == (
        f"CommTask(id='{TASK_ID}', put='temperatureZone/{zone.id}/heatSetpoint')"
    )


async def test_set_schedule_returns_comm_task(
    zone: Zone,
) -> None:
    """Check set_schedule() returns the PUT's comm task.

    Zone and HotWater share set_schedule() (only their schedule schema differs), so
    only a zone is tested.
    """

    schedule = await zone.get_schedule()

    with patch(
        "_evohome.auth.AbstractAuth.request",
        new_callable=AsyncMock,
        return_value=PUT_RESPONSE_V2,
    ) as mock_request:
        task = await zone.set_schedule(schedule)

    assert isinstance(task, CommTask)
    assert task.id == TASK_ID
    mock_request.assert_awaited_once()  # the PUT only (no GET of the task's state)


async def test_put_with_extra_key(
    zone: Zone,
) -> None:
    """Check a PUT's response with an unexpected key is still a comm task.

    Otherwise, a PUT that succeeded would raise CommTaskFailedError.
    """

    with patch(
        "_evohome.auth.AbstractAuth.request",
        new_callable=AsyncMock,
        return_value=PUT_RESPONSE_V2 | {"noSuchKey": "value"},
    ):
        task = await zone.reset()

    assert task.id == TASK_ID


async def test_put_with_bad_response(
    zone: Zone,
) -> None:
    """Check a PUT whose response is not a comm task raises CommTaskFailedError.

    The PUT was accepted, but whether it takes effect cannot be followed.
    """

    with (
        patch(
            "_evohome.auth.AbstractAuth.request",
            new_callable=AsyncMock,
            return_value={"id": "not_a_task_id"},
        ),
        pytest.raises(CommTaskFailedError) as exc_info,
    ):
        await zone.reset()

    assert exc_info.value.message.startswith(
        f"PUT temperatureZone/{zone.id}/heatSetpoint: response is invalid: it is not a comm task: "
    )
    assert exc_info.value.reason is ApiCallErrorReason.COMM_TASK_INVALID


async def test_get_state_as_list(
    auth: Auth,
) -> None:
    """Check get_state() raises BadApiResponseError if the state is not a dict.

    The vendor's comm task is always a dict: only an error response is seen as a list.
    """

    task = CommTask(auth, TASK_ID)

    with (
        patch_request(
            return_value=[_task("Running")],
        ),
        pytest.raises(BadApiResponseError),
    ):
        await task.get_state()


async def test_get_state_unknown(
    auth: Auth,
) -> None:
    """Check get_state() tolerates an unknown state (passed thru as a str)."""

    task = CommTask(auth, TASK_ID)

    with patch_request(
        return_value=_task("Postponed"),
    ):
        assert await task.get_state() == "postponed"


async def test_wait_succeeds(
    auth: Auth,
) -> None:
    """Check wait() polls until the task succeeds (an unknown state isn't terminal)."""

    task = CommTask(auth, TASK_ID)
    states = ["Created", "Running", "Postponed", "Repeated", "Succeeded"]

    with patch_request(
        side_effect=[_task(s) for s in states],
    ) as mock_request:
        await task.wait(interval=0)

    assert mock_request.await_count == len(states)


async def test_wait_fails(
    auth: Auth,
) -> None:
    """Check wait() raises CommTaskFailedError (naming its PUT) if the task fails."""

    task = CommTask(auth, TASK_ID, put_url="temperatureZone/1234567/heatSetpoint")

    with (
        patch_request(
            side_effect=[_task("Running"), _task("Failed")],
        ),
        pytest.raises(CommTaskFailedError) as exc_info,
    ):
        await task.wait(interval=0)

    assert exc_info.value.message == (
        f"CommTask(id='{TASK_ID}', put='temperatureZone/1234567/heatSetpoint')"
        ": has failed"
    )
    assert exc_info.value.reason is ApiCallErrorReason.COMM_TASK_FAILED


@pytest.mark.usefixtures("put_requests")
async def test_put_dtm(
    zone: Zone,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Check a comm task has the time of its PUT, and that a zone keeps its schedule's."""

    now = dt(2025, 1, 1, tzinfo=UTC)
    freezer.move_to(now)

    schedule = await zone.get_schedule()
    last_task = zone._schedule_comm_task
    assert last_task is None

    task = await zone.set_schedule(schedule)
    assert zone._schedule_comm_task is task

    freezer.tick(td(minutes=5))
    assert task.put_dtm == now

    other = await zone.set_temperature(19.5)  # isn't of a schedule
    assert other.put_dtm == now + td(minutes=5)
    assert zone._schedule_comm_task is task


def test_put_dtm_unknown(
    auth: Auth,
) -> None:
    """Check a comm task that is not from a PUT has no time."""

    assert CommTask(auth, TASK_ID).put_dtm is None
