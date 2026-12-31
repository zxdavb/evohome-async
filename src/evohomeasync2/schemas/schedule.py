"""Schemas for the vendor's TCC v2 API - for GET/PUT schedule of Zone/DHW.

These TypedDict & StrEnums serve as documentation of the vendor's API, even if they are
unused by this library. There are corresponding factory functions for the probatio
schemas, which can be used to validate/coerce the vendor's responses.

The vendor's convention for well-known strings:
- camelCase for JSON keys, URL params (e.g. "userId", "streetAddress", "period")
- PascalCase for JSON values that are enum strings (e.g. "TemporaryOverride", "Period")

Be lenient with what is received, but check what is sent against the config of its
zone/DHW:
- to get a schedule: the schema is fixed, and has no limits from the config
- to set a schedule: the schema has the same shape, plus the limits of that zone/DHW
  (see the schedule_capabilities arg of the factories), which differ between systems

The TypedDicts are the same for both, as they can't have such limits. The schemas have
limits that must be met: any that merit only a warning have to be checked elsewhere.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal, NotRequired, TypedDict, overload

import probatio as vol

from _evohome.helpers import Case, camel_to_snake, noop
from evohomeasync2.const import SZ_MAX_SWITCHPOINTS_PER_DAY, SZ_MIN_SWITCHPOINTS_PER_DAY

from .config import _MAX_HEAT_SETPOINT_UPPER, _MIN_HEAT_SETPOINT_LOWER
from .const import (
    S2_COOL_SETPOINT,
    S2_DAILY_SCHEDULES,
    S2_DAY_OF_WEEK,
    S2_DHW,
    S2_DHW_ID,
    S2_DHW_STATE,
    S2_FAN_MODE,
    S2_HEAT_SETPOINT,
    S2_NAME,
    S2_SWITCHPOINTS,
    S2_TIME_OF_DAY,
    S2_ZONE_ID,
    S2_ZONES,
    TccDayOfWeek,
    TccDhwState,
    TccFanMode,
)
from .helpers import factory_enum, factory_enum_or_str

if TYPE_CHECKING:
    from collections.abc import Callable

    from _evohome.helpers import Validator
    from evohomeasync2.typedefs import (
        EvoDhwScheduleCapabilitiesT,
        EvoDhwScheduleResponseT,
        EvoTcsSchedulesT,
        EvoZonScheduleCapabilitiesT,
        EvoZonScheduleResponseT,
    )


class TccDhwSwitchpointT(TypedDict):
    dhwState: TccDhwState  # "Off" | "On"
    timeOfDay: str  # "HH:MM:00"


class TccDhwDayOfWeekT(TypedDict):
    dayOfWeek: TccDayOfWeek  # "Monday" … "Sunday"
    switchpoints: list[TccDhwSwitchpointT]


#
# Vendor-native typed dicts for schedule URLs
# - this is the 'truth', as understood, for this undocumented API


# GET /domesticHotWater/{dhw_id}/schedule
class TccDhwDailySchedulesT(TypedDict):
    dailySchedules: list[TccDhwDayOfWeekT]


class TccZonSwitchpointT(TypedDict):
    coolSetpoint: NotRequired[float]  # not confirmed; included defensively
    heatSetpoint: float
    fanMode: NotRequired[TccFanMode | str]  # non-evohome; enum may be incomplete
    timeOfDay: str  # "HH:MM:00"


class TccZonDayOfWeekT(TypedDict):
    dayOfWeek: TccDayOfWeek  # "Monday" … "Sunday"
    switchpoints: list[TccZonSwitchpointT]


# GET /temperatureZone/{zone_id}/schedule
class TccZonDailySchedulesT(TypedDict):
    dailySchedules: list[TccZonDayOfWeekT]


#
# Vendor-native schema factories for schedule URLs
# - used to validate / coerce data at runtime


# domesticHotWater (DHW) schedule schema factories
def _factory_dhw_day_of_week(
    case: Case, schedule_capabilities: EvoDhwScheduleCapabilitiesT | None = None
) -> vol.Schema:
    """Factory for a day of the DHW schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    SCH_GET_SWITCHPOINT_DHW: Final = vol.Schema(
        {
            vol.Required(fnc(S2_DHW_STATE)): factory_enum(case, TccDhwState),
            vol.Required(fnc(S2_TIME_OF_DAY)): vol.Datetime(format="%H:%M:00"),
        },
        extra=vol.PREVENT_EXTRA,
    )

    switchpoints = (
        [SCH_GET_SWITCHPOINT_DHW]
        if schedule_capabilities is None
        else vol.All(
            [SCH_GET_SWITCHPOINT_DHW],
            _factory_switchpoints_per_day(schedule_capabilities),
        )
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAY_OF_WEEK)): factory_enum(case, TccDayOfWeek),
            vol.Required(fnc(S2_SWITCHPOINTS)): switchpoints,
        },
        extra=vol.PREVENT_EXTRA,
    )


@overload
def factory_dhw_schedule(
    case: Literal[Case.VENDOR] = ...,
    schedule_capabilities: EvoDhwScheduleCapabilitiesT | None = ...,
) -> Validator[TccDhwDailySchedulesT]: ...


@overload
def factory_dhw_schedule(
    case: Literal[Case.PYTHONIC],
    schedule_capabilities: EvoDhwScheduleCapabilitiesT | None = ...,
) -> Validator[EvoDhwScheduleResponseT]: ...


@overload
def factory_dhw_schedule(
    case: Case, schedule_capabilities: EvoDhwScheduleCapabilitiesT | None = ...
) -> Validator[TccDhwDailySchedulesT] | Validator[EvoDhwScheduleResponseT]: ...


def factory_dhw_schedule(
    case: Case = Case.VENDOR,
    schedule_capabilities: EvoDhwScheduleCapabilitiesT | None = None,
) -> Validator[TccDhwDailySchedulesT] | Validator[EvoDhwScheduleResponseT]:
    """Factory for the DHW schedule schema.

    With its schedule_capabilities, the schema is that of a schedule that can be sent to
    that DHW: it must also have no days, or all of them, and each day must have a valid
    number of switchpoints. Times that aren't a multiple of the timing_resolution are
    valid, as the vendor and the controller keep them.
    """

    fnc = noop if case is Case.VENDOR else camel_to_snake

    days = (
        [_factory_dhw_day_of_week(case)]
        if schedule_capabilities is None
        else vol.All(
            [_factory_dhw_day_of_week(case, schedule_capabilities)],
            _factory_no_days_or_all(case),
        )
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAILY_SCHEDULES)): days,
        },
        extra=vol.PREVENT_EXTRA,
    )


# temperatureZone (Zon) schedule schema factories
def _factory_zon_day_of_week(
    case: Case, schedule_capabilities: EvoZonScheduleCapabilitiesT | None = None
) -> vol.Schema:
    """Factory for a day of the zone schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    SCH_GET_SWITCHPOINT_ZONE: Final = vol.Schema(
        {
            vol.Optional(fnc(S2_COOL_SETPOINT)): float,  # an extrapolation
            vol.Required(fnc(S2_HEAT_SETPOINT)): vol.All(
                float,
                vol.Range(min=_MIN_HEAT_SETPOINT_LOWER, max=_MAX_HEAT_SETPOINT_UPPER),
            ),
            vol.Optional(fnc(S2_FAN_MODE)): factory_enum_or_str(case, TccFanMode),  # non-evohome
            vol.Required(fnc(S2_TIME_OF_DAY)): vol.Datetime(format="%H:%M:00"),
        },
        extra=vol.PREVENT_EXTRA,
    )  # fmt: skip

    switchpoints = (
        [SCH_GET_SWITCHPOINT_ZONE]
        if schedule_capabilities is None
        else vol.All(
            [SCH_GET_SWITCHPOINT_ZONE],
            _factory_switchpoints_per_day(schedule_capabilities),
        )
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAY_OF_WEEK)): factory_enum(case, TccDayOfWeek),
            vol.Required(fnc(S2_SWITCHPOINTS)): switchpoints,
        },
        extra=vol.PREVENT_EXTRA,
    )


@overload
def factory_zon_schedule(
    case: Literal[Case.VENDOR] = ...,
    schedule_capabilities: EvoZonScheduleCapabilitiesT | None = ...,
) -> Validator[TccZonDailySchedulesT]: ...


@overload
def factory_zon_schedule(
    case: Literal[Case.PYTHONIC],
    schedule_capabilities: EvoZonScheduleCapabilitiesT | None = ...,
) -> Validator[EvoZonScheduleResponseT]: ...


@overload
def factory_zon_schedule(
    case: Case, schedule_capabilities: EvoZonScheduleCapabilitiesT | None = ...
) -> Validator[TccZonDailySchedulesT] | Validator[EvoZonScheduleResponseT]: ...


def factory_zon_schedule(
    case: Case = Case.VENDOR,
    schedule_capabilities: EvoZonScheduleCapabilitiesT | None = None,
) -> Validator[TccZonDailySchedulesT] | Validator[EvoZonScheduleResponseT]:
    """Factory for the zone schedule schema.

    With its schedule_capabilities, the schema is that of a schedule that can be sent to
    that zone: it must also have no days, or all of them, and each day must have a valid
    number of switchpoints. Times that aren't a multiple of the timing_resolution are
    valid, as the vendor and the controller keep them.
    """

    fnc = noop if case is Case.VENDOR else camel_to_snake

    days = (
        [_factory_zon_day_of_week(case)]
        if schedule_capabilities is None
        else vol.All(
            [_factory_zon_day_of_week(case, schedule_capabilities)],
            _factory_no_days_or_all(case),
        )
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAILY_SCHEDULES)): days,
        },
        extra=vol.PREVENT_EXTRA,
    )


#
# Vendor-native schemas for schedule URLs

# GET /domesticHotWater/{dhw_id}/schedule
TCC_GET_DHW_SCHEDULE: Final[Validator[TccDhwDailySchedulesT]] = factory_dhw_schedule()
TCC_PUT_DHW_SCHEDULE: Final = TCC_GET_DHW_SCHEDULE

# GET /temperatureZone/{zone_id}/schedule
TCC_GET_ZON_SCHEDULE: Final[Validator[TccZonDailySchedulesT]] = factory_zon_schedule()
TCC_PUT_ZON_SCHEDULE: Final = TCC_GET_ZON_SCHEDULE


#
# This library's own format for a backup of a TCS's schedules (is not the vendor's)


# These two are only for a schedule that is to be sent (what is received is not checked)
def _factory_no_days_or_all(
    case: Case,
) -> Callable[[list[dict[str, object]]], list[dict[str, object]]]:
    """Factory for a check that a schedule is empty, or has each day of the week once.

    Some (older) systems have empty schedules, so whether one can be restored is left to
    the vendor (evohome rejects them). It rejects a schedule with only some of its days.
    """

    fnc = noop if case is Case.VENDOR else camel_to_snake

    def no_days_or_all(days: list[dict[str, object]]) -> list[dict[str, object]]:
        names = sorted(str(d[fnc(S2_DAY_OF_WEEK)]) for d in days)
        if names and names != sorted(fnc(d) for d in TccDayOfWeek):
            raise vol.Invalid("expected no days, or each day of the week once")
        return days

    return no_days_or_all


def _factory_switchpoints_per_day(
    schedule_capabilities: EvoDhwScheduleCapabilitiesT | EvoZonScheduleCapabilitiesT,
) -> vol.Length:
    """Factory for a check of a day's number of switchpoints (e.g. 1-6, or 0-4)."""

    return vol.Length(
        min=schedule_capabilities[SZ_MIN_SWITCHPOINTS_PER_DAY],
        max=schedule_capabilities[SZ_MAX_SWITCHPOINTS_PER_DAY],
    )


def factory_tcs_schedules() -> Validator[EvoTcsSchedulesT]:
    """Factory for the schema of a backup of a TCS's schedules.

    Has only the pythonic casing, as it is not a schema of the vendor's. A zone must
    have an id or a name, but which of them is needed depends upon how the backup is to
    be matched, so that is not checked here. Nor is the lack of a DHW's id, as it is
    needed only if matching by id (a TCS has 0-1 DHW).
    """

    case, fnc = Case.PYTHONIC, camel_to_snake

    SCH_ZONE: Final = vol.Schema(
        {
            # at least one of these is required, see SCH_ZONE_ID_OR_NAME
            vol.Optional(fnc(S2_ZONE_ID)): str,
            vol.Optional(fnc(S2_NAME)): str,
            vol.Required(fnc(S2_DAILY_SCHEDULES)): vol.All(
                [_factory_zon_day_of_week(case)], _factory_no_days_or_all(case)
            ),
        },
        extra=vol.PREVENT_EXTRA,
    )

    SCH_ZONE_ID_OR_NAME: Final = vol.All(
        SCH_ZONE, vol.AtLeastOne(fnc(S2_ZONE_ID), fnc(S2_NAME))
    )

    SCH_DHW: Final = vol.Schema(
        {
            vol.Optional(fnc(S2_DHW_ID)): str,
            vol.Required(fnc(S2_DAILY_SCHEDULES)): vol.All(
                [_factory_dhw_day_of_week(case)], _factory_no_days_or_all(case)
            ),
        },
        extra=vol.PREVENT_EXTRA,
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_ZONES)): [SCH_ZONE_ID_OR_NAME],
            vol.Optional(fnc(S2_DHW)): SCH_DHW,
        },
        extra=vol.PREVENT_EXTRA,
    )
