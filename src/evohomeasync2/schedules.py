"""Backup/restore of the schedules of a TCS (for the TCC v2 API).

The terms used for schedules:
- bare schedule: it doesn't say which zone/DHW it is for
    {"daily_schedules": [...]}

- identified schedule: a bare schedule, with the id and/or name of its zone, or the id of
  its DHW (which has no name, as a TCS has 0-1 DHW)
    {"zone_id": "3432521", "name": "Lounge", "daily_schedules": [...]}
    {"dhw_id": "3933910", "daily_schedules": [...]}

- named schedule: an identified schedule of a zone, with only a name

- backup: one or more identified schedules of a TCS
    {"zones": [...], "dhw": {...}}

A backup is of all the zones/DHW (except any whose schedule can't be retrieved), but a
restore can be partial (i.e. of only some of them).

The get_schedule() and set_schedule() methods of a zone/DHW use only the list of days,
which is the value of daily_schedules.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING, Final, Literal, NamedTuple

from _evohome.helpers import as_timedelta

from . import exceptions as exc
from .const import (
    SZ_DAILY_SCHEDULES,
    SZ_DAY_OF_WEEK,
    SZ_DHW,
    SZ_DHW_ID,
    SZ_FAULT_TYPE,
    SZ_MAX_SWITCHPOINTS_PER_DAY,
    SZ_MIN_SWITCHPOINTS_PER_DAY,
    SZ_NAME,
    SZ_SINCE,
    SZ_SWITCHPOINTS,
    SZ_TIME_OF_DAY,
    SZ_TIMING_RESOLUTION,
    SZ_ZONE_ID,
    SZ_ZONES,
    FaultType,
)
from .exceptions import RequestErrorReason
from .typedefs import EvoTcsStatusT
from .zone import ActiveFaultsBase

if TYPE_CHECKING:
    import logging
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from . import Gateway, Location
    from .comm_task import CommTask
    from .hotwater import HotWater
    from .typedefs import (
        EvoDhwScheduleDayOfWeekT,
        EvoTcsSchedulesT,
        EvoZonScheduleDayOfWeekT,
    )
    from .zone import Zone


# how long to wait for each restored schedule: its comm task usually takes 5-30 seconds,
# but it may be queued behind others
_RESTORE_TIMEOUT: Final = 120  # seconds

# the faults that mean a schedule won't reach the controller (its comm task may succeed)
_COMMS_LOST_FAULTS: Final = (FaultType.GWY_X_CL, FaultType.TCS_X_CL)

# if restoring one schedule has any of these errors, then so would the others
_ERRORS_THAT_RECUR: Final = (
    exc.ApiConnectionFailedError,
    exc.ApiRateLimitExceededError,
    exc.AuthenticationFailedError,
    TimeoutError,  # the gateway does one task at a time, so they'd be queued behind it
)


class _Match(NamedTuple):
    """A schedule that is to be restored, and its zone/DHW."""

    child: HotWater | Zone
    days: Sequence[EvoDhwScheduleDayOfWeekT | EvoZonScheduleDayOfWeekT]
    set_schedule: Callable[[], Awaitable[CommTask]]


async def _restore(
    match: _Match, *, logger: logging.Logger
) -> tuple[exc.EvohomeError | TimeoutError | None, bool]:
    """Restore a schedule, and await its comm task.

    Return the error (if any), and whether the schedule may have been restored anyway.
    """

    try:
        comm_task = await match.set_schedule()
    except exc.AuthenticationFailedError as err:  # so the PUT was not sent
        return err, False
    except exc.ApiCallFailedError as err:  # a 4xx is a refusal, but not e.g. a timeout
        return err, err.status is None or err.status >= HTTPStatus.INTERNAL_SERVER_ERROR

    try:
        async with asyncio.timeout(_RESTORE_TIMEOUT):
            await comm_task.wait()
    except exc.CommTaskFailedError as err:
        try:  # its schedule attr is now the one that was not restored
            await match.child.get_schedule()
        except exc.EvohomeError as get_err:
            logger.warning(f"{match.child}: Unable to refresh its schedule: {get_err}")
        return err, False
    except TimeoutError:
        return TimeoutError(f"no result after {_RESTORE_TIMEOUT} seconds"), True
    except exc.EvohomeError as err:  # unable to follow the task
        return err, True

    return None, False


def _not_restored_error(
    tcs: _TcsSchedulesBase,
    failed: Mapping[str, exc.EvohomeError],
    unconfirmed: Sequence[str],
    not_attempted: Sequence[str],
    *,
    lost: Sequence[str],
) -> exc.SchedulesNotRestoredError:
    """Return the error of a restore, with a message that lists the ids of each kind."""

    ids = {
        "failed": tuple(failed),
        "unconfirmed": unconfirmed,
        "not attempted": not_attempted,
    }
    msg = "; ".join(f"{k}: {', '.join(v)}" for k, v in ids.items() if v)

    if lost:
        msg += f" (active faults: {', '.join(lost)})"

    return exc.SchedulesNotRestoredError(
        f"{tcs}: Not all schedules were restored: {msg}",
        failed=failed,
        unconfirmed=unconfirmed,
        not_attempted=not_attempted,
    )


def _match_schedules(
    tcs: _TcsSchedulesBase, schedules: EvoTcsSchedulesT, *, match_by_name: bool
) -> list[_Match]:
    """Return each schedule with its zone/DHW.

    Raise InvalidSetScheduleError if any has no match, or more than one.
    """

    key: Literal["name", "zone_id"] = SZ_NAME if match_by_name else SZ_ZONE_ID

    matched: list[_Match] = []
    unmatched: list[str] = []

    count = Counter(sch[key] for sch in schedules[SZ_ZONES])
    unmatched.extend(
        f"{key}='{value}' is in the backup {n} times"
        for value, n in count.items()
        if n > 1
    )

    for sch in schedules[SZ_ZONES]:
        zones = [
            z for z in tcs.zones if sch[key] == (z.name if match_by_name else z.id)
        ]

        if not zones:
            unmatched.append(f"{key}='{sch[key]}' is unknown")
        elif len(zones) > 1:
            unmatched.append(f"{key}='{sch[key]}' is of {len(zones)} zones")
        else:
            days = sch[SZ_DAILY_SCHEDULES]
            set_schedule = partial(zones[0].set_schedule, days)
            matched.append(_Match(zones[0], days, set_schedule))

    if (dhw_sch := schedules.get(SZ_DHW)) is not None:
        dhw = tcs.hotwater

        if dhw is None or not (match_by_name or dhw_sch[SZ_DHW_ID] == dhw.id):
            unmatched.append(
                "this TCS has no DHW"
                if dhw is None
                else f"{SZ_DHW_ID}='{dhw_sch[SZ_DHW_ID]}' is unknown"
            )
        else:
            dhw_days = dhw_sch[SZ_DAILY_SCHEDULES]
            set_schedule = partial(dhw.set_schedule, dhw_days)
            matched.append(_Match(dhw, dhw_days, set_schedule))

    if unmatched:
        raise exc.InvalidSetScheduleError(
            f"{tcs}: Unable to match the schedules: {'; '.join(unmatched)}"
            f" (consider matching by {'ID' if match_by_name else 'name'}, or has"
            " the system configuration been changed?)",
            reason=RequestErrorReason.SCHEDULE_UNMATCHED,
        )

    return matched


class _TcsSchedulesBase(ActiveFaultsBase[EvoTcsStatusT]):
    """Provide the backup/restore of its zones'/DHW's schedules to a TCS."""

    gateway: Gateway
    location: Location

    zones: list[Zone]
    zone_by_id: dict[str, Zone]
    hotwater: HotWater | None

    @property
    def _comms_lost(self) -> list[str]:
        """Return the active faults that mean the controller is out of reach.

        They are as of the latest status. If there are none, the list is empty (falsey):
        comms are not known to be lost.
        """

        return [
            f"{fault[SZ_FAULT_TYPE]} since {fault[SZ_SINCE].isoformat()}"
            for fault in (*self.gateway.active_faults, *self.active_faults)
            if fault[SZ_FAULT_TYPE] in _COMMS_LOST_FAULTS
        ]

    async def _warn_if_comms_lost(self, consequence: str) -> None:
        """Get the latest status, and warn if the controller is out of reach."""

        try:
            await self.location.get_status()
        except exc.BadApiResponseError as err:  # is no reason not to continue
            self._logger.warning(f"{self}: Unable to check for faults: {err}")

        if lost := self._comms_lost:
            self._logger.warning(f"{self}: {', '.join(lost)}: {consequence}")

    def _warn_of_differences(
        self,
        schedules: EvoTcsSchedulesT,
        matched: list[_Match],
        *,
        match_by_name: bool,
    ) -> None:
        """Warn of any zone that was renamed, and any zone/DHW that has no schedule."""

        for sch in schedules[SZ_ZONES] if not match_by_name else ():
            zone = self.zone_by_id[sch[SZ_ZONE_ID]]
            if (name := sch.get(SZ_NAME, zone.name)) != zone.name:
                self._logger.warning(
                    f"{zone}: '{zone.name}' has another name in the backup: '{name}'"
                )

        children: list[HotWater | Zone] = [*self.zones]
        if self.hotwater:
            children.append(self.hotwater)

        for child in children:
            if all(match.child is not child for match in matched):
                self._logger.warning(
                    f"{child}: There is no schedule to restore to '{child.name}'"
                )

    def _check_limits(self, matched: list[_Match]) -> None:
        """Raise InvalidSetScheduleError if any day has too few/many switchpoints.

        This is checked here as the vendor accepts too many for a DHW, but then its queue
        of comm tasks can stall.

        If a time is not a multiple of the timing resolution (usually 10 minutes), there
        is only a warning (one for them all), as the vendor and the controller keep it.
        """

        invalid: list[str] = []
        off_resolution: list[str] = []

        for child, days, _ in matched:
            if (limits := child.schedule_capabilities) is None:  # non-evohome
                continue

            minimum = limits[SZ_MIN_SWITCHPOINTS_PER_DAY]
            maximum = limits[SZ_MAX_SWITCHPOINTS_PER_DAY]
            resolution = as_timedelta(limits[SZ_TIMING_RESOLUTION])

            odd_times: set[str] = set()

            for day in days:
                times = [sp[SZ_TIME_OF_DAY] for sp in day[SZ_SWITCHPOINTS]]

                if not minimum <= len(times) <= maximum:
                    invalid.append(
                        f"{child.id} ({child.name}) has {len(times)} switchpoints on"
                        f" {day[SZ_DAY_OF_WEEK]} (must be {minimum}-{maximum})"
                    )

                odd_times.update(
                    t for t in times if resolution and as_timedelta(t) % resolution
                )

            if odd_times:
                off_resolution.append(
                    f"{child.id} ({child.name}): {', '.join(sorted(odd_times))}"
                )

        if invalid:
            raise exc.InvalidSetScheduleError(
                f"{self}: Invalid schedules: {'; '.join(invalid)}"
            )

        if off_resolution:
            self._logger.warning(
                f"{self}: Some times are not a multiple of their zone's timing resolution"
                f" (will restore them anyway): {'; '.join(off_resolution)}"
            )
