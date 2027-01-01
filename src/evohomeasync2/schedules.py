"""Backup/restore of the schedules of a TCS (for the TCC v2 API).

The format of a backup is the library's own, not the vendor's (so it isn't in the schemas
folder), but each schedule within it is as per the vendor's (see: schemas/schedule.py),
and is validated only by its zone/DHW (see: its SCH_SCHEDULE), not here.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from functools import partial
from typing import TYPE_CHECKING, Final, overload
from warnings import deprecated

import probatio as vol

from . import exceptions as exc
from .const import SZ_DAILY_SCHEDULES, SZ_DHW, SZ_DHW_ID, SZ_NAME, SZ_ZONE_ID, SZ_ZONES
from .entity_base import EntityBase
from .exceptions import RequestErrorReason
from .typedefs import EvoTcsStatusT

if TYPE_CHECKING:
    import logging
    from collections.abc import Awaitable, Callable

    from _evohome.helpers import Validator

    from . import Location
    from .comm_task import CommTask
    from .hotwater import HotWater
    from .typedefs import (
        EvoDhwScheduleDayOfWeekT,
        EvoScheduleZoneT,
        EvoTcsSchedulesT,
        EvoZonScheduleDayOfWeekT,
    )
    from .zone import Zone

    type _RestoreFnc = Callable[[], Awaitable[CommTask]]


# a schedule usually takes up to 20 seconds, but it may be queued behind other comm tasks
_RESTORE_TIMEOUT: Final = 120  # seconds, for each schedule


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


def _match_schedules(
    tcs: _TcsSchedulesBase, schedules: EvoTcsSchedulesT, /, *, match_by_name: bool
) -> tuple[list[tuple[HotWater | Zone, _RestoreFnc | None]], list[str]]:
    """Return the zones/DHW of a TCS that have a schedule, and why others don't match.

    With each zone/DHW is a function to restore its schedule, or None if it is empty.

    A schedule without the ID/name that it is to be matched by has no match. Nor does one
    with an ID/name that isn't unique, as it can't be known which of them is wanted: the
    vendor's IDs are unique, but zones can share a name, and a backup can be edited.
    """

    matched: list[tuple[HotWater | Zone, _RestoreFnc | None]] = []
    unmatched: list[str] = []

    def sch_key(sch: EvoScheduleZoneT) -> str | None:
        return sch.get(SZ_NAME) if match_by_name else sch.get(SZ_ZONE_ID)

    zones = tcs.zone_by_name if match_by_name else tcs.zone_by_id

    num_zones = Counter(zone.name if match_by_name else zone.id for zone in tcs.zones)
    num_schs = Counter(sch_key(sch) for sch in schedules[SZ_ZONES])

    for sch in schedules[SZ_ZONES]:
        key = sch_key(sch)
        label = f"{sch.get(SZ_ZONE_ID)} ({sch.get(SZ_NAME)})"

        if key is None or (zone := zones.get(key)) is None:
            unmatched.append(f"{label}: it has no match")
        elif num_zones[key] > 1:
            unmatched.append(f"{label}: its name is that of {num_zones[key]} zones")
        elif num_schs[key] > 1:
            unmatched.append(f"{label}: its zone has {num_schs[key]} schedules")
        else:
            zon_days = sch[SZ_DAILY_SCHEDULES]
            restore = partial(zone.set_schedule, zon_days) if zon_days else None
            matched.append((zone, restore))

    if (dhw_sch := schedules.get(SZ_DHW)) is not None:
        dhw = tcs.hotwater

        if dhw and (match_by_name or dhw_sch.get(SZ_DHW_ID) == dhw.id):
            dhw_days = dhw_sch[SZ_DAILY_SCHEDULES]
            matched.append(
                (dhw, partial(dhw.set_schedule, dhw_days) if dhw_days else None)
            )
        else:
            unmatched.append(f"DHW {dhw_sch.get(SZ_DHW_ID)}: it has no match")

    return matched, unmatched


async def _restore_each(
    to_restore: list[tuple[HotWater | Zone, _RestoreFnc]],
    /,
    *,
    logger: logging.Logger,
) -> tuple[int, int]:
    """Restore each schedule in turn, waiting for its comm task to end.

    Return how many were sent, and how many of those appear to have been restored.

    Raise an InvalidSetScheduleError if none were sent, as all are invalid.
    """

    num_sent = num_restored = 0
    invalid: list[str] = []

    for i, (child, restore) in enumerate(to_restore, start=1):
        label = f"{child.id} ({child.name})"

        try:
            comm_task = await restore()
        except exc.InvalidSetScheduleError as err:  # so, it wasn't sent
            logger.warning(f"Ignoring schedule of {label}: {err}")
            invalid.append(str(err))
            continue
        except (exc.ApiCallRejectedError, exc.CommTaskFailedError) as err:
            logger.warning(f"Failed to restore schedule of {label}: {err}")
            num_sent += 1
            continue

        num_sent += 1

        try:
            async with asyncio.timeout(_RESTORE_TIMEOUT):
                await comm_task.wait()
        except exc.CommTaskFailedError as err:
            logger.warning(f"Failed to restore schedule of {label}: {err}")
        except exc.EvohomeError as err:
            # if it would recur, the next PUT will raise
            logger.warning(f"Unable to confirm restore of schedule of {label}: {err}")
        except TimeoutError:  # the gateway does one task at a time
            logger.warning(
                f"Unable to confirm restore of schedule of {label}: no result after"
                f" {_RESTORE_TIMEOUT} seconds"
            )
            for other, _ in to_restore[i:]:
                logger.warning(
                    f"Ignoring schedule of {other.id} ({other.name}): not attempted"
                )
            break
        else:
            logger.debug(f"Schedule of {label} appears to have been restored")
            num_restored += 1

    if invalid and not num_sent:
        raise exc.InvalidSetScheduleError("; ".join(invalid))

    return num_sent, num_restored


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
        """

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
                return await child.get_schedule()
            except exc.InvalidGetScheduleError:
                self._logger.warning(
                    f"Ignoring {child.id} ({child.name}): missing/invalid schedule"
                )
            return None

        self._logger.info(
            f"Schedules: Backing up from {self.id} ({self.location.name})"
        )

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

        return schedules

    async def restore_schedules(
        self,
        schedules: EvoTcsSchedulesT,
        *,
        match_by_name: bool | None = None,
    ) -> bool:
        """Restore schedules to the TCS and return True if all appear to have been restored.

        The schedules are restored one at a time, each waiting for its comm task to end.
        This usually takes up to 20 seconds per schedule, so it may take minutes.

        The default is to match a schedule to its zone/DHW by ID (names are ignored).
        With match_by_name, a zone is matched by name (IDs are ignored), and the DHW
        needs no matching (a TCS has 0-1 DHW).

        Each of these is skipped, with a warning, and the others are restored:
        - a schedule that has no match, or is invalid for its zone/DHW: the result will
          be False
        - schedules with the same ID (or name, if matching by name), or with a name that
          zones share, as their match is ambiguous: the result will be False
        - an empty schedule (i.e. no days), as the vendor would reject it: this doesn't
          affect the result, as a zone may have no schedule

        A zone/DHW that has no schedule in the backup is left as it is, with a warning.

        The result is also False, with a warning, if:
        - a schedule is rejected by the vendor, or its comm task fails, or can't be
          followed: the others are still restored
        - a comm task has not ended after 2 minutes: the others are not attempted, as
          their tasks would be queued behind it

        Even True is not proof that the controller has the schedules: if it is off, they
        are lost, although their comm tasks succeed, and the vendor may take 15 minutes
        to notice.

        Any other error (e.g. no connection, or a rate limit) is raised, and so stops the
        restore.

        Raise an InvalidSetScheduleError, before any are restored, if the backup is
        malformed, if none of its schedules have a match, or if none can be restored as
        they are invalid.
        """

        self._logger.debug(
            f"Schedules: Restoring (matched by {'name' if match_by_name else 'id'})"
            f" to {self.id} ({self.location.name})"
        )

        schedules = _validate_schedules_wrapper(schedules)

        matched, unmatched = _match_schedules(
            self, schedules, match_by_name=bool(match_by_name)
        )

        if not matched:
            raise exc.InvalidSetScheduleError(
                f"Invalid schedules: none match exactly one zone/DHW of {self.id} by"
                f" {'name' if match_by_name else 'ID'}, consider matching by"
                f" {'ID' if match_by_name else 'name'}",
                reason=RequestErrorReason.SCHEDULE_UNMATCHED,
            )

        for label_and_why in unmatched:
            self._logger.warning(f"Ignoring schedule of {label_and_why}")

        matched_ids = {child.id for child, _ in matched}
        children: list[HotWater | Zone] = [*self.zones, *filter(None, [self.hotwater])]

        for child in [c for c in children if c.id not in matched_ids]:
            self._logger.warning(
                f"No schedule to restore for {child.id} ({child.name})"
            )

        to_restore: list[tuple[HotWater | Zone, _RestoreFnc]] = []

        for child, restore in matched:
            if restore is not None:
                to_restore.append((child, restore))
                continue
            self._logger.warning(
                f"Ignoring schedule of {child.id} ({child.name}): it is empty"
            )

        num_sent, num_restored = await _restore_each(to_restore, logger=self._logger)

        if num_sent:
            self._logger.debug(
                f"Schedules: {num_restored} of {len(to_restore)} appear to have been"
                f" restored to {self.id} ({self.location.name})"
            )

        return not unmatched and num_restored == len(to_restore)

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

        Deprecated: use restore_schedules(), which takes the same arguments.
        """
        return await self.restore_schedules(schedules, match_by_name=match_by_name)
