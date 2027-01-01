"""Zones, heating and DHW (for the TCC v2 API)."""

from __future__ import annotations

import math
from datetime import UTC, datetime as dt, timedelta as td
from functools import cached_property
from typing import TYPE_CHECKING, Final, overload

from _evohome.helpers import Case, as_local_dtm, convert_dtms_to_local_aware

from . import exceptions as exc
from .comm_task import CommTask
from .const import (
    SZ_ACTIVE_FAULTS,
    SZ_ALLOWED_FAN_MODES,
    SZ_ALLOWED_SETPOINT_MODES,
    SZ_CAN_BE_PERMANENT,
    SZ_CAN_BE_TEMPORARY,
    SZ_FAN_MODE,
    SZ_HEAT_SETPOINT_VALUE,
    SZ_IS_AVAILABLE,
    SZ_MAX_DURATION,
    SZ_MAX_HEAT_SETPOINT,
    SZ_MIN_HEAT_SETPOINT,
    SZ_MODE,
    SZ_MODEL_TYPE,
    SZ_NAME,
    SZ_SCHEDULE_CAPABILITIES,
    SZ_SETPOINT_CAPABILITIES,
    SZ_SETPOINT_MODE,
    SZ_SETPOINT_STATUS,
    SZ_TARGET_HEAT_TEMPERATURE,
    SZ_TEMPERATURE,
    SZ_TEMPERATURE_STATUS,
    SZ_TIME_UNTIL,
    SZ_TIMING_MODE,
    SZ_TIMING_RESOLUTION,
    SZ_UNTIL,
    SZ_VACATION_HOLD_CAPABILITIES,
    SZ_ZONE_ID,
    SZ_ZONE_TYPE,
    URL_HEAT_SETPOINT,
    URL_STATUS,
    FanMode,
    TimingMode,
    ZoneMode,
    ZoneModelType,
    ZoneType,
)
from .entity_base import _PLEASE_REPORT, _TccModeMixin
from .exceptions import RequestErrorReason, ResponseErrorReason
from .schedules import _ScheduleBase
from .schemas.const import TccEntityType
from .schemas.schedule import factory_zon_schedule
from .schemas.status import factory_zon_status
from .typedefs import EvoZonScheduleDayOfWeekT, EvoZonStatusResponseT, EvoZonStatusT

if TYPE_CHECKING:
    import logging
    from collections.abc import Iterable

    from _evohome.helpers import Validator

    from . import ControlSystem
    from .auth import Auth
    from .entity_base import _AllowedModesT
    from .typedefs import (
        EvoDhwScheduleDayOfWeekT,
        EvoDhwStatusResponseT,
        EvoSetZoneHeatSetpointT,
        EvoTemperatureStatusT,
        EvoVacationHoldCapabilitiesT,
        EvoZonConfigResponseT,
        EvoZonConfigT,
        EvoZonScheduleCapabilitiesT,
        EvoZonScheduleResponseT,
        EvoZonSetpointCapabilitiesT,
        EvoZonSetpointStatusT,
    )


class _ZoneBase[
    StatusT: (EvoDhwStatusResponseT, EvoZonStatusResponseT),
    DayT: (EvoZonScheduleDayOfWeekT, EvoDhwScheduleDayOfWeekT),
](_TccModeMixin, _ScheduleBase[StatusT, DayT]):
    """Provide the base for temperatureZone / domesticHotWater Zones."""

    SCH_STATUS: Validator[StatusT]

    if TYPE_CHECKING:  # each subclass has its own (cached) property

        @property
        def allowed_modes(self) -> tuple[ZoneMode, ...]: ...

        @property
        def _allowed_modes_table(self) -> dict[ZoneMode, _AllowedModesT]: ...

    def __init__(self, entity_id: str, tcs: ControlSystem) -> None:
        super().__init__(entity_id)

        self.location = tcs.location
        self.tcs = tcs

    @cached_property
    def _auth(self) -> Auth:
        return self.location.client.auth

    @cached_property
    def _logger(self) -> logging.Logger:
        return self.location.client.logger

    # Config attrs...

    @staticmethod
    def _build_allowed_modes_table(
        allowed_modes: Iterable[ZoneMode],
        /,
        *,
        max_duration: str,
        timing_resolution: str,
        vacation_hold: EvoVacationHoldCapabilitiesT | None = None,
    ) -> dict[ZoneMode, _AllowedModesT]:
        """Return a table of the allowed modes, c.f. a TCS's _allowed_modes_table.

        A zone's/DHW's capabilities have a list of its allowed modes, and only one
        max_duration/timing_resolution (which is for its TemporaryOverride mode):
        "_allowed_modes_table": {
            "FollowSchedule":    {"mode": "FollowSchedule",    "can_be_permanent": true,  "can_be_temporary": false},
            "PermanentOverride": {"mode": "PermanentOverride", "can_be_permanent": true,  "can_be_temporary": false},
            "TemporaryOverride": {"mode": "TemporaryOverride", "can_be_permanent": false, "can_be_temporary": true, "timing_mode": "Duration", "max_duration": "1.00:00:00", "timing_resolution": "00:10:00"}
            "VacationHold":      {"mode": "VacationHold",      "can_be_permanent": true,  "can_be_temporary": true, "max_duration": "365.23:45:00", "timing_resolution": "00:15:00"}
        }

        VacationHold is seen only on non-evohome systems. It can be temporary only if the
        zone's vacation_hold_capabilities have a max_duration and timing_resolution
        (which are then in its entry). It takes an until, but not a duration, so it has
        no timing_mode (and its limits are not checked).
        """

        table: dict[ZoneMode, _AllowedModesT] = {}

        for mode in allowed_modes:
            # TODO: add min_duration (or min_period, for system_mode)
            if mode in (ZoneMode.FOLLOW_SCHEDULE, ZoneMode.PERMANENT_OVERRIDE):
                table[mode] = {
                    SZ_MODE: mode,
                    SZ_CAN_BE_PERMANENT: True,
                    SZ_CAN_BE_TEMPORARY: False,
                }

            elif mode is ZoneMode.TEMPORARY_OVERRIDE:
                table[mode] = {
                    SZ_MODE: mode,
                    SZ_CAN_BE_PERMANENT: False,
                    SZ_CAN_BE_TEMPORARY: True,
                    SZ_MAX_DURATION: max_duration,
                    SZ_TIMING_RESOLUTION: timing_resolution,
                    SZ_TIMING_MODE: TimingMode.DURATION,
                }

            elif mode is ZoneMode.VACATION_HOLD:
                table[mode] = {
                    SZ_MODE: mode,
                    SZ_CAN_BE_PERMANENT: True,
                    SZ_CAN_BE_TEMPORARY: False,
                }
                # its limits are all or none (with a min_duration)
                if vacation_hold is not None and SZ_MAX_DURATION in vacation_hold:
                    table[mode] |= {
                        SZ_CAN_BE_TEMPORARY: True,
                        SZ_MAX_DURATION: vacation_hold[SZ_MAX_DURATION],
                        SZ_TIMING_RESOLUTION: vacation_hold[SZ_TIMING_RESOLUTION],
                    }

        return table

    def _validate_requested_mode(self, mode: ZoneMode | str, /) -> ZoneMode:
        """Return the mode (as a ZoneMode), if it is allowed for this entity."""

        try:
            mode = ZoneMode(mode)
        except ValueError as err:
            raise exc.InvalidSetModeError(
                f"{self}: Unknown mode: {mode}",
                reason=RequestErrorReason.MODE_UNKNOWN,
                mode=str(mode),
            ) from err

        if mode not in self.allowed_modes:
            raise exc.InvalidSetModeError(
                f"{self}: Unsupported mode: {mode}",
                reason=RequestErrorReason.MODE_UNSUPPORTED,
                mode=mode,
            )

        return mode

    # Status (state) attrs & methods...

    async def _get_status(self, *, _update: bool = True) -> StatusT:
        """Get the latest state of this DHW/zone and optionally update its status attrs.

        This is a working vendor API endpoint, retained only for use by the test suite.
        For normal use, prefer Location.get_status as a single GET updates all descendants.
        """

        self._logger.warning(
            f"{self}: prefer Location.get_status() for more efficient status retrieval"
        )

        status: StatusT = await self._auth.get(
            URL_STATUS.format(type=self._TCC_TYPE, id=self.id),
            schema=self.SCH_STATUS,
        )

        status = convert_dtms_to_local_aware(status, self.location.tzinfo)

        if _update:
            self._update_status(status)
        return status

    def _update_status(self, status: StatusT) -> None:
        """Update the DHW/ZON's status."""

        self._update_faults(status[SZ_ACTIVE_FAULTS])
        self._status = status
        self._status_last_updated = dt.now(tz=UTC)

    @property
    def temperature_status(self) -> EvoTemperatureStatusT:
        """
        "temperatureStatus": {
            "temperature": 20.0,
            "isAvailable": true
        }
        """

        return self.status[SZ_TEMPERATURE_STATUS]

    @property  # a convenience attr
    def temperature(self) -> float | None:
        if not (status := self.temperature_status) or not status[SZ_IS_AVAILABLE]:
            return None

        assert SZ_TEMPERATURE in status  # mypy hint
        return status[SZ_TEMPERATURE]


class Zone(_ZoneBase[EvoZonStatusT, EvoZonScheduleDayOfWeekT]):
    """Instance of a TCS's heating Zone (temperatureZone)."""

    _TCC_TYPE = TccEntityType.ZON

    _SCH_GET_SCHEDULE: Validator[EvoZonScheduleResponseT] = factory_zon_schedule(
        Case.PYTHONIC
    )
    SCH_STATUS: Validator[EvoZonStatusResponseT] = factory_zon_status(Case.PYTHONIC)

    def __init__(self, tcs: ControlSystem, config: EvoZonConfigResponseT) -> None:
        super().__init__(config[SZ_ZONE_ID], tcs)

        self._config: Final = config

        if not self.model or self.model is ZoneModelType.UNKNOWN:
            raise exc.GhostZoneError(
                f"{self}: Invalid model type '{self.model}' (is it a ghost zone?)",
                reason=ResponseErrorReason.ZONE_MODEL_UNKNOWN,
            )
        if not self.type or self.type is ZoneType.UNKNOWN:
            raise exc.GhostZoneError(
                f"{self}: Invalid Zone type '{self.type}' (is it a ghost zone?)",
                reason=ResponseErrorReason.ZONE_TYPE_UNKNOWN,
            )

        if self.model not in ZoneModelType:
            self._logger.warning(
                "%s: Unexpected Zone model '%s' (YMMV)", self, self.model
            )
        if self.type not in ZoneType:
            self._logger.warning(
                "%s: Unexpected Zone type '%s' (YMMV)", self, self.type
            )

        # a schedule that is to be set must also be within the limits of this zone
        self._SCH_SET_SCHEDULE = factory_zon_schedule(
            Case.PYTHONIC,
            enforce_days_of_week=True,
            schedule_capabilities=self.schedule_capabilities,
            setpoint_capabilities=self.setpoint_capabilities,
        )
        self.SCH_SCHEDULE = self._SCH_SET_SCHEDULE

        # Ask for unknown fan modes to be reported, so they can be added to the enum
        for fan_mode in config.get(SZ_ALLOWED_FAN_MODES, []):
            if not isinstance(fan_mode[SZ_FAN_MODE], FanMode):
                self._logger.warning(
                    f"{self}: Fan mode '{fan_mode[SZ_FAN_MODE]}' {_PLEASE_REPORT}"
                )

    @property  # not strictly static, but library largely assumes so
    def config(self) -> EvoZonConfigT:
        """Return the latest config of the entity."""
        return self._config

    # Config attrs...

    @cached_property
    def model(self) -> ZoneModelType | str:
        return self._config[SZ_MODEL_TYPE]

    @property
    def name(self) -> str:
        if self._status is not None:
            return self._status[SZ_NAME]
        return self._config[SZ_NAME]

    @cached_property
    def type(self) -> ZoneType | str:
        return self._config[SZ_ZONE_TYPE]

    @cached_property
    def schedule_capabilities(self) -> EvoZonScheduleCapabilitiesT | None:
        """
        Return the schedule capabilities of the heating zone (never None for Evohome).

        This key may be absent for some FocusProWifi* systems.

        "scheduleCapabilities": {
            "maxSwitchpointsPerDay": 6,
            "minSwitchpointsPerDay": 1,
            "timingResolution": "00:10:00",
            "setpointValueResolution": 0.5
        }
        """

        return self._config.get(SZ_SCHEDULE_CAPABILITIES)

    @property
    def setpoint_capabilities(self) -> EvoZonSetpointCapabilitiesT:
        """
        "setpointCapabilities": {
            "maxHeatSetpoint": 35.0,
            "minHeatSetpoint": 5.0,
            "valueResolution": 0.5,
            "canControlHeat": true,
            "canControlCool": false,
            "allowedSetpointModes": ["PermanentOverride", "FollowSchedule", "TemporaryOverride"],
            "maxDuration": "1.00:00:00",
            "timingResolution": "00:10:00"
        }
        """

        return self._config[SZ_SETPOINT_CAPABILITIES]

    @cached_property
    def allowed_modes(self) -> tuple[ZoneMode, ...]:
        return tuple(self.setpoint_capabilities[SZ_ALLOWED_SETPOINT_MODES])

    @cached_property
    def _allowed_modes_table(self) -> dict[ZoneMode, _AllowedModesT]:
        """Return the allowed modes, keyed by mode (c.f. a TCS's)."""
        return self._build_allowed_modes_table(
            self.allowed_modes,
            max_duration=self.setpoint_capabilities[SZ_MAX_DURATION],
            timing_resolution=self.setpoint_capabilities[SZ_TIMING_RESOLUTION],
            vacation_hold=self.setpoint_capabilities.get(SZ_VACATION_HOLD_CAPABILITIES),
        )

    @property  # convenience attr
    def max_heat_setpoint(self) -> float:
        # consider: if not self.setpoint_capabilities[SZ_CAN_CONTROL_HEAT]: return None
        return self.setpoint_capabilities[SZ_MAX_HEAT_SETPOINT]

    @property  # convenience attr
    def min_heat_setpoint(self) -> float:
        # consider: if not self.setpoint_capabilities[SZ_CAN_CONTROL_HEAT]: return None
        return self.setpoint_capabilities[SZ_MIN_HEAT_SETPOINT]

    # Status (state) attrs & methods...

    @property
    def setpoint_status(self) -> EvoZonSetpointStatusT:
        """
        "setpointStatus": {
            "targetHeatTemperature": 17.0,
            "setpointMode": "FollowSchedule"
        }
        "setpointStatus": {
            "targetHeatTemperature": 20.5,
            "setpointMode": "TemporaryOverride",
            "until": "2023-11-30T22:10:00Z"
        }
        """

        return self.status[SZ_SETPOINT_STATUS]

    @property
    def mode(self) -> ZoneMode:
        return self.setpoint_status[SZ_SETPOINT_MODE]

    @property
    def target_heat_temperature(self) -> float:
        return self.setpoint_status[SZ_TARGET_HEAT_TEMPERATURE]

    @property
    def until(self) -> dt | None:
        if (until := self.setpoint_status.get(SZ_UNTIL)) is None:
            return None
        return as_local_dtm(until, self.location.tzinfo)

    # NOTE: no provision for cooling (not supported by this API)

    @overload
    async def set_mode(
        self,
        mode: ZoneMode | str,
        /,
        *,
        temperature: float | None = None,
        duration: None = None,
        until: dt | str | None = None,
    ) -> CommTask: ...

    @overload
    async def set_mode(
        self,
        mode: ZoneMode | str,
        /,
        *,
        temperature: float | None = None,
        until: None = None,
        duration: td | None = None,
    ) -> CommTask: ...

    async def set_mode(
        self,
        mode: ZoneMode | str,
        /,
        *,
        temperature: float | None = None,
        duration: td | None = None,
        until: dt | str | None = None,
    ) -> CommTask:
        """Set the Zone to a (heating) mode, indefinitely, for a duration, or until a time.

        Will accept a ZoneMode or a (snake_case) string for the 'mode'.

        A 'temperature' is required by the override modes, and is not allowed for
        FollowSchedule. It should be within the zone's min/max_heat_setpoint: if not,
        the request is sent anyway, with a warning (the controller will clamp it).

        Will accept a datetime object or an ISO 8601 string for the 'until' parameter,
        but it must be TZ-aware (not naive).

        A 'duration' ends that long from now. It must be positive, and should be a
        multiple of the zone's timing_resolution, and not exceed its max_duration (see
        setpoint_capabilities). If not, the request is sent anyway (the controller
        honours it). An until is not checked against these, but must be in the
        future.

        TemporaryOverride requires an until or a duration (only one of them may be
        given), and the other modes allow neither (except that VacationHold allows an
        until, if the zone has limits for it: see its vacation_hold_capabilities).

        Return the vendor's comm task, which can be awaited (see CommTask.wait()).
        """

        mode = self._validate_requested_mode(mode)
        temperature = self._validate_requested_temperature(mode, temperature)

        time_until = self._validate_requested_timing(
            mode, until=until, duration=duration
        )

        # TODO: self.setpoint_capabilities[SZ_CAN_CONTROL_HEAT]
        # TODO: self.setpoint_capabilities[SZ_VALUE_RESOLUTION]

        return await self._put_mode(
            mode, heat_setpoint_value=temperature, time_until=time_until
        )

    def _validate_requested_temperature(
        self, mode: ZoneMode, temperature: float | None, /
    ) -> float | None:
        """Return the temperature, if it is valid for the mode."""

        if temperature is None:
            if mode in (ZoneMode.PERMANENT_OVERRIDE, ZoneMode.TEMPORARY_OVERRIDE):
                raise exc.InvalidSetModeError(
                    f"{self}: For {mode}, temperature must not be None",
                    reason=RequestErrorReason.TEMPERATURE_REQUIRED,
                    mode=mode,
                )
            return None

        if mode is ZoneMode.FOLLOW_SCHEDULE:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, temperature must be None, not '{temperature}'",
                reason=RequestErrorReason.TEMPERATURE_NOT_ALLOWED,
                mode=mode,
            )

        # NaN/infinity is not a valid JSON number (nor can the controller clamp it)
        if not math.isfinite(temperature):
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, temperature must be a finite number, "
                f"not '{temperature}'",
                reason=RequestErrorReason.TEMPERATURE_INVALID,
                mode=mode,
            )

        # the vendor accepts (and stores) such a temperature, but the controller clamps it
        if not self.min_heat_setpoint <= temperature <= self.max_heat_setpoint:
            self._logger.warning(
                f"{self}: For {mode}, temperature should be from {self.min_heat_setpoint} "
                f"to {self.max_heat_setpoint}, not {temperature} (the controller will "
                "clamp it)"
            )

        return temperature

    async def _put_mode(
        self,
        setpoint_mode: ZoneMode,
        /,
        *,
        heat_setpoint_value: float | None = None,
        time_until: dt | None = None,
    ) -> CommTask:
        """Set the Zone mode, and return the vendor's comm task.

        Heating only; cooling is not exposed by the API. The params are as per the
        JSON (EvoSetZoneHeatSetpointT), and are not validated here.
        """

        zon_mode: EvoSetZoneHeatSetpointT = {SZ_SETPOINT_MODE: setpoint_mode}
        if heat_setpoint_value is not None:
            zon_mode[SZ_HEAT_SETPOINT_VALUE] = heat_setpoint_value
        if time_until is not None:
            zon_mode[SZ_TIME_UNTIL] = time_until

        return await CommTask.from_put(
            self._auth,
            URL_HEAT_SETPOINT.format(type=self._TCC_TYPE, id=self.id),
            json=zon_mode,
        )

    async def reset(self) -> CommTask:
        """Cancel any override and allow the Zone to follow its schedule."""
        return await self.set_mode(ZoneMode.FOLLOW_SCHEDULE)

    async def set_temperature(
        self,
        temperature: float,
        /,
        *,
        until: dt | str | None = None,
    ) -> CommTask:
        """Set the temperature of the zone (no provision for cooling)."""

        mode = (
            ZoneMode.PERMANENT_OVERRIDE
            if until is None
            else ZoneMode.TEMPORARY_OVERRIDE
        )
        return await self.set_mode(mode, temperature=temperature, until=until)
