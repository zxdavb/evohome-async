"""Temperature control systems (for the TCC v2 API)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime as dt
from functools import cached_property, partial
from typing import TYPE_CHECKING, Final, overload
from warnings import deprecated

import probatio as vol

from _evohome.helpers import Case, as_local_dtm

from . import exceptions as exc
from .comm_task import CommTask
from .const import (
    SZ_ACTIVE_FAULTS,
    SZ_ALLOWED_SYSTEM_MODES,
    SZ_DAILY_SCHEDULES,
    SZ_DHW,
    SZ_DHW_ID,
    SZ_FAULT_TYPE,
    SZ_IS_PERMANENT,
    SZ_MODE,
    SZ_MODEL_TYPE,
    SZ_NAME,
    SZ_PERMANENT,
    SZ_SINCE,
    SZ_SYSTEM_ID,
    SZ_SYSTEM_MODE,
    SZ_SYSTEM_MODE_STATUS,
    SZ_TIME_UNTIL,
    SZ_ZONE_ID,
    SZ_ZONES,
    URL_TCS_MODE,
    FaultType,
    SystemMode,
    TcsModelType,
)
from .exceptions import RequestErrorReason, ResponseErrorReason
from .hotwater import HotWater
from .schedules import SCH_SCHEDULES_WRAPPER
from .schemas.const import TccEntityType
from .schemas.status import factory_tcs_status
from .typedefs import EvoTcsStatusT
from .zone import ActiveFaultsBase, Zone, _TccModeMixin

if TYPE_CHECKING:
    import logging
    from collections.abc import Awaitable, Callable
    from datetime import timedelta as td

    from _evohome.helpers import Validator

    from . import Gateway, Location
    from .auth import Auth
    from .typedefs import (
        EvoAllowedSystemModesT,
        EvoDhwScheduleDayOfWeekT,
        EvoSetSystemModeT,
        EvoSystemModeStatusT,
        EvoTcsConfigResponseT,
        EvoTcsConfigT,
        EvoTcsSchedulesT,
        EvoTcsStatusResponseT,
        EvoZonScheduleDayOfWeekT,
    )

    type _RestoreFnc = Callable[[], Awaitable[CommTask]]


# a schedule usually takes up to 20 seconds, but it may be queued behind other comm tasks
_RESTORE_TIMEOUT: Final = 120  # seconds, for each schedule

# with either of these, a schedule won't reach the controller (its task may yet succeed)
_COMMS_LOST_FAULTS: Final = (FaultType.GWY_X_CL, FaultType.TCS_X_CL)

# a zone with either of these is a ghost zone, and is ignored (with a warning)
_GHOST_ZONE_REASONS: Final = (
    ResponseErrorReason.ZONE_MODEL_UNKNOWN,
    ResponseErrorReason.ZONE_TYPE_UNKNOWN,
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
    tcs: ControlSystem, schedules: EvoTcsSchedulesT, /, *, match_by_name: bool
) -> tuple[list[tuple[HotWater | Zone, _RestoreFnc | None]], list[str]]:
    """Return the zones/DHW of a TCS that have a schedule, and what has no match.

    With each zone/DHW is a function to restore its schedule, or None if it is empty.

    A schedule without the ID/name that it is to be matched by has no match.
    """

    matched: list[tuple[HotWater | Zone, _RestoreFnc | None]] = []
    unmatched: list[str] = []

    zones = tcs.zone_by_name if match_by_name else tcs.zone_by_id

    for sch in schedules[SZ_ZONES]:
        key = sch.get(SZ_NAME) if match_by_name else sch.get(SZ_ZONE_ID)

        if key is not None and (zone := zones.get(key)) is not None:
            zon_days = sch[SZ_DAILY_SCHEDULES]
            restore = partial(zone.set_schedule, zon_days) if zon_days else None
            matched.append((zone, restore))
        else:
            unmatched.append(f"{sch.get(SZ_ZONE_ID)} ({sch.get(SZ_NAME)})")

    if (dhw_sch := schedules.get(SZ_DHW)) is not None:
        dhw = tcs.hotwater

        if dhw and (match_by_name or dhw_sch.get(SZ_DHW_ID) == dhw.id):
            dhw_days = dhw_sch[SZ_DAILY_SCHEDULES]
            matched.append(
                (dhw, partial(dhw.set_schedule, dhw_days) if dhw_days else None)
            )
        else:
            unmatched.append(f"DHW {dhw_sch.get(SZ_DHW_ID)}")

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


def _comms_lost_faults(tcs: ControlSystem) -> list[str]:
    """Return any active faults that mean a schedule won't reach the controller.

    They are as of the latest status: it isn't fetched here.
    """

    return [
        f"{fault[SZ_FAULT_TYPE]} since {fault[SZ_SINCE].isoformat()}"
        for fault in (*tcs.gateway.active_faults, *tcs.active_faults)
        if fault[SZ_FAULT_TYPE] in _COMMS_LOST_FAULTS
    ]


class ControlSystem(_TccModeMixin, ActiveFaultsBase[EvoTcsStatusT]):
    """Instance of a gateway's TCS (temperatureControlSystem)."""

    _TCC_TYPE = TccEntityType.TCS

    SCH_STATUS: Validator[EvoTcsStatusResponseT] = factory_tcs_status(Case.PYTHONIC)

    def __init__(self, gateway: Gateway, config: EvoTcsConfigResponseT) -> None:
        super().__init__(config[SZ_SYSTEM_ID])

        self.gateway = gateway  # parent
        self.location: Location = gateway.location

        # children
        self.zones: list[Zone] = []
        self.zone_by_id: dict[str, Zone] = {}

        self.hotwater: HotWater | None = None

        # the entity's own config, without its children's...
        self._config: Final[EvoTcsConfigT] = {
            SZ_SYSTEM_ID: config[SZ_SYSTEM_ID],
            SZ_MODEL_TYPE: config[SZ_MODEL_TYPE],
            SZ_ALLOWED_SYSTEM_MODES: config[SZ_ALLOWED_SYSTEM_MODES],
        }

        if self.model not in TcsModelType:
            self._logger.warning(
                "%s: Unexpected TCS model '%s' (YMMV)", self, self.model
            )

        for zon_entry in config[SZ_ZONES]:
            try:
                zone = Zone(self, zon_entry)
            except exc.InvalidGetConfigError as err:
                if err.reason not in _GHOST_ZONE_REASONS:
                    raise
                self._logger.warning(
                    f"{self}: zone_id='{zon_entry[SZ_ZONE_ID]}' ignored: {err}"
                )
            else:
                self.zones.append(zone)
                self.zone_by_id[zone.id] = zone

        if dhw_entry := config.get(SZ_DHW):
            self.hotwater = HotWater(self, dhw_entry)

    @cached_property
    def _auth(self) -> Auth:
        return self.location.client.auth

    @cached_property
    def _logger(self) -> logging.Logger:
        return self.location.client.logger

    @property  # not strictly static, but library largely assumes so
    def config(self) -> EvoTcsConfigT:
        """Return the latest config of the entity."""
        return self._config

    @property
    def zone_by_name(self) -> dict[str, Zone]:
        """Return the zones by name (names are not fixed attrs)."""
        return {zone.name: zone for zone in self.zones}

    # Config attrs...

    @property
    def name(self) -> str:
        """Return the name of the TCS, which is the name of its location.

        The vendor's config has no name for the TCS, and a location has 0-1 TCSs.
        """
        return self.location.name

    @cached_property
    def model(self) -> TcsModelType | str:
        return self._config[SZ_MODEL_TYPE]

    @cached_property
    def allowed_system_modes(self) -> tuple[EvoAllowedSystemModesT, ...]:
        """

        Some systems support a subset of these modes:
        "allowed_system_modes": [
            {"system_mode": "heating_off",      "can_be_permanent": true, "can_be_temporary": false},
            {"system_mode": "auto",             "can_be_permanent": true, "can_be_temporary": false},
            {"system_mode": "auto_with_reset",  "can_be_permanent": true, "can_be_temporary": false},
            {"system_mode": "auto_with_eco",    "can_be_permanent": true, "can_be_temporary": true, "timing_mode": "duration", "max_duration":  "1.00:00:00", "timing_resolution":   "01:00:00"},
            {"system_mode": "away",             "can_be_permanent": true, "can_be_temporary": true, "timing_mode": "period",   "max_duration": "99.00:00:00", "timing_resolution": "1.00:00:00"},
            {"system_mode": "day_off",          "can_be_permanent": true, "can_be_temporary": true, "timing_mode": "period",   "max_duration": "99.00:00:00", "timing_resolution": "1.00:00:00"},
            {"system_mode": "custom",           "can_be_permanent": true, "can_be_temporary": true, "timing_mode": "period",   "max_duration": "99.00:00:00", "timing_resolution": "1.00:00:00"}
        ]

        Other systems support only these:
        "allowed_system_modes": [
            {"system_mode": "off",              "can_be_permanent": true, "can_be_temporary": false},
            {"system_mode": "heat",             "can_be_permanent": true, "can_be_temporary": false}
        ]
        """

        return tuple(self._config[SZ_ALLOWED_SYSTEM_MODES])

    @cached_property  # a convenience attr, derived from allowed_system_modes
    def allowed_modes(self) -> tuple[SystemMode, ...]:
        return tuple(d[SZ_SYSTEM_MODE] for d in self.allowed_system_modes)

    @cached_property
    def _allowed_modes_table(self) -> dict[SystemMode, EvoAllowedSystemModesT]:
        """Return the allowed_system_modes, keyed by system_mode."""
        return {d[SZ_SYSTEM_MODE]: d for d in self.allowed_system_modes}

    # Status (state) attrs & methods...

    def _update_status(self, status: EvoTcsStatusResponseT) -> None:
        """Update the TCS's status and cascade to its descendants."""

        self._update_faults(status[SZ_ACTIVE_FAULTS])

        # cascade the child status to descendants...
        for zon_status in status[SZ_ZONES]:
            if zone := self.zone_by_id.get(zon_status[SZ_ZONE_ID]):
                zone._update_status(zon_status)  # noqa: SLF001

            else:
                self._logger.warning(
                    f"{self}: zone_id='{zon_status[SZ_ZONE_ID]}' not known"
                    ", (has the system configuration been changed?)"
                )

        if dhw_status := status.get(SZ_DHW):
            if self.hotwater and self.hotwater.id == dhw_status[SZ_DHW_ID]:
                self.hotwater._update_status(dhw_status)  # noqa: SLF001

            else:
                self._logger.warning(
                    f"{self}: dhw_id='{dhw_status[SZ_DHW_ID]}' not known"
                    ", (has the system configuration been changed?)"
                )

        # the entity's own status, without its children's...
        self._status = {
            SZ_SYSTEM_ID: status[SZ_SYSTEM_ID],
            SZ_ACTIVE_FAULTS: status[SZ_ACTIVE_FAULTS],
            SZ_SYSTEM_MODE_STATUS: status[SZ_SYSTEM_MODE_STATUS],
        }
        self._status_last_updated = dt.now(tz=UTC)

    @property
    def system_mode_status(self) -> EvoSystemModeStatusT:
        """
        "systemModeStatus": {"mode": "AutoWithEco", "isPermanent": true}
        "systemModeStatus": {'mode': 'AutoWithEco', 'isPermanent': false, 'timeUntil': '2024-12-21T15:55:00Z'}}
        """

        return self.status[SZ_SYSTEM_MODE_STATUS]

    @property
    def is_permanent(self) -> bool:
        return self.system_mode_status[SZ_IS_PERMANENT]

    @property
    def mode(self) -> SystemMode:
        return self.system_mode_status[SZ_MODE]

    @property
    def until(self) -> dt | None:  # aka timeUntil
        if (until := self.system_mode_status.get(SZ_TIME_UNTIL)) is None:
            return None
        return as_local_dtm(until, self.location.tzinfo)

    #

    @overload
    async def set_mode(
        self,
        system_mode: SystemMode | str,
        /,
        *,
        duration: None = None,
        period: None = None,
        until: dt | str | None = None,
    ) -> CommTask: ...

    @overload
    async def set_mode(
        self,
        system_mode: SystemMode | str,
        /,
        *,
        duration: td | None = None,
        period: None = None,
        until: None = None,
    ) -> CommTask: ...

    @overload
    async def set_mode(
        self,
        system_mode: SystemMode | str,
        /,
        *,
        duration: None = None,
        period: td | None = None,
        until: None = None,
    ) -> CommTask: ...

    async def set_mode(
        self,
        system_mode: SystemMode | str,
        /,
        *,
        duration: td | None = None,
        period: td | None = None,
        until: dt | str | None = None,
    ) -> CommTask:
        """Set the TCS to a mode, indefinitely, for a duration/period, or until a time.

        Will accept a SystemMode or a (snake_case) string for the 'system_mode'.

        Will accept a datetime object or an ISO 8601 string for the 'until' parameter,
        but it must be TZ-aware (not naive).

        A 'duration' (usu. of hours) ends that long from now. A 'period' (usu. of
        days) ends at that long after the start of the current day (in the location's
        local time), so a period of one day ends at the coming midnight.

        Which of the two (if either) is allowed depends upon the mode's timing_mode
        (see allowed_system_modes). Without any of the three, the mode is set
        indefinitely, if it can_be_permanent.

        A duration must be positive, and a period must end in the future. Either should
        be a multiple of the mode's timing_resolution, and not exceed its max_duration,
        but the request is sent anyway (the controller honours it). A period of less
        than one day is sent with a warning, as the controller extends it to midnight.
        An until is not checked against these, but must be in the future. Only one of
        the three may be given.

        Return the vendor's comm task, which can be awaited (see CommTask.wait()).
        """

        system_mode = self._validate_requested_mode(system_mode)

        time_until = self._validate_requested_timing(
            system_mode, until=until, duration=duration, period=period
        )

        return await self._put_mode(
            system_mode, permanent=time_until is None, time_until=time_until
        )

    def _validate_requested_mode(self, system_mode: SystemMode | str, /) -> SystemMode:
        """Return the mode (as a SystemMode), if it is allowed for this entity."""

        try:
            system_mode = SystemMode(system_mode)
        except ValueError as err:
            raise exc.InvalidSetModeError(
                f"{self}: Unknown system_mode: {system_mode}",
                reason=RequestErrorReason.MODE_UNKNOWN,
                mode=str(system_mode),
            ) from err

        if system_mode not in self.allowed_modes:
            raise exc.InvalidSetModeError(
                f"{self}: Unsupported system_mode: {system_mode}",
                reason=RequestErrorReason.MODE_UNSUPPORTED,
                mode=system_mode,
            )

        return system_mode

    async def _put_mode(
        self,
        system_mode: SystemMode,
        /,
        *,
        permanent: bool,
        time_until: dt | None = None,
    ) -> CommTask:
        """Set the TCS mode, and return the vendor's comm task.

        The params are as per the JSON (EvoSetSystemModeT), and are not validated here.
        """

        tcs_mode: EvoSetSystemModeT = {
            SZ_SYSTEM_MODE: system_mode,
            SZ_PERMANENT: permanent,
        }
        if time_until is not None:
            tcs_mode[SZ_TIME_UNTIL] = time_until

        return await CommTask.from_put(
            self._auth,
            URL_TCS_MODE.format(type=self._TCC_TYPE, id=self.id),
            json=tcs_mode,
        )

    @deprecated("ControlSystem.set_system_mode() is deprecated: use .set_mode()")
    async def set_system_mode(
        self,
        system_mode: SystemMode | str,
        /,
        *,
        duration: td | None = None,
        period: td | None = None,
    ) -> CommTask:
        """Set the TCS to a mode, either indefinitely, or for a duration/period.

        Deprecated: use set_mode(), which also takes these arguments.
        """

        system_mode = self._validate_requested_mode(system_mode)

        time_until = self._validate_requested_timing(
            system_mode, duration=duration, period=period
        )

        return await self._put_mode(
            system_mode, permanent=time_until is None, time_until=time_until
        )

    # most, but not all, TCC-compatible systems support these modes...

    async def reset(self) -> list[CommTask]:
        """Set the TCS to auto mode, and have its zones/DHW follow their schedules.

        If the TCS has 'AutoWithReset' mode, that is used (one PUT). It leaves a temporary
        override of the DHW in place: to cancel that too, use HotWater.reset().

        Otherwise, it is emulated (with one PUT for the TCS, and one for each zone/DHW),
        and any override of the DHW is cancelled. Return the vendor's comm tasks.
        """

        # some systems have "AutoWithReset" mode...
        if SystemMode.AUTO_WITH_RESET in self.allowed_modes:
            return [await self.set_mode(SystemMode.AUTO_WITH_RESET)]

        self._logger.debug(
            f"{self}: Emulating {SZ_SYSTEM_MODE}: {SystemMode.AUTO_WITH_RESET}..."
        )

        tasks = [await self.set_auto()]

        tasks.extend([await zone.reset() for zone in self.zones])
        if self.hotwater:
            tasks.append(await self.hotwater.reset())

        return tasks

    async def set_auto(self) -> CommTask:
        """Set the TCS to auto mode.

        Some systems use 'Heat' instead of 'Auto' for this mode.
        """

        if (
            SystemMode.AUTO in self.allowed_modes
            or SystemMode.HEAT not in self.allowed_modes
        ):
            return await self.set_mode(SystemMode.AUTO)

        # some systems have "Heat" mode instead of "Auto"...
        self._logger.debug(
            f"{self}: Emulating {SZ_SYSTEM_MODE}: {SystemMode.AUTO} as {SystemMode.HEAT}"
        )

        return await self.set_mode(SystemMode.HEAT)

    async def set_away(self, /, *, until: dt | str | None = None) -> CommTask:
        """Set the TCS to away mode (usu. for period of days).

        Some systems do not support this mode.
        """
        return await self.set_mode(SystemMode.AWAY, until=until)

    async def set_custom(self, /, *, until: dt | str | None = None) -> CommTask:
        """Set the TCS to custom mode (usu. for period of days).

        Some systems do not support this mode.
        """
        return await self.set_mode(SystemMode.CUSTOM, until=until)

    async def set_dayoff(self, /, *, until: dt | str | None = None) -> CommTask:
        """Set the TCS to day_off mode (usu. for period of days).

        Some systems do not support this mode.
        """
        return await self.set_mode(SystemMode.DAY_OFF, until=until)

    async def set_eco(self, /, *, until: dt | str | None = None) -> CommTask:
        """Set the TCS to economy mode (usu. for duration of hours).

        Some systems do not support this mode.
        """
        return await self.set_mode(SystemMode.AUTO_WITH_ECO, until=until)

    async def set_heatingoff(self) -> CommTask:
        """Set the TCS to heating_off mode.

        Some systems use 'Off' instead of 'HeatingOff' for this mode.
        """

        if (
            SystemMode.HEATING_OFF in self.allowed_modes
            or SystemMode.OFF not in self.allowed_modes
        ):
            return await self.set_mode(SystemMode.HEATING_OFF)

        # some systems have "Off" mode instead of "HeatingOff"...
        self._logger.debug(
            f"{self}: Emulating {SZ_SYSTEM_MODE}: {SystemMode.HEATING_OFF} as {SystemMode.OFF}"
        )

        return await self.set_mode(SystemMode.OFF)

    # these are convenience methods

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
        - an empty schedule (i.e. no days), as the vendor would reject it: this doesn't
          affect the result, as a zone may have no schedule

        A zone/DHW that has no schedule in the backup is left as it is, with a warning.

        The result is also False, with a warning, if:
        - a schedule is rejected by the vendor, or its comm task fails, or can't be
          followed: the others are still restored
        - a comm task has not ended after 2 minutes: the others are not attempted, as
          their tasks would be queued behind it
        - the latest status (it isn't fetched here) has the fault that the gateway or the
          controller has lost communications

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
                f"Invalid schedules: none match a zone/DHW of {self.id} by"
                f" {'name' if match_by_name else 'ID'}, consider matching by"
                f" {'ID' if match_by_name else 'name'}",
                reason=RequestErrorReason.SCHEDULE_UNMATCHED,
            )

        for label in unmatched:
            self._logger.warning(f"Ignoring schedule of {label}: it has no match")

        matched_ids = {child.id for child, _ in matched}
        children: list[HotWater | Zone] = [*self.zones, *filter(None, [self.hotwater])]

        for child in [c for c in children if c.id not in matched_ids]:
            self._logger.warning(f"No schedule for {child.id} ({child.name})")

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
            self._logger.info(
                f"Schedules: {num_restored} of {len(to_restore)} appear to have been"
                f" restored to {self.id} ({self.location.name})"
            )

        if num_restored and (faults := _comms_lost_faults(self)):
            self._logger.warning(
                f"The schedules restored to {self.id} ({self.location.name}) may be"
                f" lost, as it has lost communications: {', '.join(faults)}"
            )
            return False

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
