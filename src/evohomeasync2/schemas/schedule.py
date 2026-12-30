"""Schemas for the vendor's TCC v2 API - for GET/PUT schedule of Zone/DHW.

These TypedDict & StrEnums serve as documentation of the vendor's API, even if they are
unused by this library. There are corresponding factory functions for the probatio
schemas, which can be used to validate/coerce the vendor's responses.

The vendor's convention for well-known strings:
- camelCase for JSON keys, URL params (e.g. "userId", "streetAddress", "period")
- PascalCase for JSON values that are enum strings (e.g. "TemporaryOverride", "Period")
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal, NotRequired, TypedDict, overload

import probatio as vol

from _evohome.helpers import Case, camel_to_snake, noop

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
    from _evohome.helpers import Validator
    from evohomeasync2.typedefs import EvoDhwScheduleResponseT, EvoTcsSchedulesT, EvoZonScheduleResponseT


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
    fanMode: NotRequired[TccFanMode | str]  # non-evohome; enum may be incomplete, so allow str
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
def _factory_dhw_day_of_week(case: Case) -> vol.Schema:
    """Factory for a day of the DHW schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    SCH_GET_SWITCHPOINT_DHW: Final = vol.Schema(
        {
            vol.Required(fnc(S2_DHW_STATE)): factory_enum(case, TccDhwState),
            vol.Required(fnc(S2_TIME_OF_DAY)): vol.Datetime(format="%H:%M:00"),
        },
        extra=vol.PREVENT_EXTRA,
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAY_OF_WEEK)): factory_enum(case, TccDayOfWeek),
            vol.Required(fnc(S2_SWITCHPOINTS)): [SCH_GET_SWITCHPOINT_DHW],
        },
        extra=vol.PREVENT_EXTRA,
    )


@overload
def factory_dhw_schedule(case: Literal[Case.VENDOR] = ...) -> Validator[TccDhwDailySchedulesT]: ...


@overload
def factory_dhw_schedule(case: Literal[Case.PYTHONIC]) -> Validator[EvoDhwScheduleResponseT]: ...


@overload
def factory_dhw_schedule(case: Case) -> Validator[TccDhwDailySchedulesT] | Validator[EvoDhwScheduleResponseT]: ...


def factory_dhw_schedule(
    case: Case = Case.VENDOR,
) -> Validator[TccDhwDailySchedulesT] | Validator[EvoDhwScheduleResponseT]:
    """Factory for the DHW schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAILY_SCHEDULES)): [_factory_dhw_day_of_week(case)],
        },
        extra=vol.PREVENT_EXTRA,
    )


# temperatureZone (Zon) schedule schema factories
def _factory_zon_day_of_week(case: Case) -> vol.Schema:
    """Factory for a day of the zone schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    SCH_GET_SWITCHPOINT_ZONE: Final = vol.Schema(
        {
            vol.Optional(fnc(S2_COOL_SETPOINT)): float,  # an extrapolation
            vol.Required(fnc(S2_HEAT_SETPOINT)): vol.All(
                float, vol.Range(min=_MIN_HEAT_SETPOINT_LOWER, max=_MAX_HEAT_SETPOINT_UPPER)
            ),
            vol.Optional(fnc(S2_FAN_MODE)): factory_enum_or_str(case, TccFanMode),  # non-evohome
            vol.Required(fnc(S2_TIME_OF_DAY)): vol.Datetime(format="%H:%M:00"),
        },
        extra=vol.PREVENT_EXTRA,
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAY_OF_WEEK)): factory_enum(case, TccDayOfWeek),
            vol.Required(fnc(S2_SWITCHPOINTS)): [SCH_GET_SWITCHPOINT_ZONE],
        },
        extra=vol.PREVENT_EXTRA,
    )


@overload
def factory_zon_schedule(case: Literal[Case.VENDOR] = ...) -> Validator[TccZonDailySchedulesT]: ...


@overload
def factory_zon_schedule(case: Literal[Case.PYTHONIC]) -> Validator[EvoZonScheduleResponseT]: ...


@overload
def factory_zon_schedule(case: Case) -> Validator[TccZonDailySchedulesT] | Validator[EvoZonScheduleResponseT]: ...


def factory_zon_schedule(
    case: Case = Case.VENDOR,
) -> Validator[TccZonDailySchedulesT] | Validator[EvoZonScheduleResponseT]:
    """Factory for the zone schedule schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    return vol.Schema(
        {
            vol.Required(fnc(S2_DAILY_SCHEDULES)): [_factory_zon_day_of_week(case)],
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


def _no_days_or_all(days: list[dict[str, object]]) -> list[dict[str, object]]:
    """Check a schedule is empty, or has each day of the week once.

    Some (older) systems have empty schedules, so whether one can be restored is left to
    the vendor (evohome rejects them). It rejects a schedule with only some of its days.
    """

    names = sorted(str(d[camel_to_snake(S2_DAY_OF_WEEK)]) for d in days)
    if names and names != sorted(camel_to_snake(d) for d in TccDayOfWeek):
        raise vol.Invalid("expected no days, or each day of the week once")
    return days


def _id_or_name(zone: dict[str, object]) -> dict[str, object]:
    """Check a zone has an id or a name (or both), else it could never be matched."""

    keys = (camel_to_snake(S2_ZONE_ID), camel_to_snake(S2_NAME))
    if not any(k in zone for k in keys):
        raise vol.Invalid(f"expected at least one of: {', '.join(keys)}")
    return zone


def factory_tcs_schedules() -> Validator[EvoTcsSchedulesT]:
    """Factory for the schema of a backup of a TCS's schedules.

    Has only the pythonic casing, as it is not a schema of the vendor's. A zone must have
    an id or a name, but which of them is needed depends upon how the backup is to be
    matched, so that is not checked here. Nor is the lack of a DHW's id, as it is needed
    only if matching by id (a TCS has 0-1 DHW).
    """

    case, fnc = Case.PYTHONIC, camel_to_snake

    SCH_ZONE: Final = vol.Schema(
        {
            vol.Optional(fnc(S2_ZONE_ID)): str,
            vol.Optional(fnc(S2_NAME)): str,
            vol.Required(fnc(S2_DAILY_SCHEDULES)): vol.All([_factory_zon_day_of_week(case)], _no_days_or_all),
        },
        extra=vol.PREVENT_EXTRA,
    )

    SCH_DHW: Final = vol.Schema(
        {
            vol.Optional(fnc(S2_DHW_ID)): str,
            vol.Required(fnc(S2_DAILY_SCHEDULES)): vol.All([_factory_dhw_day_of_week(case)], _no_days_or_all),
        },
        extra=vol.PREVENT_EXTRA,
    )

    return vol.Schema(
        {
            vol.Required(fnc(S2_ZONES)): [vol.All(SCH_ZONE, _id_or_name)],
            vol.Optional(fnc(S2_DHW)): SCH_DHW,
        },
        extra=vol.PREVENT_EXTRA,
    )
