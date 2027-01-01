"""Temperature control systems (for the TCC v2 API)."""

from __future__ import annotations

from datetime import UTC, datetime as dt
from functools import cached_property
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
    SZ_IS_PERMANENT,
    SZ_MODE,
    SZ_MODEL_TYPE,
    SZ_NAME,
    SZ_PERMANENT,
    SZ_SYSTEM_ID,
    SZ_SYSTEM_MODE,
    SZ_SYSTEM_MODE_STATUS,
    SZ_TIME_UNTIL,
    SZ_ZONE_ID,
    SZ_ZONES,
    URL_TCS_MODE,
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
    from datetime import timedelta as td

    from _evohome.helpers import Validator

    from . import Gateway, Location
    from .auth import Auth
    from .typedefs import (
        EvoAllowedSystemModesT,
        EvoDhwScheduleDayOfWeekT,
        EvoDhwScheduleResponseT,
        EvoSetSystemModeT,
        EvoSystemModeStatusT,
        EvoTcsConfigResponseT,
        EvoTcsConfigT,
        EvoTcsSchedulesT,
        EvoTcsStatusResponseT,
        EvoZonScheduleDayOfWeekT,
        EvoZonScheduleResponseT,
    )


# a zone with either of these is a ghost zone, and is ignored (with a warning)
_GHOST_ZONE_REASONS: Final = (
    ResponseErrorReason.ZONE_MODEL_UNKNOWN,
    ResponseErrorReason.ZONE_TYPE_UNKNOWN,
)


def _validate(schedules: object, /, *, match_by_name: bool) -> EvoTcsSchedulesT:
    """Return a backup of a TCS's schedules, if its format is valid.

    The days of each schedule are not checked here, but by its zone/DHW, as the limits
    are in the config of that.

    Raise an InvalidSetScheduleError if it is malformed, or if any schedule lacks what
    it is to be matched by: its id, or (for a zone) its name.
    """

    try:
        result = SCH_SCHEDULES_WRAPPER(schedules)
    except vol.Invalid as err:
        raise exc.InvalidSetScheduleError(f"Invalid schedules: {err}") from err

    key = SZ_NAME if match_by_name else SZ_ZONE_ID
    missing = [f"zones[{i}]" for i, z in enumerate(result[SZ_ZONES]) if key not in z]

    dhw = result.get(SZ_DHW)
    if not match_by_name and dhw is not None and SZ_DHW_ID not in dhw:
        missing.append(SZ_DHW)

    if missing:
        raise exc.InvalidSetScheduleError(
            f"Invalid schedules: {', '.join(missing)} must each have"
            f" {'a name' if match_by_name else 'an id'}, to be matched by"
        )

    return result


def _skip_empty(
    schedules: EvoTcsSchedulesT, /, *, logger: logging.Logger
) -> EvoTcsSchedulesT:
    """Return a backup of a TCS's schedules, without any that are empty (i.e. no days).

    A zone may have no schedule, and so an empty one in a backup, but the vendor would
    reject it.
    """

    result: EvoTcsSchedulesT = {SZ_ZONES: []}

    for sch in schedules[SZ_ZONES]:
        if sch[SZ_DAILY_SCHEDULES]:
            result[SZ_ZONES].append(sch)
        else:
            logger.warning(
                f"Ignoring schedule of {sch.get(SZ_ZONE_ID)} ({sch.get(SZ_NAME)})"
                ": it is empty"
            )

    if (dhw_sch := schedules.get(SZ_DHW)) is not None:
        if dhw_sch[SZ_DAILY_SCHEDULES]:
            result[SZ_DHW] = dhw_sch
        else:
            logger.warning(
                f"Ignoring schedule of DHW {dhw_sch.get(SZ_DHW_ID)}: it is empty"
            )

    return result


def _validate_child[T](
    child: HotWater | Zone, validate: Validator[T], days: object
) -> T:
    """Return the schedule of a zone/DHW, coerced, as validated by its own schema.

    Raise an InvalidSetScheduleError if it is malformed.
    """

    try:
        return validate({SZ_DAILY_SCHEDULES: days})
    except vol.Invalid as err:
        raise exc.InvalidSetScheduleError(
            f"Invalid schedule for {child.id} ({child.name}): {err}"
        ) from err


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

    async def get_schedules(self) -> EvoTcsSchedulesT:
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

    async def set_schedules(
        self,
        schedules: EvoTcsSchedulesT,
        *,
        match_by_name: bool | None = None,
    ) -> bool:
        """Restore schedules to the TCS and return True if all of them were restored.

        The default is to match a schedule to its zone/DHW by id (names are ignored).
        With match_by_name, a zone is matched by name (ids are ignored), and the DHW
        needs no matching (a TCS has 0-1 DHW).

        A schedule that has no match is skipped, and a zone/DHW that has no schedule is
        left as it is (each with a warning). An empty schedule (i.e. no days) is treated
        as no schedule, as the vendor would reject it: it doesn't make the result False.

        If the backup is malformed, or any schedule is invalid for its zone/DHW, will
        raise an InvalidSetScheduleError before any are restored. A schedule that has no
        match isn't checked.
        """

        schedules = _validate(schedules, match_by_name=bool(match_by_name))
        schedules = _skip_empty(schedules, logger=self._logger)

        self._logger.info(
            f"Schedules: Restoring (matched by {'name' if match_by_name else 'id'})"
            f" to {self.id} ({self.location.name})"
        )

        success = True

        # check them all first, so that an invalid schedule can't cause a partial restore
        zon_schs: list[tuple[Zone, EvoZonScheduleResponseT]] = []
        dhw_schs: list[tuple[HotWater, EvoDhwScheduleResponseT]] = []  # 0-1 of these

        for sch in schedules[SZ_ZONES]:
            zone = (
                self.zone_by_name.get(sch[SZ_NAME])
                if match_by_name
                else self.zone_by_id.get(sch[SZ_ZONE_ID])
            )

            if zone is None:
                self._logger.warning(
                    f"Ignoring schedule of {sch.get(SZ_ZONE_ID)} ({sch.get(SZ_NAME)})"
                    f": unknown {'name' if match_by_name else 'id'}, consider matching"
                    f" by {'id' if match_by_name else 'name'}"
                )
                success = False
                continue

            zon_sch = _validate_child(zone, zone.SCH_SCHEDULE, sch[SZ_DAILY_SCHEDULES])
            zon_schs.append((zone, zon_sch))

        if (dhw_sch := schedules.get(SZ_DHW)) is not None:
            dhw = self.hotwater

            if dhw is None or not (match_by_name or dhw_sch[SZ_DHW_ID] == dhw.id):
                self._logger.warning(
                    f"Ignoring schedule of DHW {dhw_sch.get(SZ_DHW_ID)}"
                    f": {'this TCS has no DHW' if dhw is None else 'unknown id'}"
                )
                success = False
            else:
                valid_sch = _validate_child(
                    dhw, dhw.SCH_SCHEDULE, dhw_sch[SZ_DAILY_SCHEDULES]
                )
                dhw_schs.append((dhw, valid_sch))

        restored: set[str] = set()

        for zone, zon_sch in zon_schs:
            await zone.set_schedule(zon_sch[SZ_DAILY_SCHEDULES])
            restored.add(zone.id)

        for dhw, valid_sch in dhw_schs:
            await dhw.set_schedule(valid_sch[SZ_DAILY_SCHEDULES])
            restored.add(dhw.id)

        children: list[HotWater | Zone] = [*self.zones]
        if self.hotwater:
            children.append(self.hotwater)

        for child in children:
            if child.id not in restored:
                self._logger.warning(
                    f"No schedule restored to {child.id} ({child.name})"
                )

        return success
