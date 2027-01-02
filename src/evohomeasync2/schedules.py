"""Schedules of zones/DHW, and their backup/restore by a TCS (for the TCC v2 API).

The format of a backup is the library's own, not the vendor's (so it isn't in the schemas
folder), but each schedule within it is as per the vendor's (see: schemas/schedule.py),
and is validated only by its zone/DHW (see: its SCH_SCHEDULE), not here.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from datetime import UTC, datetime as dt, time as tm, timedelta as td
from functools import partial
from http import HTTPStatus
from math import isclose
from typing import TYPE_CHECKING, Final, overload
from warnings import deprecated

import probatio as vol

from _evohome.const import _ERR_NO_SCHEDULE
from _evohome.helpers import as_local_dtm, as_timedelta, camel_to_snake

from . import exceptions as exc
from .comm_task import CommTask
from .const import (
    SZ_DAILY_SCHEDULES,
    SZ_DAY_OF_WEEK,
    SZ_DHW,
    SZ_DHW_ID,
    SZ_DHW_STATE,
    SZ_HEAT_SETPOINT,
    SZ_ID,
    SZ_MATCHED_BY,
    SZ_NAME,
    SZ_SETPOINT_VALUE_RESOLUTION,
    SZ_SOURCE,
    SZ_STATUS,
    SZ_SWITCHPOINTS,
    SZ_TARGET,
    SZ_TIME_OF_DAY,
    SZ_TIMING_RESOLUTION,
    SZ_ZONE_ID,
    SZ_ZONES,
    URL_SCHEDULE,
    DayOfWeek,
    RestoreStatus,
)
from .entity_base import ActiveFaultsBase, EntityBase
from .exceptions import ClientStateErrorReason, RequestErrorReason, ResponseErrorReason
from .typedefs import EvoTcsStatusT

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, MutableMapping
    from datetime import tzinfo
    from typing import Any, TypedDict

    from _evohome.helpers import Validator

    from . import Location
    from .control_system import ControlSystem
    from .hotwater import HotWater
    from .typedefs import (
        EvoDhwScheduleDayOfWeekT,
        EvoDhwScheduleSwitchpointT,
        EvoScheduleRestoreResultT,
        EvoScheduleZoneT,
        EvoTcsRestoreResultT,
        EvoTcsSchedulesT,
        EvoZonScheduleDayOfWeekT,
        EvoZonScheduleSwitchpointT,
    )
    from .zone import Zone

    type _RestoreFnc = Callable[[], Awaitable[CommTask]]
    type _ToRestore = tuple[HotWater | Zone, _RestoreFnc, EvoScheduleRestoreResultT]

    _SwitchPoint = tuple[dt, float | str]
    type _ScheduleSwitchpoint = EvoDhwScheduleSwitchpointT | EvoZonScheduleSwitchpointT

    class _BareScheduleT[DayT](TypedDict):
        daily_schedules: list[DayT]


_DAYS: Final = tuple(DayOfWeek)  # 'monday' first (as is datetime.weekday())

_DHW: Final = "DHW"  # in lieu of its name, in log messages
_NO_SCHEDULE: Final = "No Schedule, or is invalid"  # the vendor does not say which

# a schedule usually takes up to 20 seconds, but it may be queued behind other comm tasks
_RESTORE_TIMEOUT: Final = 120  # seconds, for each schedule


def _dt_to_dow_and_tod(dtm: dt, tzinfo: tzinfo) -> tuple[DayOfWeek, str]:
    """Return the local day of week and time of day (to the second, e.g. "06:30:15")."""

    dtm = as_local_dtm(dtm, tzinfo)
    return _DAYS[dtm.weekday()], dtm.strftime("%H:%M:%S")  # locale-independent


def _switchpoints_by_day[DayT: (EvoZonScheduleDayOfWeekT, EvoDhwScheduleDayOfWeekT)](
    daily_schedules: list[DayT],
) -> dict[DayOfWeek, list[_ScheduleSwitchpoint]]:
    """Return each day's switchpoints (in order of their time of day), by its day.

    The days are found by their day_of_week, not by their position in the schedule
    (which may be of other than seven days, or not in order). A day may have none.
    An unknown day name is ignored.
    """

    by_day: dict[DayOfWeek, list[_ScheduleSwitchpoint]] = {d: [] for d in _DAYS}

    for day in daily_schedules:
        if (name := camel_to_snake(str(day[SZ_DAY_OF_WEEK]))) in by_day:
            by_day[DayOfWeek(name)] = sorted(
                day[SZ_SWITCHPOINTS],
                key=lambda sp: tm.fromisoformat(sp[SZ_TIME_OF_DAY]),
            )

    return by_day


def _wall_to_aware(wall: dt, tzinfo: tzinfo) -> tuple[dt, dt]:
    """Return the first and last instants at which a naive local time occurs in a TZ.

    They differ only for a time in the hour that is repeated as DST ends (i.e. fold=0
    and fold=1). A time in the hour that is skipped as DST starts never occurs, so both
    are the end of that gap (when the local time first passes it).
    """

    first, last = (wall.replace(tzinfo=tzinfo, fold=f) for f in (0, 1))

    if first.astimezone(UTC).astimezone(tzinfo).replace(tzinfo=None) == wall:
        return first, (last if last.utcoffset() != first.utcoffset() else first)

    # in a gap, fold=0 uses the offset before it (so is after the transition), and
    # fold=1 the offset after it (so is before): bisect for the transition
    lo, hi = int(last.timestamp()), int(first.timestamp())
    offset = dt.fromtimestamp(hi, tzinfo).utcoffset()
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if dt.fromtimestamp(mid, tzinfo).utcoffset() == offset:
            hi = mid
        else:
            lo = mid

    end = dt.fromtimestamp(hi, tzinfo)
    return end, end


def _find_switchpoints[DayT: (EvoZonScheduleDayOfWeekT, EvoDhwScheduleDayOfWeekT)](
    daily_schedules: list[DayT],
    day_of_week: DayOfWeek,
    time_of_day: str,
) -> tuple[_ScheduleSwitchpoint, int, _ScheduleSwitchpoint, int]:
    """Find this/next switchpoints for a given day of week and time of day.

    Return each with its offset in days from the given day (e.g. -1 if this switchpoint
    began yesterday). A day without switchpoints is skipped, so an offset may be of
    more than one day (or of seven: the same switchpoint, a week ago or hence).
    """

    if not daily_schedules:
        raise exc.InvalidGetScheduleError(
            "No schedule (daily schedules are empty)",
            reason=ResponseErrorReason.SCHEDULE_MISSING,
        )

    by_day = _switchpoints_by_day(daily_schedules)

    if not any(by_day.values()):
        raise exc.InvalidGetScheduleError(
            "No switchpoints for any day",
            reason=ResponseErrorReason.SWITCHPOINTS_MISSING,
        )

    day_idx = _DAYS.index(day_of_week)
    now = tm.fromisoformat(time_of_day)  # compare times, as "06:30:00" > "06:30"

    def switchpoints(offset: int) -> list[_ScheduleSwitchpoint]:
        return by_day[_DAYS[(day_idx + offset) % 7]]

    # this is the latest that has started, today or on an earlier day
    today = switchpoints(0)
    earlier = [sp for sp in today if tm.fromisoformat(sp[SZ_TIME_OF_DAY]) <= now]
    if earlier:
        this_sp, this_offset = earlier[-1], 0
    else:
        this_offset = next(o for o in range(-1, -8, -1) if switchpoints(o))
        this_sp = switchpoints(this_offset)[-1]

    # next is the soonest that has yet to start, today or on a later day
    later = [sp for sp in today if tm.fromisoformat(sp[SZ_TIME_OF_DAY]) > now]
    if later:
        next_sp, next_offset = later[0], 0
    else:
        next_offset = next(o for o in range(1, 8) if switchpoints(o))
        next_sp = switchpoints(next_offset)[0]

    return this_sp, this_offset, next_sp, next_offset


def _find_switchpoint_dtms[DayT: (EvoZonScheduleDayOfWeekT, EvoDhwScheduleDayOfWeekT)](
    daily_schedules: list[DayT], dtm: dt, tzinfo: tzinfo
) -> tuple[_SwitchPoint, _SwitchPoint]:
    """Find the current (this) and next switchpoints for a given datetime and TZ.

    Each switchpoint is its start (an aware datetime in the TZ) and its setpoint. Across
    a DST transition, this is its most recent start, and next is its soonest one.
    """

    # get the instant first: converting a repeated time may lose its fold (e.g. as with
    # freezegun's FakeDatetime), and so the instant, but not its wall-clock fields
    now = (dtm if dtm.tzinfo else dtm.replace(tzinfo=tzinfo)).astimezone(UTC)
    dtm = as_local_dtm(dtm, tzinfo)

    this_sp, this_offset, next_sp, next_offset = _find_switchpoints(
        daily_schedules, *_dt_to_dow_and_tod(dtm, tzinfo)
    )

    this_tod = tm.fromisoformat(this_sp[SZ_TIME_OF_DAY])
    next_tod = tm.fromisoformat(next_sp[SZ_TIME_OF_DAY])

    this_first, this_last = _wall_to_aware(
        dt.combine(dtm + td(days=this_offset), this_tod), tzinfo
    )
    next_first, next_last = _wall_to_aware(
        dt.combine(dtm + td(days=next_offset), next_tod), tzinfo
    )

    # compare with a UTC now: aware datetimes with the same tzinfo are compared by
    # wall-clock (ignoring fold), so a repeated time would be mis-ordered
    this_dtm = this_last if this_last <= now else this_first
    next_dtm = next_first if next_first > now else next_last

    # switchpoints skipped by the same DST gap all start at its end, when only the last
    # of them becomes active (this_sp is already the last, as it is found by wall-clock)
    next_day = dtm + td(days=next_offset)
    for sp in _switchpoints_by_day(daily_schedules)[_DAYS[next_day.weekday()]]:
        if tm.fromisoformat(sp[SZ_TIME_OF_DAY]) <= next_tod:
            continue
        start, _ = _wall_to_aware(
            dt.combine(next_day, tm.fromisoformat(sp[SZ_TIME_OF_DAY])), tzinfo
        )
        if start != next_dtm:  # NB: same tzinfo, so compared by wall-clock
            break
        next_sp = sp

    # exactly one of "dhw_state" (str) or "heat_setpoint" (float) will be present
    this_val = (
        this_sp[SZ_DHW_STATE] if SZ_DHW_STATE in this_sp else this_sp[SZ_HEAT_SETPOINT]
    )
    next_val = (
        next_sp[SZ_DHW_STATE] if SZ_DHW_STATE in next_sp else next_sp[SZ_HEAT_SETPOINT]
    )

    return (this_dtm, this_val), (next_dtm, next_val)


class _ScheduleBase[
    StatusT,
    DayT: (EvoZonScheduleDayOfWeekT, EvoDhwScheduleDayOfWeekT),
](ActiveFaultsBase[StatusT]):
    """Provide the base for temperatureZone / domesticHotWater Zones."""

    _SCH_GET_SCHEDULE: Validator[_BareScheduleT[DayT]]  # is lenient

    # these are per instance, as they have the limits from its config
    _SCH_SET_SCHEDULE: Validator[_BareScheduleT[DayT]]  # must have all days
    SCH_SCHEDULE: Validator[_BareScheduleT[DayT]]  # an alias of _SCH_SET_SCHEDULE

    # None: not fetched, []: there is no schedule
    _daily_schedules: list[DayT] | None = None
    _schedule_last_fetched: dt | None = None  # None: not fetched (successfully)
    _schedule_comm_task: CommTask | None = None  # of the last set_schedule()

    location: Location  # used to get tzinfo

    if TYPE_CHECKING:  # the subclasses have these
        tcs: ControlSystem

        @property
        def name(self) -> str: ...

    # Status (state) attrs & methods...

    @property
    def schedule(self) -> list[DayT]:
        """Return the schedule (assumes it is current).

        The schedule is an empty list if the DHW/zone has no schedule.
        """

        if self._daily_schedules is None:  # never fetched (successfully)
            raise exc.NotFetchedError(
                _ERR_NO_SCHEDULE.format(self),
                reason=ClientStateErrorReason.SCHEDULE_NOT_FETCHED,
            )

        return self._daily_schedules

    @property
    def schedule_last_fetched(self) -> dt | None:
        """Return when the schedule was last fetched (in UTC), or None if it never was.

        It is the time of this DHW/zone's last successful get_schedule(). It is not
        changed by set_schedule(), although that does change the schedule attr (see
        schedule_last_submitted).
        """
        return self._schedule_last_fetched

    @property
    def schedule_last_submitted(self) -> dt | None:
        """Return when a schedule was last submitted (in UTC), or None if it never was.

        It is the time of this DHW/zone's last successful set_schedule(): that is, when
        the vendor accepted the schedule, although its comm task may yet fail.

        If it is later than schedule_last_fetched, then the schedule attr may not be what
        the vendor has (e.g. if the comm task failed), until the next get_schedule().

        NOTE: wait for the comm task to end before that get_schedule(). Until then, the
        vendor returns the schedule it was sent, even if the task goes on to fail.
        """
        if self._schedule_comm_task is None:
            return None
        return self._schedule_comm_task.put_dtm

    @property
    def this_switchpoint(self) -> _SwitchPoint | None:
        """Return the start datetime and setpoint of the current switchpoint.

        Return None if the DHW/zone has no schedule.
        """

        if (switchpoints := self._current_switchpoints()) is None:
            return None
        return switchpoints[0]

    @property
    def next_switchpoint(self) -> _SwitchPoint | None:
        """Return the start datetime and setpoint of the next switchpoint.

        Return None if the DHW/zone has no schedule.
        """

        if (switchpoints := self._current_switchpoints()) is None:
            return None
        return switchpoints[1]

    def _current_switchpoints(self) -> tuple[_SwitchPoint, _SwitchPoint] | None:
        """Return the this/next switchpoints, or None if there is no schedule.

        Raise NotFetchedError if the schedule has not been fetched, and
        InvalidGetScheduleError if the switchpoints can't be found in the schedule.
        """

        if not (daily_schedules := self.schedule):
            return None

        # not cached, as a cached pair can be stale after DST ends (as local time
        # repeats, an earlier switchpoint becomes this again)
        return self._find_switchpoints(daily_schedules, dt.now(tz=UTC))

    async def get_schedule(self) -> list[DayT]:
        """Get the schedule for this DHW/zone object."""

        self._logger.debug(f"{_label(self)}: Getting schedule...")

        try:
            response: _BareScheduleT[DayT] = await self._auth.get(
                URL_SCHEDULE.format(type=self._TCC_TYPE, id=self.id),
                schema=self._SCH_GET_SCHEDULE,
            )

        except exc.BadApiResponseError as err:  # the schedule failed validation
            raise exc.InvalidGetScheduleError(
                f"{self}: {_NO_SCHEDULE}: {err}",
            ) from err

        except exc.AuthenticationFailedError:  # e.g. bad credentials are a 400 too
            raise

        except exc.ApiCallFailedError as err:
            if err.status == HTTPStatus.BAD_REQUEST:  # 400
                raise exc.InvalidGetScheduleError(
                    f"{self}: {_NO_SCHEDULE}",
                    reason=ResponseErrorReason.SCHEDULE_MISSING,
                ) from err
            raise

        # is [] if there is no schedule
        daily_schedules = response[SZ_DAILY_SCHEDULES]

        if daily_schedules:  # check the switchpoints can be found, before storing it
            self._find_switchpoints(daily_schedules, dt.now(tz=UTC))

        self._daily_schedules = daily_schedules
        self._schedule_last_fetched = dt.now(tz=UTC)

        return self._daily_schedules

    def _find_switchpoints(
        self, daily_schedules: list[DayT], dtm: dt
    ) -> tuple[_SwitchPoint, _SwitchPoint]:
        """Find the current (this) and next switchpoints for a given datetime.

        FYI: HA has traditionally exposed (as an extended_state_attr):
        {
            "this_sp_from": "2024-07-10T08:00:00+01:00",
            "this_sp_temp": 16.0,
            "next_sp_from": "2024-07-10T22:10:00+01:00",
            "next_sp_temp": 18.6,
        }
        """

        try:
            return _find_switchpoint_dtms(daily_schedules, dtm, self.location.tzinfo)
        except exc.InvalidGetScheduleError as err:  # its message has no entity
            raise exc.InvalidGetScheduleError(
                f"{self}: {_NO_SCHEDULE}: {err}", reason=err.reason
            ) from err

    async def set_schedule(
        self,
        schedule: list[DayT] | str,
    ) -> CommTask:
        """Set the schedule for this DHW/zone object.

        Return the vendor's comm task, which can be awaited (see CommTask.wait()).

        The schedule attr is then the schedule that was sent. It isn't changed back if the
        comm task fails: for that, use get_schedule() (see schedule_last_submitted).

        Raise an InvalidSetScheduleError, without sending the schedule, if it is invalid:
        it must have each day of the week exactly once, and be within the limits in the
        config of this DHW/zone.
        """

        self._logger.debug(f"{_label(self)}: Setting schedule...")

        try:
            daily_schedules = (
                json.loads(schedule) if isinstance(schedule, str) else schedule
            )
            bare_schedule = self._SCH_SET_SCHEDULE(
                {SZ_DAILY_SCHEDULES: daily_schedules}
            )
        except (json.JSONDecodeError, vol.Invalid) as err:
            raise exc.InvalidSetScheduleError(
                f"{self}: Schedule is invalid: {err}",
            ) from err

        comm_task = await CommTask.from_put(
            self._auth,
            URL_SCHEDULE.format(type=self._TCC_TYPE, id=self.id),
            json=bare_schedule,
        )

        self._daily_schedules = bare_schedule[SZ_DAILY_SCHEDULES]
        self._schedule_comm_task = comm_task
        return comm_task  # the comm task may yet fail


# This validates only the wrapper of each schedule, not the schedule itself

# A zone must have an id or a name, but which of them is needed depends upon how the
# backup is to be matched, so that is not checked here. Nor is the lack of a DHW's id,
# as it is needed only if matching by id (a TCS has 0-1 DHW).

_SCH_ZONE: Final = vol.All(
    vol.Schema(
        {
            vol.Optional(SZ_ZONE_ID): str,
            vol.Optional(SZ_NAME): str,
            vol.Required(SZ_DAILY_SCHEDULES): [dict],
        },
        extra=vol.PREVENT_EXTRA,
    ),
    vol.AtLeastOne(SZ_ZONE_ID, SZ_NAME),
)

_SCH_DHW: Final = vol.Schema(
    {
        vol.Optional(SZ_DHW_ID): str,
        vol.Required(SZ_DAILY_SCHEDULES): [dict],
    },
    extra=vol.PREVENT_EXTRA,
)

SCH_SCHEDULES_WRAPPER: Final[Validator[EvoTcsSchedulesT]] = vol.Schema(
    {
        vol.Required(SZ_ZONES): [_SCH_ZONE],
        vol.Optional(SZ_DHW): _SCH_DHW,
    },
    extra=vol.PREVENT_EXTRA,
)


def _validate_schedules_wrapper(schedules: object, /) -> EvoTcsSchedulesT:
    """Return a backup of a TCS's schedules, if its format is valid.

    The schedules within it are not checked here, but by their zones/DHW.

    Raise an InvalidSetScheduleError if it is malformed.
    """

    try:
        return SCH_SCHEDULES_WRAPPER(schedules)
    except vol.Invalid as err:
        raise exc.InvalidSetScheduleError(
            f"Invalid schedules wrapper: {err}",
            reason=RequestErrorReason.SCHEDULES_WRAPPER_INVALID,
        ) from err


def _unmatched_result(source: str | None, /) -> EvoScheduleRestoreResultT:
    """Return the result of a schedule that has no match (yet)."""
    return {
        SZ_SOURCE: source,
        SZ_TARGET: None,
        SZ_STATUS: RestoreStatus.UNMATCHED,
    }


def _match_schedules(
    tcs: _TcsSchedulesBase, schedules: EvoTcsSchedulesT, /, *, match_by_name: bool
) -> tuple[list[_ToRestore], list[HotWater | Zone], list[str], EvoTcsRestoreResultT]:
    """Match the schedules of a backup to the zones/DHW of a TCS.

    Return, in order:
    - each zone/DHW with a schedule to restore, a function to do so, and its result
    - each zone/DHW with an empty schedule
    - why each of the other schedules has no match
    - the result of the restore, with each schedule to restore as not (yet) attempted

    A schedule without the ID/name that it is to be matched by has no match. Nor does one
    with an ID/name that isn't unique, as it can't be known which of them is wanted: the
    vendor's IDs are unique, but zones can share a name, and a backup can be edited.
    """

    to_restore: list[_ToRestore] = []
    empty: list[HotWater | Zone] = []
    unmatched: list[str] = []

    result: EvoTcsRestoreResultT = {
        SZ_MATCHED_BY: SZ_NAME if match_by_name else SZ_ID,
        SZ_ZONES: [],
    }

    def add_match(
        child: HotWater | Zone,
        restore: _RestoreFnc | None,
        sch_result: EvoScheduleRestoreResultT,
    ) -> None:
        """Add a zone/DHW that has a schedule (there is no restore if it is empty)."""
        sch_result[SZ_TARGET] = child.id
        if restore is None:
            sch_result[SZ_STATUS] = RestoreStatus.EMPTY
            empty.append(child)
        else:
            sch_result[SZ_STATUS] = RestoreStatus.NOT_ATTEMPTED
            to_restore.append((child, restore, sch_result))

    def sch_key(sch: EvoScheduleZoneT) -> str | None:
        return sch.get(SZ_NAME) if match_by_name else sch.get(SZ_ZONE_ID)

    zones = tcs.zone_by_name if match_by_name else tcs.zone_by_id

    num_zones = Counter(zone.name if match_by_name else zone.id for zone in tcs.zones)
    num_schs = Counter(sch_key(sch) for sch in schedules[SZ_ZONES])

    for sch in schedules[SZ_ZONES]:
        key = sch_key(sch)
        label = f"'{key or sch.get(SZ_ZONE_ID) or sch.get(SZ_NAME)}'"

        zon_result = _unmatched_result(key)
        result[SZ_ZONES].append(zon_result)

        if key is None or (zone := zones.get(key)) is None:
            unmatched.append(f"{label}: it has no match")
        elif num_zones[key] > 1:
            unmatched.append(f"{label}: it matches {num_zones[key]} zones")
        elif num_schs[key] > 1:
            unmatched.append(
                f"{label}: there are {num_schs[key]} entries in the backup"
            )
        else:
            zon_days = sch[SZ_DAILY_SCHEDULES]
            restore = partial(zone.set_schedule, zon_days) if zon_days else None
            add_match(zone, restore, zon_result)

    if (dhw_sch := schedules.get(SZ_DHW)) is not None:
        dhw = tcs.hotwater

        dhw_result = _unmatched_result(
            None if match_by_name else dhw_sch.get(SZ_DHW_ID)
        )
        result[SZ_DHW] = dhw_result

        if dhw and (match_by_name or dhw_sch.get(SZ_DHW_ID) == dhw.id):
            dhw_days = dhw_sch[SZ_DAILY_SCHEDULES]
            add_match(
                dhw,
                partial(dhw.set_schedule, dhw_days) if dhw_days else None,
                dhw_result,
            )
        else:
            unmatched.append(f"'{dhw_sch.get(SZ_DHW_ID, _DHW)}': it has no match")

    return to_restore, empty, unmatched, result


class _TcsLogger(logging.LoggerAdapter[logging.Logger]):
    """Prefix each message with the TCS, as it is what does a backup/restore."""

    def __init__(self, tcs: _TcsSchedulesBase, logger: logging.Logger) -> None:
        super().__init__(logger)
        self._prefix: Final = f"{tcs} ({tcs.location.name})"

    def process(
        self, msg: object, kwargs: MutableMapping[str, Any]
    ) -> tuple[str, MutableMapping[str, Any]]:
        """Return the message, with its prefix."""
        return f"{self._prefix}: {msg}", kwargs


def _label(child: _ScheduleBase[Any, Any], /) -> str:
    """Return a zone (with its name), or the DHW, as a string for a log message.

    The DHW's name is not needed, as a TCS has 0-1 DHW (and it is that of its location).
    """
    return str(child) if child is child.tcs.hotwater else f"{child} ({child.name})"


def _key(child: HotWater | Zone, /, *, match_by_name: bool) -> str:
    """Return what a zone/DHW's schedule in a backup was matched by, for a log message."""
    if not match_by_name:
        return f"'{child.id}'"
    return f"'{_DHW if child is child.tcs.hotwater else child.name}'"


def _why(err: exc.EvohomeError, child: HotWater | Zone, /) -> str:
    """Return the message of an error, less its zone/DHW (if the log has its label)."""
    return str(err).removeprefix(f"{child}: ")


def _log_odd_switchpoints(child: HotWater | Zone, /, *, logger: _TcsLogger) -> None:
    """Log if the schedule just sent to a zone/DHW has switchpoints that may be a mistake.

    There is a warning for times that are repeated in a day. Times/temperatures that are
    not a multiple of the resolution (usually 10 minutes, and 0.5 degrees) are only
    logged at debug. The vendor accepts all of these.
    """

    label = _label(child)
    times: set[str] = set()
    temps: set[float] = set()

    for day in child.schedule:
        temps.update(
            sp[SZ_HEAT_SETPOINT]
            for sp in day[SZ_SWITCHPOINTS]
            if SZ_HEAT_SETPOINT in sp  # i.e. not a DHW
        )
        counts = Counter(sp[SZ_TIME_OF_DAY] for sp in day[SZ_SWITCHPOINTS])
        times.update(counts)

        if repeated := sorted(t for t, num in counts.items() if num > 1):
            logger.warning(
                f"Schedule of {label} has repeated times on {day[SZ_DAY_OF_WEEK]}:"
                f" {', '.join(repeated)}"
            )

    if (limits := child.schedule_capabilities) is None:  # non-evohome
        return

    resolution = as_timedelta(limits[SZ_TIMING_RESOLUTION])

    if off := sorted(t for t in times if resolution and as_timedelta(t) % resolution):
        minutes = resolution.total_seconds() / 60
        logger.debug(
            f"Schedule of {label} has times that are not a multiple of {minutes:g}"
            f" minutes: {', '.join(off)}"
        )

    if SZ_SETPOINT_VALUE_RESOLUTION not in limits:  # a DHW
        return

    degrees = limits[SZ_SETPOINT_VALUE_RESOLUTION]

    # not by modulo, as (e.g.) 0.3 % 0.1 isn't 0
    if odd := sorted(
        t for t in temps if degrees and not isclose(t / degrees, round(t / degrees))
    ):
        logger.debug(
            f"Schedule of {label} has temperatures that are not a multiple of"
            f" {degrees:g} degrees: {', '.join(map(str, odd))}"
        )


async def _restore_one(
    child: HotWater | Zone,
    restore: _RestoreFnc,
    /,
    *,
    logger: _TcsLogger,
) -> RestoreStatus:
    """Restore a schedule, and return what became of it.

    If it doesn't appear to have been restored, log why: it was rejected, its comm task
    failed, or that can't be followed.

    Raise an InvalidSetScheduleError if the schedule is invalid (so, it wasn't sent), or
    a TimeoutError if its comm task takes too long.
    """

    label = _label(child)

    try:
        comm_task = await restore()
    except exc.ApiCallRejectedError as err:
        logger.warning(f"Failed to restore schedule of {label}: {err}")
        return RestoreStatus.REJECTED
    except exc.CommTaskFailedError as err:  # was accepted, but has no comm task
        logger.warning(f"Unable to confirm restore of schedule of {label}: {err}")
        return RestoreStatus.UNCONFIRMED

    _log_odd_switchpoints(child, logger=logger)

    try:
        async with asyncio.timeout(_RESTORE_TIMEOUT):
            await comm_task.wait()
    except exc.CommTaskFailedError as err:
        logger.warning(f"Failed to restore schedule of {label}: {err}")
        return RestoreStatus.FAILED
    except exc.EvohomeError as err:
        # if it would recur, the next PUT will raise
        logger.warning(f"Unable to confirm restore of schedule of {label}: {err}")
        return RestoreStatus.UNCONFIRMED

    return RestoreStatus.RESTORED


def _was_any_sent(attempted: list[_ToRestore], /) -> bool:
    """Return True if any schedule was (or may have been) accepted by the vendor."""
    return any(
        sch_result[SZ_STATUS]
        in (RestoreStatus.RESTORED, RestoreStatus.FAILED, RestoreStatus.UNCONFIRMED)
        for _, _, sch_result in attempted
    )


def _status_of_error(
    err: exc.EvohomeError | TimeoutError, label: str, /, *, logger: _TcsLogger
) -> RestoreStatus:
    """Return what became of a schedule whose restore raised an error, and log why."""

    if isinstance(err, (exc.ApiRateLimitExceededError, exc.AuthenticationFailedError)):
        logger.warning(f"Failed to restore schedule of {label}: {err}")
        return RestoreStatus.FAILED  # the vendor didn't act upon the PUT

    # otherwise, it may have been sent (e.g. if the connection was then lost)
    why = (
        f"no result after {_RESTORE_TIMEOUT} seconds"
        if isinstance(err, TimeoutError)
        else err
    )
    logger.warning(f"Unable to confirm restore of schedule of {label}: {why}")
    return RestoreStatus.UNCONFIRMED


async def _restore_each(
    to_restore: list[_ToRestore],
    /,
    *,
    match_by_name: bool,
    logger: _TcsLogger,
) -> None:
    """Restore each schedule in turn, waiting for its comm task to end.

    Update the result of each, with what became of it.

    Raise an InvalidSetScheduleError if none were sent, as all are invalid. Any other
    error stops the restore, but is raised only if none were sent before it: otherwise,
    the caller wouldn't have the results of those that were.
    """

    labels = [_label(child) for child, _, _ in to_restore]
    restored: list[str] = []
    invalid: list[str] = []

    def warn_of_stop(idx: int, err: BaseException) -> None:
        """Warn that the restore has stopped part-way, and of how far it got."""
        why = (
            "as the others would be queued behind it"  # a gateway does one at a time
            if isinstance(err, TimeoutError)
            else f"by {type(err).__name__}"
        )
        logger.warning(
            f"Restore stopped at {labels[idx]}, {why};"
            f" appear to have been restored: {', '.join(restored) or 'none'};"
            f" not attempted: {', '.join(labels[idx + 1 :]) or 'none'}"
        )

    for i, (child, restore, sch_result) in enumerate(to_restore):
        try:
            status = await _restore_one(child, restore, logger=logger)

        except exc.InvalidSetScheduleError as err:  # so, it wasn't sent
            key = _key(child, match_by_name=match_by_name)
            why = err.__cause__ or err  # the former has no zone/DHW
            logger.warning(f"Schedule ignored of {key}: {why}")
            invalid.append(str(err))
            status = RestoreStatus.INVALID

        except asyncio.CancelledError as err:
            warn_of_stop(i, err)
            raise

        except (exc.EvohomeError, TimeoutError) as err:  # would recur for the others
            if not isinstance(err, TimeoutError) and not _was_any_sent(to_restore[:i]):
                warn_of_stop(i, err)
                raise

            sch_result[SZ_STATUS] = _status_of_error(err, labels[i], logger=logger)
            if labels[i + 1 :]:
                warn_of_stop(i, err)
            break

        sch_result[SZ_STATUS] = status

        if status is RestoreStatus.RESTORED:
            restored.append(labels[i])
            logger.info(f"Schedule sent to {labels[i]} ({i + 1} of {len(to_restore)})")

    if invalid and len(invalid) == len(to_restore):
        raise exc.InvalidSetScheduleError("; ".join(invalid))


class _TcsSchedulesBase(EntityBase[EvoTcsStatusT]):
    """Provide the backup/restore of schedules for a ControlSystem."""

    location: Location

    zones: list[Zone]
    zone_by_id: dict[str, Zone]
    hotwater: HotWater | None

    if TYPE_CHECKING:  # the subclass has this property

        @property
        def zone_by_name(self) -> dict[str, Zone]: ...

    async def backup_schedules(self) -> EvoTcsSchedulesT:
        """Backup all schedules from the TCS.

        A zone/DHW whose schedule can't be retrieved is left out (with a warning), but an
        empty schedule (i.e. no days) is kept: a zone may have no schedule.

        Raise an InvalidGetScheduleError if that leaves none. Its reason is
        SCHEDULE_MISSING if no zone/DHW has a schedule, or SCHEDULE_INVALID if any has one
        that is invalid.
        """

        logger = _TcsLogger(self, self._logger)

        reasons: set[ResponseErrorReason] = set()  # why any zones/DHW were left out

        @overload
        async def get_schedule(
            child: Zone,
        ) -> list[EvoZonScheduleDayOfWeekT] | None: ...
        @overload
        async def get_schedule(
            child: HotWater,
        ) -> list[EvoDhwScheduleDayOfWeekT] | None: ...

        async def get_schedule(
            child: HotWater | Zone,
        ) -> list[EvoDhwScheduleDayOfWeekT] | list[EvoZonScheduleDayOfWeekT] | None:
            try:
                daily_schedules = await child.get_schedule()
            except exc.InvalidGetScheduleError as err:
                reasons.add(err.reason)
                logger.warning(
                    f"Schedule ignored of {_label(child)}: {_why(err, child)}"
                )
                return None

            logger.debug(f"Schedule received from {_label(child)}")
            return daily_schedules

        num_children = len(self.zones) + (self.hotwater is not None)

        logger.debug(f"Backing up {num_children} schedule(s)...")

        schedules: EvoTcsSchedulesT = {SZ_ZONES: []}

        for zone in self.zones:
            if (zon_days := await get_schedule(zone)) is not None:
                schedules[SZ_ZONES].append(
                    {
                        SZ_ZONE_ID: zone.id,
                        SZ_NAME: zone.name,
                        SZ_DAILY_SCHEDULES: zon_days,
                    }
                )

        if (dhw := self.hotwater) and (dhw_days := await get_schedule(dhw)) is not None:
            schedules[SZ_DHW] = {SZ_DHW_ID: dhw.id, SZ_DAILY_SCHEDULES: dhw_days}

        if not schedules[SZ_ZONES] and SZ_DHW not in schedules:
            is_missing = reasons <= {ResponseErrorReason.SCHEDULE_MISSING}
            raise exc.InvalidGetScheduleError(
                f"{self}: No schedules to back up (all are missing/invalid)",
                reason=ResponseErrorReason.SCHEDULE_MISSING
                if is_missing
                else ResponseErrorReason.SCHEDULE_INVALID,
            )

        num_backed_up = len(schedules[SZ_ZONES]) + (SZ_DHW in schedules)

        logger.info(f"Backed up {num_backed_up} of {num_children} schedule(s)")

        return schedules

    async def restore_schedules(
        self,
        schedules: EvoTcsSchedulesT,
        *,
        match_by_name: bool | None = None,
    ) -> EvoTcsRestoreResultT:
        """Restore schedules to the TCS and return what became of each.

        The schedules are restored one at a time, each waiting for its comm task to end.
        This usually takes up to 20 seconds per schedule, so it may take minutes.

        The default is to match a schedule to its zone/DHW by ID (names are ignored).
        With match_by_name, a zone is matched by name (IDs are ignored), and the DHW
        needs no matching (a TCS has 0-1 DHW).

        The result has the status of each schedule in the backup (see RestoreStatus), with
        its ID/name there (the source), and the ID of its zone/DHW (the target).

        Each of these is skipped, with a warning, and the others are restored:
        - a schedule that has no match (is unmatched), or is invalid for its zone/DHW
        - schedules with the same ID (or name, if matching by name), or with a name that
          zones share, as their match is ambiguous (so they too are unmatched)

        An empty schedule (i.e. no days) is also skipped, as the vendor would reject it.
        This has no warning, as a zone may have no schedule.

        A zone/DHW that has no schedule in the backup is left as it is, with a warning.

        There is also a warning, but the schedule is restored, if:
        - a zone matched by ID has another name in the backup (e.g. it was renamed)
        - any times are repeated in a day

        Times/temperatures that are not a multiple of the resolution of the zone/DHW
        (usually 10 minutes, and 0.5 degrees) are also restored, and logged at debug.

        If a schedule is rejected by the vendor, or its comm task fails, or can't be
        followed (is unconfirmed), there is a warning, and the others are still restored.

        These stop the restore, with a warning, and the others are not attempted:
        - a comm task has not ended after 2 minutes, as the others would be queued
          behind it
        - any other error (e.g. no connection, or a rate limit): it is raised, but only
          if no schedules had been sent before it, as otherwise there'd be no result

        Even restored is not proof that the controller has the schedule: if it is off, it
        is lost, although its comm task succeeds, and the vendor may take 15 minutes to
        notice.

        If the restore is cancelled, a warning says which schedules had been restored, and
        which had not been attempted.

        As it may take minutes, its progress is logged (at info).

        Raise an InvalidSetScheduleError, before any are restored, if the backup is
        malformed, if none of its schedules have a match, or if none can be restored as
        they are invalid.
        """

        logger = _TcsLogger(self, self._logger)
        match_by_name = bool(match_by_name)

        schedules = _validate_schedules_wrapper(schedules)

        to_restore, empty, unmatched, result = _match_schedules(
            self, schedules, match_by_name=match_by_name
        )

        if not to_restore and not empty:
            raise exc.InvalidSetScheduleError(
                f"Invalid schedules: none match exactly one zone/DHW of {self.id} by"
                f" {'name' if match_by_name else 'ID'}, consider matching by"
                f" {'ID' if match_by_name else 'name'}",
                reason=RequestErrorReason.SCHEDULE_UNMATCHED,
            )

        num_schedules = len(to_restore) + len(unmatched)  # i.e. excl. any empty
        of_total = f" of {num_schedules}" if unmatched else ""

        logger.info(
            f"Restoring {len(to_restore)}{of_total} schedule(s), matched by"
            f" {'name' if match_by_name else 'ID'}..."
        )

        for label_and_why in dict.fromkeys(unmatched):  # once only, if repeated
            logger.warning(f"Schedule ignored of {label_and_why}")

        matched_ids = {child.id for child in (*(c for c, _, _ in to_restore), *empty)}
        children: list[HotWater | Zone] = [*self.zones, *filter(None, [self.hotwater])]

        # incl. any that are ambiguous, for which there is already a warning
        keys = {
            sch.get(SZ_NAME if match_by_name else SZ_ZONE_ID)
            for sch in schedules[SZ_ZONES]
        }

        for child in children:
            key = child.name if match_by_name else child.id
            if child.id not in matched_ids and key not in keys:
                logger.warning(f"No schedule to restore for {_label(child)}")

        for sch in schedules[SZ_ZONES] if not match_by_name else ():
            if (id_ := sch.get(SZ_ZONE_ID)) not in matched_ids:
                continue
            if (name := sch.get(SZ_NAME)) not in (None, self.zone_by_id[id_].name):
                logger.warning(
                    f"Schedule of {_label(self.zone_by_id[id_])} has another name in the"
                    f" backup: {name}"
                )

        for child in empty:
            key = _key(child, match_by_name=match_by_name)
            try:
                child.SCH_SCHEDULE({SZ_DAILY_SCHEDULES: []})
            except vol.Invalid as err:  # always, as it has no days
                logger.debug(f"Schedule ignored of {key}: {err}")

        await _restore_each(to_restore, match_by_name=match_by_name, logger=logger)

        num_restored = sum(
            r[SZ_STATUS] is RestoreStatus.RESTORED for _, _, r in to_restore
        )
        logger.info(
            f"{num_restored} of {num_schedules} schedule(s) appear to have been restored"
        )

        return result

    @deprecated("ControlSystem.get_schedules() is deprecated: use .backup_schedules()")
    async def get_schedules(self) -> EvoTcsSchedulesT:
        """Backup all schedules from the TCS.

        Deprecated: use backup_schedules().
        """
        return await self.backup_schedules()

    @deprecated("ControlSystem.set_schedules() is deprecated: use .restore_schedules()")
    async def set_schedules(
        self,
        schedules: EvoTcsSchedulesT,
        *,
        match_by_name: bool | None = None,
    ) -> bool:
        """Restore schedules to the TCS and return True if all appear to have been restored.

        Deprecated: use restore_schedules(), which takes the same arguments, but returns
        what became of each schedule.
        """
        result = await self.restore_schedules(schedules, match_by_name=match_by_name)

        return all(
            r[SZ_STATUS] in (RestoreStatus.RESTORED, RestoreStatus.EMPTY)
            for r in (*result[SZ_ZONES], *filter(None, [result.get(SZ_DHW)]))
        )
