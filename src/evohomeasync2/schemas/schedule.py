"""Schemas for the vendor's TCC v2 API - for GET/PUT schedule of Zone/DHW.

These TypedDict & StrEnums serve as documentation of the vendor's API, even if they are
unused by this library. There are corresponding factory functions for the probatio
schemas, which can be used to validate/coerce the vendor's responses.

The vendor's convention for well-known strings:
- camelCase for JSON keys, URL params (e.g. "userId", "streetAddress", "period")
- PascalCase for JSON values that are enum strings (e.g. "TemporaryOverride", "Period")

Be lenient with what is received, but check what is sent against the config of its
zone/DHW:
- to get a schedule: the schema is fixed, and has no limits from the config, nor any
  check of its days (e.g. a zone may have no days: this has been seen)
- to set a schedule: the schema has the same shape, but must have each day of the week
  (see the enforce_days_of_week arg of the factories), plus the limits of that zone/DHW
  (see the *_capabilities args), which differ between systems; the casing of these args
  has to be as per the case arg

The TypedDicts are the same for both, as they can't have such limits. The schemas have
limits that must be met: any that merit only a warning have to be checked elsewhere.
"""

from __future__ import annotations

from math import isclose
from typing import TYPE_CHECKING, Any, Final, Literal, NotRequired, TypedDict, overload

import probatio as vol

from _evohome.helpers import Case, as_timedelta, camel_to_snake, noop

from .config import (
    _MAX_HEAT_SETPOINT_UPPER,
    _MIN_HEAT_SETPOINT_LOWER,
    TccDhwScheduleCapabilitiesResponseT,
    TccDhwStateCapabilitiesResponseT,
    TccZonScheduleCapabilitiesResponseT,
    TccZonSetpointCapabilitiesResponseT,
)
from .const import (
    S2_ALLOWED_STATES,
    S2_COOL_SETPOINT,
    S2_DAILY_SCHEDULES,
    S2_DAY_OF_WEEK,
    S2_DHW_STATE,
    S2_FAN_MODE,
    S2_HEAT_SETPOINT,
    S2_MAX_COOL_SETPOINT,
    S2_MAX_HEAT_SETPOINT,
    S2_MAX_SWITCHPOINTS_PER_DAY,
    S2_MIN_COOL_SETPOINT,
    S2_MIN_HEAT_SETPOINT,
    S2_MIN_SWITCHPOINTS_PER_DAY,
    S2_SETPOINT_VALUE_RESOLUTION,
    S2_SWITCHPOINTS,
    S2_TIME_OF_DAY,
    S2_TIMING_RESOLUTION,
    TccDayOfWeek,
    TccDhwState,
    TccFanMode,
)
from .helpers import factory_enum, factory_enum_or_str

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from _evohome.helpers import Validator
    from evohomeasync2.typedefs import (
        EvoDhwScheduleCapabilitiesT,
        EvoDhwScheduleResponseT,
        EvoDhwStateCapabilitiesT,
        EvoZonScheduleCapabilitiesT,
        EvoZonScheduleResponseT,
        EvoZonSetpointCapabilitiesT,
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

# checks of a schedule, most of them against the config of its zone/DHW
# - only for a schedule that is to be sent (what is received is not checked)
# - some are not used (yet), but they document what the vendor's config is for


# helper functions, schemas for schedule validation
#
def _cool_setpoint_range(  # WIP
    case_fnc: Callable[[str], str],
    setpoint_capabilities: Mapping[str, Any],
) -> vol.Range:
    """Factory for a check of a switchpoint's cool setpoint (e.g. 10.0-37.0).

    Only some zones have these limits (i.e. non-evohome): if not, any value is valid.
    """

    return vol.Range(
        min=setpoint_capabilities.get(case_fnc(S2_MIN_COOL_SETPOINT)),
        max=setpoint_capabilities.get(case_fnc(S2_MAX_COOL_SETPOINT)),
    )


def _days_of_week_checker(
    case_fnc: Callable[[str], str],
) -> Callable[[list[Mapping[str, object]]], list[Mapping[str, object]]]:
    """Factory for a check that a schedule has each day of the week exactly once.

    The vendor rejects a schedule with a missing/repeated day.
    """

    # each day is a Tcc*DayOfWeekT or an Evo*ScheduleDayOfWeekT, as per the case_fnc arg
    def check_days_of_week(
        daily_schedules: list[Mapping[str, object]],
    ) -> list[Mapping[str, object]]:
        """Check that the schedule has each day of the week exactly once.

        Return the schedule unchanged, or raise vol.Invalid.
        """

        names = sorted(str(day[case_fnc(S2_DAY_OF_WEEK)]) for day in daily_schedules)
        if names != sorted(case_fnc(day) for day in TccDayOfWeek):
            raise vol.Invalid(
                f"expected each day of the week exactly once, got {names}"
            )

        return daily_schedules

    return check_days_of_week


def _dhw_states(
    case_fnc: Callable[[str], str],
    state_capabilities: Mapping[str, Any],
) -> vol.In:
    """Factory for a check of a switchpoint's DHW state (e.g. On, Off)."""

    return vol.In(state_capabilities[case_fnc(S2_ALLOWED_STATES)])


def _fan_modes(  # WIP
    case_fnc: Callable[[str], str],
    allowed_fan_modes: Sequence[Mapping[str, Any]],
) -> vol.In:
    """Factory for a check of a switchpoint's fan mode (e.g. Auto, On; non-evohome)."""

    return vol.In([mode[case_fnc(S2_FAN_MODE)] for mode in allowed_fan_modes])


def _heat_setpoint_range(
    case_fnc: Callable[[str], str],
    setpoint_capabilities: Mapping[str, Any],
) -> vol.Range:
    """Factory for a check of a switchpoint's heat setpoint (e.g. 5.0-35.0)."""

    return vol.Range(
        min=setpoint_capabilities[case_fnc(S2_MIN_HEAT_SETPOINT)],
        max=setpoint_capabilities[case_fnc(S2_MAX_HEAT_SETPOINT)],
    )


def _heat_setpoint_resolution_checker(
    case_fnc: Callable[[str], str],
    schedule_capabilities: Mapping[str, Any],
) -> Callable[[float], float]:
    """Factory for a check that a heat_setpoint is a multiple of its resolution.

    For example, if the resolution is 0.1, valid setpoints would be 5.0, 5.1, 5.2, etc.
    """

    resolution = schedule_capabilities[case_fnc(S2_SETPOINT_VALUE_RESOLUTION)]

    def check_heat_setpoint_resolution(val: float) -> float:
        """Raise if the heat_setpoint is not a multiple of its resolution.

        Return the heat_setpoint unchanged, or raise vol.Invalid.
        """

        steps = val / resolution  # may be inexact, e.g. 20.1 / 0.1
        if not isclose(steps, round(steps), abs_tol=1e-6):
            raise vol.Invalid(f"expected a multiple of {resolution}, got {val}")

        return val

    return check_heat_setpoint_resolution


def _switchpoints_per_day(
    case_fnc: Callable[[str], str],
    schedule_capabilities: Mapping[str, Any],
) -> vol.Length:
    """Factory for a check of a day's number of switchpoints (e.g. 1-6, or 0-4)."""

    return vol.Length(
        min=schedule_capabilities[case_fnc(S2_MIN_SWITCHPOINTS_PER_DAY)],
        max=schedule_capabilities[case_fnc(S2_MAX_SWITCHPOINTS_PER_DAY)],
    )


def _time_of_day_resolution_checker(
    case_fnc: Callable[[str], str],
    schedule_capabilities: Mapping[str, Any],
) -> Callable[[str], str]:
    """Factory for a check that a time_of_day is a multiple of its resolution.

    For example, if the resolution is 00:10:00, valid times would be 00:00, 00:10,
    00:20, etc.
    """

    resolution = as_timedelta(schedule_capabilities[case_fnc(S2_TIMING_RESOLUTION)])

    def check_time_of_day_resolution(val: str) -> str:
        """Raise if the time_of_day is not a multiple of its resolution.

        Return the time_of_day unchanged, or raise vol.Invalid.
        """

        if as_timedelta(val) % resolution:
            raise vol.Invalid(f"expected a multiple of {resolution}, got {val}")

        return val

    return check_time_of_day_resolution


# domesticHotWater (DHW) schedule schema factories
#
def _factory_dhw_day_of_week(
    case: Case,
    *,
    schedule_capabilities: TccDhwScheduleCapabilitiesResponseT
    | EvoDhwScheduleCapabilitiesT
    | None = None,
    state_capabilities: TccDhwStateCapabilitiesResponseT
    | EvoDhwStateCapabilitiesT
    | None = None,
) -> vol.Schema:
    """Factory for a day of the DHW schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    dhw_state_ = (
        noop  # no limits
        if state_capabilities is None
        else _dhw_states(fnc, state_capabilities)
    )

    SCH_GET_SWITCHPOINT_DHW: Final = vol.Schema(
        {
            vol.Required(fnc(S2_DHW_STATE)): vol.All(
                factory_enum(case, TccDhwState), dhw_state_
            ),
            vol.Required(fnc(S2_TIME_OF_DAY)): vol.Datetime(format="%H:%M:00"),
        },
        extra=vol.PREVENT_EXTRA,
    )

    switchpoints_ = (
        vol.Length(min=0)  # no limits
        if schedule_capabilities is None
        else _switchpoints_per_day(fnc, schedule_capabilities)
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAY_OF_WEEK)): factory_enum(case, TccDayOfWeek),
            vol.Required(fnc(S2_SWITCHPOINTS)): vol.All(
                [SCH_GET_SWITCHPOINT_DHW], switchpoints_
            ),
        },
        extra=vol.PREVENT_EXTRA,
    )


@overload
def factory_dhw_schedule(
    case: Literal[Case.VENDOR] = ...,
    *,
    enforce_days_of_week: bool = ...,
    schedule_capabilities: TccDhwScheduleCapabilitiesResponseT | None = ...,
    state_capabilities: TccDhwStateCapabilitiesResponseT | None = ...,
) -> Validator[TccDhwDailySchedulesT]: ...


@overload
def factory_dhw_schedule(
    case: Literal[Case.PYTHONIC],
    *,
    enforce_days_of_week: bool = ...,
    schedule_capabilities: EvoDhwScheduleCapabilitiesT | None = ...,
    state_capabilities: EvoDhwStateCapabilitiesT | None = ...,
) -> Validator[EvoDhwScheduleResponseT]: ...


@overload
def factory_dhw_schedule(
    case: Case,
    *,
    enforce_days_of_week: bool = ...,
    # no schedule_capabilities, as its casing can't be checked against the case arg
    # no state_capabilities, as its casing can't be checked against the case arg
) -> Validator[TccDhwDailySchedulesT] | Validator[EvoDhwScheduleResponseT]: ...


def factory_dhw_schedule(
    case: Case = Case.VENDOR,
    *,
    enforce_days_of_week: bool = False,
    schedule_capabilities: TccDhwScheduleCapabilitiesResponseT
    | EvoDhwScheduleCapabilitiesT
    | None = None,
    state_capabilities: TccDhwStateCapabilitiesResponseT
    | EvoDhwStateCapabilitiesT
    | None = None,
) -> Validator[TccDhwDailySchedulesT] | Validator[EvoDhwScheduleResponseT]:
    """Factory for the DHW schedule schema.

    With enforce_days_of_week (if it is to be sent), must have each day of the week
    once.

    With its schedule_capabilities, each day must have a number of switchpoints that is
    valid for that DHW. Times that aren't a multiple of the timing_resolution are valid,
    as the vendor and the controller keep them.

    With its state_capabilities, each DHW state must be one of those that the DHW allows.
    """

    fnc = noop if case is Case.VENDOR else camel_to_snake

    SCH_DAY: Final = _factory_dhw_day_of_week(
        case,
        schedule_capabilities=schedule_capabilities,
        state_capabilities=state_capabilities,
    )

    daily_schedules_ = (
        _days_of_week_checker(fnc)
        if enforce_days_of_week
        else vol.Length(min=0)  # no limits
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAILY_SCHEDULES)): vol.All([SCH_DAY], daily_schedules_),
        },
        extra=vol.PREVENT_EXTRA,
    )


# temperatureZone (Zon) schedule schema factories
#
def _factory_zon_day_of_week(
    case: Case,
    *,
    schedule_capabilities: TccZonScheduleCapabilitiesResponseT
    | EvoZonScheduleCapabilitiesT
    | None = None,
    setpoint_capabilities: TccZonSetpointCapabilitiesResponseT
    | EvoZonSetpointCapabilitiesT
    | None = None,
) -> vol.Schema:
    """Factory for a day of the zone schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    heat_setpoint_ = (
        vol.Range(min=_MIN_HEAT_SETPOINT_LOWER, max=_MAX_HEAT_SETPOINT_UPPER)
        if setpoint_capabilities is None
        else _heat_setpoint_range(fnc, setpoint_capabilities)
    )

    SCH_GET_SWITCHPOINT_ZONE: Final = vol.Schema(
        {
            vol.Optional(fnc(S2_COOL_SETPOINT)): float,  # an extrapolation
            vol.Required(fnc(S2_HEAT_SETPOINT)): vol.All(float, heat_setpoint_),
            vol.Optional(fnc(S2_FAN_MODE)): factory_enum_or_str(case, TccFanMode),  # non-evohome
            vol.Required(fnc(S2_TIME_OF_DAY)): vol.Datetime(format="%H:%M:00"),
        },
        extra=vol.PREVENT_EXTRA,
    )  # fmt: skip

    switchpoints_ = (
        vol.Length(min=0)  # no limits
        if schedule_capabilities is None
        else _switchpoints_per_day(fnc, schedule_capabilities)
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAY_OF_WEEK)): factory_enum(case, TccDayOfWeek),
            vol.Required(fnc(S2_SWITCHPOINTS)): vol.All(
                [SCH_GET_SWITCHPOINT_ZONE], switchpoints_
            ),
        },
        extra=vol.PREVENT_EXTRA,
    )


@overload
def factory_zon_schedule(
    case: Literal[Case.VENDOR] = ...,
    *,
    enforce_days_of_week: bool = ...,
    schedule_capabilities: TccZonScheduleCapabilitiesResponseT | None = ...,
    setpoint_capabilities: TccZonSetpointCapabilitiesResponseT | None = ...,
) -> Validator[TccZonDailySchedulesT]: ...


@overload
def factory_zon_schedule(
    case: Literal[Case.PYTHONIC],
    *,
    enforce_days_of_week: bool = ...,
    schedule_capabilities: EvoZonScheduleCapabilitiesT | None = ...,
    setpoint_capabilities: EvoZonSetpointCapabilitiesT | None = ...,
) -> Validator[EvoZonScheduleResponseT]: ...


@overload
def factory_zon_schedule(
    case: Case,
    *,
    enforce_days_of_week: bool = ...,
    # no schedule_capabilities, as its casing can't be checked against the case arg
    # no setpoint_capabilities, as its casing can't be checked against the case arg
) -> Validator[TccZonDailySchedulesT] | Validator[EvoZonScheduleResponseT]: ...


def factory_zon_schedule(
    case: Case = Case.VENDOR,
    *,
    enforce_days_of_week: bool = False,
    schedule_capabilities: TccZonScheduleCapabilitiesResponseT
    | EvoZonScheduleCapabilitiesT
    | None = None,
    setpoint_capabilities: TccZonSetpointCapabilitiesResponseT
    | EvoZonSetpointCapabilitiesT
    | None = None,
) -> Validator[TccZonDailySchedulesT] | Validator[EvoZonScheduleResponseT]:
    """Factory for the zone schedule schema.

    With enforce_days_of_week (if it is to be sent), must have each day of the week
    once.

    With its schedule_capabilities, each day must have a number of switchpoints that is
    valid for that zone. Times that aren't a multiple of the timing_resolution are
    valid, as the vendor and the controller keep them.

    With its setpoint_capabilities, each heat setpoint must be within the min/max of
    that zone, rather than those of any zone.
    """

    fnc = noop if case is Case.VENDOR else camel_to_snake

    SCH_DAY: Final = _factory_zon_day_of_week(
        case,
        schedule_capabilities=schedule_capabilities,
        setpoint_capabilities=setpoint_capabilities,
    )

    daily_schedules_ = (
        _days_of_week_checker(fnc)
        if enforce_days_of_week
        else vol.Length(min=0)  # no limits
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAILY_SCHEDULES)): vol.All([SCH_DAY], daily_schedules_),
        },
        extra=vol.PREVENT_EXTRA,
    )


#
# Vendor-native schemas for schedule URLs

# GET /domesticHotWater/{dhw_id}/schedule
TCC_GET_DHW_SCHEDULE: Final[Validator[TccDhwDailySchedulesT]] = factory_dhw_schedule()

# PUT /domesticHotWater/{dhw_id}/schedule
TCC_PUT_DHW_SCHEDULE: Final[Validator[TccDhwDailySchedulesT]] = factory_dhw_schedule(
    enforce_days_of_week=True
)

# GET /temperatureZone/{zone_id}/schedule
TCC_GET_ZON_SCHEDULE: Final[Validator[TccZonDailySchedulesT]] = factory_zon_schedule()

# PUT /temperatureZone/{zone_id}/schedule
TCC_PUT_ZON_SCHEDULE: Final[Validator[TccZonDailySchedulesT]] = factory_zon_schedule(
    enforce_days_of_week=True
)
