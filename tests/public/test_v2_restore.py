"""Test that restoring the schedules of a TCS follows the comm task of each."""

from __future__ import annotations

import asyncio
import json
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
from tests.common import restore_statuses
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
        result = await tcs.restore_schedules(backup)

    assert set(restore_statuses(result)) == {"restored"}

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
    ("error", "status", "message"),
    [
        (CommTaskFailedError("has failed"), "failed", "Failed to restore"),
        (
            ApiCallFailedError("", status=HTTPStatus.BAD_GATEWAY),
            "unconfirmed",
            "Unable to confirm",
        ),
        (ApiConnectionFailedError(""), "unconfirmed", "Unable to confirm"),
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
    status: str,
    message: str,
) -> None:
    """If a comm task fails, or can't be followed, the others are still restored."""

    ids = _ids(tcs)
    waits = [None, error, *[None] * (len(ids) - 2)]

    with patch.object(CommTask, "wait", side_effect=waits):
        result = await tcs.restore_schedules(backup)

    assert restore_statuses(result) == [
        "restored",
        status,
        *["restored"] * (len(ids) - 2),
    ]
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

    result = await tcs.restore_schedules(backup)

    assert restore_statuses(result) == ["rejected", *["restored"] * (len(ids) - 1)]
    assert put_requests.await_count == len(ids)
    assert f"Failed to restore schedule of {_labels(tcs)[0]}" in caplog.text


async def test_all_rejected(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
) -> None:
    """If the vendor rejects them all, there is still a result (they are not invalid)."""

    put_requests.side_effect = ApiCallRejectedError("", status=HTTPStatus.BAD_REQUEST)

    result = await tcs.restore_schedules(backup)

    assert set(restore_statuses(result)) == {"rejected"}


@pytest.mark.parametrize("match_by_name", [False, True], ids=["by_id", "by_name"])
async def test_result(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    *,
    match_by_name: bool,
) -> None:
    """The result has each schedule, in the order of the backup, with its zone/DHW."""

    assert tcs.hotwater is not None
    zones = [*reversed(tcs.zones)]
    backup["zones"].reverse()

    put_requests.side_effect = [
        ApiCallRejectedError("", status=HTTPStatus.BAD_REQUEST),
        {},  # isn't a comm task, so can't be followed
        *[PUT_RESPONSE_V2] * (len(zones) - 1),
    ]

    result = await tcs.restore_schedules(backup, match_by_name=match_by_name)

    statuses = ["rejected", "unconfirmed", *["restored"] * (len(zones) - 2)]
    assert result == {
        "matched_by": "name" if match_by_name else "id",
        "zones": [
            {
                "source": zone.name if match_by_name else zone.id,
                "target": zone.id,
                "status": status,
            }
            for zone, status in zip(zones, statuses, strict=True)
        ],
        "dhw": {
            "source": None if match_by_name else tcs.hotwater.id,
            "target": tcs.hotwater.id,
            "status": "restored",
        },
    }
    assert json.loads(json.dumps(result)) == result  # e.g. for a HA action's response


@pytest.mark.parametrize(
    ("error", "status", "message"),
    [
        (ApiConnectionFailedError("x"), "unconfirmed", "Unable to confirm restore of"),
        (
            ApiCallFailedError("x", status=HTTPStatus.BAD_GATEWAY),
            "unconfirmed",
            "Unable to confirm restore of",
        ),
        (ApiRateLimitExceededError("x"), "failed", "Failed to restore"),
        (AuthenticationFailedError("x"), "failed", "Failed to restore"),
    ],
    ids=["connection", "bad_gateway", "rate_limit", "authentication"],
)
async def test_stops_if_error_would_recur(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
    *,
    error: EvohomeError,
    status: str,
    message: str,
) -> None:
    """An error that isn't because of the schedule stops the restore.

    It isn't raised, as then the caller wouldn't know which schedules were restored.
    """

    labels = _labels(tcs)
    put_requests.side_effect = [PUT_RESPONSE_V2, error]

    result = await tcs.restore_schedules(backup)

    assert restore_statuses(result) == [
        "restored",
        status,
        *["not_attempted"] * len(labels[2:]),
    ]
    assert put_requests.await_count == len(labels[:2])  # not the others

    prefix = f"{tcs} ({tcs.location.name}): "
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        f"{prefix}{message} schedule of {labels[1]}: {error}",
        (
            f"{prefix}Restore stopped at {labels[1]}, by {type(error).__name__};"
            f" appear to have been restored: {labels[0]};"
            f" not attempted: {', '.join(labels[2:])}"
        ),
    ]


async def test_error_at_last(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If there is an error at the last schedule, there are no others to stop."""

    num = len(_ids(tcs))
    put_requests.side_effect = [
        *[PUT_RESPONSE_V2] * (num - 1),
        ApiConnectionFailedError(""),
    ]

    result = await tcs.restore_schedules(backup)

    assert restore_statuses(result) == [*["restored"] * (num - 1), "unconfirmed"]
    assert "Restore stopped" not in caplog.text


@pytest.mark.parametrize("is_rejected", [False, True], ids=["first", "after_rejected"])
async def test_raises_if_none_sent(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    *,
    is_rejected: bool,
) -> None:
    """An error is raised if no schedule has been sent, as nothing has changed."""

    error = ApiConnectionFailedError("")
    rejected = [ApiCallRejectedError("", status=HTTPStatus.BAD_REQUEST)] * is_rejected
    put_requests.side_effect = [*rejected, error]

    with pytest.raises(ApiConnectionFailedError) as exc_info:
        await tcs.restore_schedules(backup)

    assert exc_info.value is error
    assert put_requests.await_count == len(rejected) + 1


async def test_raises_if_cancelled(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If cancelled, that is raised, with a warning that says how far it got."""

    labels = _labels(tcs)
    put_requests.side_effect = [PUT_RESPONSE_V2, asyncio.CancelledError()]

    with pytest.raises(asyncio.CancelledError):
        await tcs.restore_schedules(backup)

    (msg,) = (r.message for r in caplog.records if r.levelno == logging.WARNING)
    assert msg == (
        f"{tcs} ({tcs.location.name}): Restore stopped at {labels[1]}, by CancelledError;"
        f" appear to have been restored: {labels[0]};"
        f" not attempted: {', '.join(labels[2:])}"
    )


async def test_stops_if_no_result(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If a comm task takes too long, the others aren't sent (they'd be queued)."""

    ids = _ids(tcs)

    with patch.object(CommTask, "wait", side_effect=[None, TimeoutError()]):
        result = await tcs.restore_schedules(backup)

    assert restore_statuses(result) == [
        "restored",
        "unconfirmed",
        *["not_attempted"] * len(ids[2:]),
    ]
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
            [(logging.WARNING, "has repeated times on monday: 06:30:00")],
        ),
        (
            ("06:33:00", "22:05:00"),
            [
                (
                    logging.DEBUG,
                    "has times that are not a multiple of 10 minutes: 06:33:00, 22:05:00",
                )
            ],
        ),
        (
            ("06:33:00", "06:33:00"),
            [
                (logging.WARNING, "has repeated times on monday: 06:33:00"),
                (
                    logging.DEBUG,
                    "has times that are not a multiple of 10 minutes: 06:33:00",
                ),
            ],
        ),
    ],
    ids=["valid", "repeated", "off_resolution", "both"],
)
@pytest.mark.parametrize("is_dhw", [False, True], ids=["zone", "dhw"])
async def test_logs_odd_times(
    put_requests: AsyncMock,
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
    *,
    times: tuple[str, ...],
    expected: list[tuple[int, str]],
    is_dhw: bool,
) -> None:
    """Schedules with times that may be a mistake are restored, and that is logged."""

    child = tcs.hotwater if is_dhw else tcs.zones[0]
    assert child is not None

    monday = (backup["dhw"] if is_dhw else backup["zones"][0])["daily_schedules"][0]
    assert monday["day_of_week"] == "monday"
    for switchpoint, time_of_day in zip(monday["switchpoints"], times, strict=False):
        switchpoint["time_of_day"] = time_of_day
    del monday["switchpoints"][len(times) :]

    with caplog.at_level(logging.DEBUG), patch.object(CommTask, "wait"):
        result = await tcs.restore_schedules(backup)

    assert set(restore_statuses(result)) == {"restored"}
    assert put_requests.await_count == len(_ids(tcs))

    label = f"Schedule of {_labels(tcs)[-1 if is_dhw else 0]}"
    prefix = f"{tcs} ({tcs.location.name}): {label}"
    assert [
        (r.levelno, r.message) for r in caplog.records if " times " in r.message
    ] == [(level, f"{prefix} {text}") for level, text in expected]


@pytest.mark.usefixtures("put_requests")
@pytest.mark.parametrize(
    ("resolution", "temps", "expected"),
    [
        (0.5, (18.5, 21), None),
        (0.5, (18.1, 21.3), "0.5 degrees: 18.1, 21.3"),
        (0.1, (18.1, 21.3), None),  # despite being floats
        (0.1, (18.15, 21.3), "0.1 degrees: 18.15"),
    ],
)
async def test_logs_odd_temperatures(
    tcs: ControlSystem,
    backup: EvoTcsSchedulesT,
    caplog: pytest.LogCaptureFixture,
    *,
    resolution: float,
    temps: tuple[float, ...],
    expected: str | None,
) -> None:
    """Temperatures that are off resolution are restored, and that is logged at debug."""

    zone = tcs.zones[0]
    assert zone.schedule_capabilities is not None
    zone.schedule_capabilities["setpoint_value_resolution"] = resolution

    monday = backup["zones"][0]["daily_schedules"][0]
    for switchpoint, temp in zip(monday["switchpoints"], temps, strict=False):
        switchpoint["heat_setpoint"] = temp
    del monday["switchpoints"][len(temps) :]
    backup["zones"][0]["daily_schedules"] = [
        {**monday, "day_of_week": day["day_of_week"]}
        for day in backup["zones"][0]["daily_schedules"]
    ]

    with caplog.at_level(logging.DEBUG), patch.object(CommTask, "wait"):
        result = await tcs.restore_schedules(backup)

    assert set(restore_statuses(result)) == {"restored"}

    prefix = f"{tcs} ({tcs.location.name}): Schedule of {zone} ({zone.name})"
    msg = f"{prefix} has temperatures that are not a multiple of {expected}"
    assert [
        (r.levelno, r.message)
        for r in caplog.records
        if "has temperatures" in r.message and str(zone) in r.message
    ] == ([(logging.DEBUG, msg)] if expected else [])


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
        result = await tcs.restore_schedules(backup, match_by_name=match_by_name)

    assert set(restore_statuses(result)) == {"restored"}

    prefix = f"{tcs} ({tcs.location.name}): Schedule of {zone} ({zone.name})"
    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == (
        [] if match_by_name else [f"{prefix} has another name in the backup: Old Name"]
    )
