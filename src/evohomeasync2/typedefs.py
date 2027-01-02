"""Shared types for the v2 client.

TypeDicts may not be complete (the API is undocumented), but all keys referenced
by this library are present.

Naming convention
-----------------
All type names are prefixed with `Evo` to be distinct from the `Tcc` equivalents and
to avoid collisions with other libraries. Entities (`{Ent}`) are abbreviated, and
always come next: Loc, Gwy, Tcs, Zon, Dhw. All end in `T` to indicate they are a
TypedDict, not a StrEnum like `SystemMode`.

- `Evo...ResponseT`: the payload of an HTTP GET response, and only ever that; each is
  annotated with the endpoint that returns it

- `_Evo...BaseT`: private; the keys an `Evo...ResponseT` shares with its `Evo{Ent}...T`,
  for the entities whose response also carries their children's config/status

- `EvoSet...T`: the body of a HTTP PUT request

- `Evo...T`: anything else is named for the JSON key whose value it types...
  List elements are singular: `active_faults: list[EvoActiveFaultT]`.

- `Evo{Ent}...T`: also named for the value of a JSON key, but applies to an entity
  class, e.g. `setpoint_capabilities: EvoZonSetpointCapabilitiesT`.

Note: some vendor's key may itself end in '_response'; that does not make the type
a HTTP response, e.g. `dhw_state_capabilities_response: EvoDhwStateCapabilitiesT`

These are not part of the vendor's schema, but useful to the library:

- Evo{Ent}ConfigT / Evo{Ent}StatusT: what an entity's .config / .status return,
  i.e. its own config/status, without its children's (grouped at end of module)

- EvoTcsSchedulesT, EvoSchedule{Dhw,Zone}T: not a vendor schema at all, but this
  library's own format for exporting/importing schedules to/from file

- EvoTcsRestoreResultT, EvoScheduleRestoreResultT: likewise, the library's own, for
  what became of each schedule in such a backup, when it was restored
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, NotRequired, final

from typing_extensions import TypedDict  # for closed=True (PEP 728), until 3.15

if TYPE_CHECKING:
    from datetime import datetime as dt

    from .const import (
        CommTaskState,
        DayOfWeek,
        DhwState,
        FanMode,
        FaultType,
        LocationType,
        RestoreStatus,
        SystemMode,
        TcsModelType,
        TimingMode,
        ZoneMode,
        ZoneModelType,
        ZoneType,
    )


#######################################################################################
# Schema for the POSTs for the vendor's RESTful API


# POST /Auth/OAuth/Token
class EvoAuthTokensResponseT(TypedDict):
    """Response to `POST /Auth/OAuth/Token`."""

    access_token: str
    expires_in: int  # seconds until access token expires
    refresh_token: str
    scope: NotRequired[str]  # "EMEA-V1-Basic EMEA-V1-Anonymous"
    token_type: str


#######################################################################################
# Schema for the GETs for the vendor's RESTful API - config/status endpoints


# GET /commTasks?commTaskId={task_id}
class EvoCommTaskResponseT(TypedDict):
    """Response to `GET /commTasks?commTaskId={task_id}`."""

    commtask_id: str
    state: CommTaskState | str  # enum may be incomplete, so allow str


# GET /userAccount
class EvoUsrAccountResponseT(TypedDict):
    """Response to `GET /userAccount`."""

    user_id: str
    username: str
    firstname: str
    lastname: str
    street_address: str
    city: str
    postcode: str
    country: str
    language: str


# GET Entity Configuration...


# GET /location/installationInfo?userId={user_id}&include...  (a list of these dicts)
# GET /location/{loc_id}/installationInfo?includeTemperatureControlSystems=True
class EvoLocConfigResponseT(TypedDict):
    """Response to `GET /location/.../installationInfo...`.

    Response to: `GET /location/installationInfo?userId={user_id}&includeTemperatureControlSystems=True`
    - the response is a list of these dicts

    Response to: `GET /location/{loc_id}/installationInfo?includeTemperatureControlSystems=True`
    - the response is a single dict
    """

    location_info: EvoLocationInfoT
    gateways: list[EvoGwyConfigResponseT]


class EvoLocationInfoT(TypedDict):
    """Location configuration information."""

    location_id: str
    name: str
    street_address: str
    city: str
    country: str
    postcode: str
    location_type: LocationType | str  # enum may be incomplete, so allow str
    use_daylight_save_switching: bool
    time_zone: EvoTimeZoneT
    location_owner: EvoLocationOwnerT


class EvoTimeZoneT(TypedDict):
    """Time zone information."""

    time_zone_id: str
    display_name: str
    offset_minutes: int
    current_offset_minutes: int
    supports_daylight_saving: bool


class EvoLocationOwnerT(TypedDict):
    user_id: str
    username: str
    firstname: str
    lastname: str


# GET /gateway/{gwy_id}/installationInfo?includeTemperatureControlSystems=True
class EvoGwyConfigResponseT(TypedDict):
    """Response to `GET /gateway/{gwy_id}/installationInfo?includeTemperatureControlSystems=True`."""

    gateway_info: EvoGatewayInfoT
    temperature_control_systems: list[EvoTcsConfigResponseT]


class EvoGatewayInfoT(TypedDict):
    gateway_id: str
    mac: str
    crc: str
    is_wi_fi: bool


# GET /temperatureControlSystem/{tcs_id}/installationInfo
class _EvoTcsConfigResponseBaseT(TypedDict):
    system_id: str
    model_type: TcsModelType | str  # enum may be incomplete, so allow str
    allowed_system_modes: list[EvoAllowedSystemModesT]


class EvoAllowedSystemModesT(TypedDict):
    system_mode: SystemMode
    can_be_permanent: bool  # only ever seen True in the wild
    can_be_temporary: bool
    max_duration: NotRequired[str]  # when can_be_temporary is True
    timing_resolution: NotRequired[str]  # when can_be_temporary is True
    timing_mode: NotRequired[TimingMode]  # when can_be_temporary is True


class EvoTcsConfigResponseT(_EvoTcsConfigResponseBaseT):
    """Response to `GET /temperatureControlSystem/{tcs_id}/installationInfo`."""

    # system_id: str
    # model_type: str
    # allowed_system_modes: list[dict[str, Any]]
    zones: list[EvoZonConfigResponseT]
    dhw: NotRequired[EvoDhwConfigResponseT]


# GET /temperatureZone/{zon_id}/installationInfo
class EvoZonConfigResponseT(TypedDict):
    """Response to `GET /temperatureZone/{zon_id}/installationInfo`."""

    zone_id: str
    model_type: ZoneModelType | str  # enum may be incomplete, so allow str
    name: str
    setpoint_capabilities: EvoZonSetpointCapabilitiesT
    # Evohome always has schedule capabilities, but some FocusProWifi* do not
    schedule_capabilities: NotRequired[EvoZonScheduleCapabilitiesT]
    zone_type: ZoneType | str  # enum may be incomplete, so allow str
    allowed_fan_modes: NotRequired[list[EvoAllowedFanModesT]]  # non-evohome


class EvoZonSetpointCapabilitiesT(TypedDict):
    allowed_setpoint_modes: list[ZoneMode]
    can_control_cool: bool
    can_control_heat: bool
    max_heat_setpoint: float
    min_heat_setpoint: float
    value_resolution: float
    max_duration: str
    timing_resolution: str
    # following seen on FocusProWifi, not Evohome...
    max_cool_setpoint: NotRequired[float]
    min_cool_setpoint: NotRequired[float]
    setpoint_deadband: NotRequired[float]
    vacation_hold_capabilities: NotRequired[EvoVacationHoldCapabilitiesT]


class EvoVacationHoldCapabilitiesT(TypedDict):
    is_changeable: bool
    is_cancelable: bool
    # the three below are either all present, or all absent
    max_duration: NotRequired[str]
    min_duration: NotRequired[str]
    timing_resolution: NotRequired[str]


class _EvoScheduleCapabilitiesT(TypedDict):  # shared by Zone and DHW
    max_switchpoints_per_day: int
    min_switchpoints_per_day: int
    timing_resolution: str


# @final and closed, so that a union of these can be narrowed by key (as below)
@final
class EvoZonScheduleCapabilitiesT(_EvoScheduleCapabilitiesT, closed=True):
    setpoint_value_resolution: float


class EvoAllowedFanModesT(TypedDict):
    fan_mode: FanMode | str  # enum may be incomplete, so allow str


# GET /domesticHotWater/{dhw_id}/installationInfo
class EvoDhwConfigResponseT(TypedDict):
    """Response to `GET /domesticHotWater/{dhw_id}/installationInfo`."""

    dhw_id: str
    # Evohome always has schedule capabilities, but some FocusProWifi* may not?
    schedule_capabilities_response: NotRequired[EvoDhwScheduleCapabilitiesT]
    dhw_state_capabilities_response: EvoDhwStateCapabilitiesT  # not EvoDhw*ResponseT


@final
class EvoDhwScheduleCapabilitiesT(_EvoScheduleCapabilitiesT, closed=True):
    pass


class EvoDhwStateCapabilitiesT(TypedDict):
    allowed_states: list[DhwState]
    allowed_modes: list[ZoneMode]
    max_duration: str
    timing_resolution: str


# GET Entity Status...


# GET /location/{loc_id}/status?includeTemperatureControlSystems=True
class _EvoLocStatusResponseBaseT(TypedDict):
    location_id: str


class EvoLocStatusResponseT(_EvoLocStatusResponseBaseT):
    """Response to `GET /location/{loc_id}/status?includeTemperatureControlSystems=True`."""

    gateways: list[EvoGwyStatusResponseT]


# GET /gateway/{gwy_id}/status
class _EvoGwyStatusResponseBaseT(TypedDict):
    gateway_id: str
    active_faults: list[EvoActiveFaultT]


class EvoGwyStatusResponseT(_EvoGwyStatusResponseBaseT):
    """Response to `GET /gateway/{gwy_id}/status?includeTemperatureControlSystems=True`."""

    temperature_control_systems: list[EvoTcsStatusResponseT]


class EvoActiveFaultT(TypedDict):
    fault_type: FaultType | str  # enum may be incomplete, so allow str
    since: dt  # TZ-naive, no 'Z' suffix in the vendor string


# GET /temperatureControlSystem/{tcs_id}/status
class _EvoTcsStatusResponseBaseT(TypedDict):
    system_id: str
    active_faults: list[EvoActiveFaultT]
    system_mode_status: EvoSystemModeStatusT


class EvoTcsStatusResponseT(_EvoTcsStatusResponseBaseT):
    """Response to `GET /temperatureControlSystem/{tcs_id}/status`."""

    zones: list[EvoZonStatusResponseT]
    dhw: NotRequired[EvoDhwStatusResponseT]


class EvoSystemModeStatusT(TypedDict):
    mode: SystemMode
    is_permanent: bool
    time_until: NotRequired[dt]  # TZ-aware


# GET /temperatureZone/{zon_id}/status
class EvoZonStatusResponseT(TypedDict):
    """Response to `GET /temperatureZone/{zon_id}/status`."""

    zone_id: str
    active_faults: list[EvoActiveFaultT]
    setpoint_status: EvoZonSetpointStatusT
    temperature_status: EvoTemperatureStatusT
    name: str
    fan_status: NotRequired[EvoFanStatusT]  # non-evohome


class EvoZonSetpointStatusT(TypedDict):
    setpoint_mode: ZoneMode
    target_heat_temperature: float
    until: NotRequired[dt]  # TZ-aware


class EvoTemperatureStatusT(TypedDict):
    is_available: bool
    temperature: NotRequired[float]


class EvoFanStatusT(TypedDict):
    fan_mode: FanMode | str  # enum may be incomplete, so allow str
    can_be_changed: bool


# GET /domesticHotWater/{dhw_id}/status
class EvoDhwStatusResponseT(TypedDict):
    """Response to `GET /domesticHotWater/{dhw_id}/status`."""

    dhw_id: str
    active_faults: list[EvoActiveFaultT]
    state_status: EvoDhwStateStatusT
    temperature_status: EvoTemperatureStatusT


class EvoDhwStateStatusT(TypedDict):
    mode: ZoneMode
    state: DhwState
    until: NotRequired[dt]  # TZ-aware


#######################################################################################
# Schema for the PUTs for the vendor's RESTful API - set state endpoints


# PUT /domesticHotWater/{dhw_id}/state
class EvoSetDhwStateT(TypedDict):
    mode: ZoneMode
    state: NotRequired[DhwState]  # required by override modes
    until_time: NotRequired[dt | str]  # required by TemporaryOverride


# PUT /temperatureControlSystem/{tcs_id}/mode
class EvoSetSystemModeT(TypedDict):
    system_mode: SystemMode
    permanent: bool
    time_until: NotRequired[dt | str]  # required by TemporaryOverride


# PUT /temperatureZone/{zon_id}/heatSetpoint
class EvoSetZoneHeatSetpointT(TypedDict):
    setpoint_mode: ZoneMode
    heat_setpoint_value: NotRequired[float]  # required by override modes
    time_until: NotRequired[dt | str]  # required by TemporaryOverride


#######################################################################################
# Schema for the GET/PUT the vendor's RESTful API - Zone/DHW Schedules...


# GET /domesticHotWater/{dhw_id}/schedule
class EvoDhwScheduleResponseT(TypedDict):
    """Response to `GET /domesticHotWater/{dhw_id}/schedule`."""

    daily_schedules: list[EvoDhwScheduleDayOfWeekT]


class EvoScheduleDhwT(EvoDhwScheduleResponseT):
    """Schedule of a DHW, in a backup (it has no name, as a TCS has 0-1 DHW)."""

    dhw_id: NotRequired[str]  # required if restoring by id


class EvoDhwScheduleDayOfWeekT(TypedDict):
    day_of_week: DayOfWeek
    switchpoints: list[EvoDhwScheduleSwitchpointT]


class EvoDayOfWeekDhwT(EvoDhwScheduleDayOfWeekT):
    """A shim for compatibility with HA, that is to be deprecated."""


# @final so that mypy can, and closed (PEP 728) so that ty can, narrow a union of
# these by key (via in)
@final
class EvoDhwScheduleSwitchpointT(TypedDict, closed=True):
    dhw_state: DhwState
    time_of_day: str


# GET /temperatureZone/{zon_id}/schedule
class EvoZonScheduleResponseT(TypedDict):
    """Response to `GET /temperatureZone/{zon_id}/schedule`."""

    daily_schedules: list[EvoZonScheduleDayOfWeekT]


class EvoScheduleZoneT(EvoZonScheduleResponseT):
    """Schedule of a zone, in a backup (it must have an id or a name, or both)."""

    zone_id: NotRequired[str]  # required if restoring by id
    name: NotRequired[str]  # required if restoring by name


class EvoTcsSchedulesT(TypedDict):
    """Schedules of a TCS, for export/import to/from file (i.e. a backup)."""

    zones: list[EvoScheduleZoneT]
    dhw: NotRequired[EvoScheduleDhwT]


class EvoScheduleRestoreResultT(TypedDict):
    """What became of a schedule in a backup, when it was restored."""

    source: str | None  # its ID/name in the backup, None if it has none
    target: str | None  # the ID of the zone/DHW that it matches, None if no match
    status: RestoreStatus


class EvoTcsRestoreResultT(TypedDict):
    """What became of each schedule in a backup, when it was restored to a TCS.

    If matched by name, the source of the DHW is None, as it has no name.
    """

    matched_by: Literal["id", "name"]  # so, what each source is
    zones: list[EvoScheduleRestoreResultT]  # in the same order as the backup
    dhw: NotRequired[EvoScheduleRestoreResultT]  # only if the backup has one


class EvoZonScheduleDayOfWeekT(TypedDict):
    day_of_week: DayOfWeek
    switchpoints: list[EvoZonScheduleSwitchpointT]


# @final so that mypy can, and closed (PEP 728) so that ty can, narrow a union of
# these by key (via in)
@final
class EvoZonScheduleSwitchpointT(TypedDict, closed=True):
    cool_setpoint: NotRequired[float]  # not ever seen in the wild; included defensively
    heat_setpoint: float
    fan_mode: NotRequired[FanMode | str]  # non-evohome; may be unknown, so allow str
    time_of_day: str


# These are to be deprecated in favour of the above
class EvoSwitchpointT(TypedDict):
    time_of_day: str
    dhw_state: NotRequired[DhwState]  # mutex with heat_setpoint
    heat_setpoint: NotRequired[float]


class EvoDayOfWeekT(TypedDict):
    day_of_week: DayOfWeek
    switchpoints: list[EvoSwitchpointT]


class EvoDailySchedulesT(TypedDict):
    daily_schedules: list[EvoDayOfWeekT]


class EvoScheduleT(EvoDailySchedulesT):  # for export/import to/from file
    """Schedule for a zone or DHW, for export/import to/from file."""

    dhw_id: NotRequired[str]  # exactly one of these two IDs will be present
    zone_id: NotRequired[str]
    name: NotRequired[str]  # would normally be present, but be OK if not


#######################################################################################
# Schema for the entity's own attrs, as returned by its .config / .status properties...
#
# These are what the library exposes; the Evo*ResponseT types above are what a GET
# returns. For the container entities (LOC, GWY, TCS) the two differ, as the GET
# response also carries their children's config/status - so these derive from the
# Evo*EntryT that both have in common. The leaf entities (ZON, DHW) have no children,
# so their pair is equivalent and these derive from the Evo*ResponseT directly.


class EvoLocConfigT(EvoLocationInfoT):
    """Configuration of a location."""


class EvoGwyConfigT(EvoGatewayInfoT):
    """Configuration of a gateway."""


class EvoTcsConfigT(_EvoTcsConfigResponseBaseT):
    """Configuration of a temperature control system."""


class EvoZonConfigT(EvoZonConfigResponseT):
    """Configuration of a zone."""


class EvoDhwConfigT(EvoDhwConfigResponseT):
    """Configuration of a DHW."""


#


class EvoLocStatusT(_EvoLocStatusResponseBaseT):
    """Status of a location."""


class EvoGwyStatusT(_EvoGwyStatusResponseBaseT):
    """Status of a gateway."""


class EvoTcsStatusT(_EvoTcsStatusResponseBaseT):
    """Status of a temperature control system."""


class EvoZonStatusT(EvoZonStatusResponseT):
    """Status of a zone."""


class EvoDhwStatusT(EvoDhwStatusResponseT):
    """Status of a DHW."""
