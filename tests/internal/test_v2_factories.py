"""Test the v2 schema factories (active faults, config) and the regexes they use."""

from __future__ import annotations

from datetime import datetime as dt
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

import probatio as vol
import pytest

from _evohome.helpers import (
    TCC_TIMESPAN_REGEX,
    Case,
    camel_to_snake,
    convert_keys_to_snake_case,
    noop,
)
from evohomeasync2.const import SZ_FAULT_TYPE, SZ_SINCE, FaultType as EvoFaultType
from evohomeasync2.schemas.account import factory_usr_account
from evohomeasync2.schemas.config import factory_system_mode, factory_zon_config
from evohomeasync2.schemas.const import (
    REGEX_DHW_ID,
    REGEX_GATEWAY_ID,
    REGEX_LOCATION_ID,
    REGEX_SYSTEM_ID,
    REGEX_TASK_ID,
    REGEX_ZONE_ID,
    S2_FAULT_TYPE,
    TccDayOfWeek,
    TccFaultType,
)
from evohomeasync2.schemas.schedule import (
    _cool_setpoint_range,
    _dhw_states,
    _fan_modes,
    _heat_setpoint_resolution_checker,
    _time_of_day_resolution_checker,
    factory_dhw_schedule,
    factory_zon_schedule,
)
from evohomeasync2.schemas.status import factory_active_faults
from tests.fakes import FIXTURES_V2, user_locations_config_fixture

if TYPE_CHECKING:
    from collections.abc import Callable

_KNOWN = "BoilerServiceRequired"
_UNKNOWN = "NoSuchFaultType"
_SINCE = "2026-06-28T00:02:25"


@pytest.mark.parametrize(
    ("case", "payload", "expected"),
    [
        (
            Case.VENDOR,
            {"faultType": _KNOWN, "since": _SINCE},
            {S2_FAULT_TYPE: TccFaultType.SYS_B_SR},
        ),
        (
            Case.PYTHONIC,  # after convert_keys_to_snake_case()
            {"fault_type": _KNOWN, "since": _SINCE},
            {SZ_FAULT_TYPE: EvoFaultType.SYS_B_SR},
        ),
        (
            Case.VENDOR,
            {"faultType": _UNKNOWN, "since": _SINCE},
            {S2_FAULT_TYPE: _UNKNOWN},
        ),
        (
            Case.PYTHONIC,  # after convert_keys_to_snake_case()
            {"fault_type": _UNKNOWN, "since": _SINCE},
            {SZ_FAULT_TYPE: camel_to_snake(_UNKNOWN)},
        ),
    ],
    ids=["vendor_known", "pythonic_known", "vendor_unknown", "pythonic_unknown"],
)
def test_factory_active_faults(
    case: Case,
    payload: dict[str, str],
    expected: dict[str, str],
) -> None:
    """Test a faultType is validated/coerced while tolerating unknown values.

    A fault type absent from the vendor's incomplete list must not raise, but be
    passed through as a plain str, in the casing convention of its case.
    """

    result = factory_active_faults(case)(payload)

    since = result.pop(SZ_SINCE)
    if case is Case.VENDOR:
        assert since == _SINCE
    else:
        assert isinstance(since, dt)

    # an equal str is not enough, as StrEnum members compare equal to their values
    ((key, value),) = expected.items()

    if case is Case.VENDOR:  # is validated only: the value is passed through as-is
        assert result[key] is payload[key]

    elif isinstance(value, StrEnum):  # is coerced to the enum member itself
        assert result[key] is value

    else:  # is an unknown value: a plain str, and not an enum member
        assert not isinstance(result[key], StrEnum)


# the entity ids' regexes are the same, so test each distinct one (once)
_ID_REGEXES: Final = sorted(
    {
        REGEX_DHW_ID,
        REGEX_GATEWAY_ID,
        REGEX_LOCATION_ID,
        REGEX_SYSTEM_ID,
        REGEX_TASK_ID,
        REGEX_ZONE_ID,
    }
)


@pytest.mark.parametrize("regex", _ID_REGEXES)
@pytest.mark.parametrize(
    ("value", "is_valid"),
    [
        ("1234567", True),
        ("", False),
        ("not-an-id", False),
        ("123abc", False),
        ("abc123", False),
        ("1234567\n", False),
    ],
)
def test_regex_entity_ids(
    regex: str,
    value: str,
    *,
    is_valid: bool,
) -> None:
    """Test an entity ID must be wholly numeric (vol.Match anchors only at the start)."""

    schema = vol.Schema(vol.Match(regex))

    if is_valid:
        assert schema(value) == value
    else:
        with pytest.raises(vol.Invalid):
            schema(value)


@pytest.mark.parametrize(
    ("value", "is_valid"),
    [
        ("00:10:00", True),
        ("01:00:00", True),
        ("1.00:00:00", True),
        ("99.00:00:00", True),
        ("365.23:45:00", True),
        ("", False),
        ("1 day", False),
        ("1.00:00", False),
        ("24:00:00", False),
        ("-1.00:00:00", False),  # not expected (nor anything under 5 minutes)
        ("00:10:00.5", False),  # nor fractional seconds
        ("00:10:00\n", False),
    ],
)
def test_regex_tcc_timespan(
    value: str,
    *,
    is_valid: bool,
) -> None:
    """Test a vendor TimeSpan (e.g. a maxDuration) must be [d.]hh:mm:ss, and nothing else."""

    schema = vol.Schema(vol.Match(TCC_TIMESPAN_REGEX))

    if is_valid:
        assert schema(value) == value
    else:
        with pytest.raises(vol.Invalid):
            schema(value)


def _zon_config(
    schedule_capabilities: dict[str, object] | None = None, **setpoint_capabilities: Any
) -> dict[str, object]:
    """Return a zone's config (as per the default fixture), with these capabilities."""

    return {
        "zoneId": "3432521",
        "modelType": "HeatingZone",
        "setpointCapabilities": {
            "maxHeatSetpoint": 35.0,
            "minHeatSetpoint": 5.0,
            "valueResolution": 0.5,
            "canControlHeat": True,
            "canControlCool": False,
            "allowedSetpointModes": [
                "PermanentOverride",
                "FollowSchedule",
                "TemporaryOverride",
            ],
            "maxDuration": "1.00:00:00",
            "timingResolution": "00:10:00",
        }
        | setpoint_capabilities,
        "scheduleCapabilities": {
            "maxSwitchpointsPerDay": 6,
            "minSwitchpointsPerDay": 1,
            "timingResolution": "00:10:00",
            "setpointValueResolution": 0.5,
        }
        | (schedule_capabilities or {}),
        "name": "Dead Zone",
        "zoneType": "RadiatorZone",
    }


@pytest.mark.parametrize(
    "username",
    ["user@example.com", "user@bücher.de", "user@localhost"],
    ids=["ascii", "idn", "no_tld"],
)
def test_factory_usr_account_username(
    username: str,
) -> None:
    """Test a username is not validated as an email address.

    The vendor has already accepted it, and vol.Email() would reject some (e.g. an IDN),
    so failing the user's account (and so the client's setup).
    """

    factory_usr_account()(
        {
            "userId": "2512649",
            "username": username,
            "firstname": "John",
            "lastname": "Smith",
            "streetAddress": "1 Main Street",
            "city": "London",
            "postcode": "E1 1AA",
            "country": "UnitedKingdom",
            "language": "enGB",
        }
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0.1, 0.1), (0.5, 0.5), (1.0, 1.0), (1, 1.0)],  # JSON may send 1, not 1.0
)
def test_factory_zon_config_value_resolution(
    value: float,
    expected: float,
) -> None:
    """Test a zone's (and its schedule's) value resolution is one of 0.1, 0.5 or 1.0."""

    result = factory_zon_config()(
        _zon_config({"setpointValueResolution": value}, valueResolution=value)
    )

    assert result["setpointCapabilities"]["valueResolution"] == expected
    assert result["scheduleCapabilities"]["setpointValueResolution"] == expected


@pytest.mark.parametrize(
    "capabilities",
    [
        {"valueResolution": 0.25},
        {"maxDuration": "1 day"},
        {
            "vacationHoldCapabilities": {
                "isChangeable": True,
                "isCancelable": True,
                "maxDuration": "1 day",
            }
        },
        {
            "vacationHoldCapabilities": {
                "isChangeable": True,
                "isCancelable": True,
                "minDuration": "1 day",
            }
        },
    ],
    ids=[
        "value_resolution",
        "max_duration",
        "vacation_hold_max_duration",
        "vacation_hold_min_duration",
    ],
)
def test_factory_zon_config_rejects(
    capabilities: dict[str, Any],
) -> None:
    """Test a zone's config is rejected if a setpoint capability is malformed."""

    with pytest.raises(vol.Invalid):
        factory_zon_config()(_zon_config(**capabilities))


def test_factory_zon_config_rejects_setpoint_value_resolution() -> None:
    """Test a zone's config is rejected if its schedule's setpointValueResolution is."""

    with pytest.raises(vol.Invalid):
        factory_zon_config()(_zon_config({"setpointValueResolution": 0.25}))


@pytest.mark.parametrize(
    "timespans",
    [
        {"maxDuration": "1 day", "timingResolution": "01:00:00"},
        {"maxDuration": "1.00:00:00", "timingResolution": "1 hour"},
    ],
    ids=["max_duration", "timing_resolution"],
)
def test_factory_system_mode_rejects(
    timespans: dict[str, str],
) -> None:
    """Test a TCS's allowed system mode is rejected if one of its TimeSpans is malformed."""

    system_mode = {
        "systemMode": "AutoWithEco",
        "canBePermanent": True,
        "canBeTemporary": True,
        "timingMode": "Duration",
    }

    schema = factory_system_mode()
    schema(  # does not raise vol.Invalid
        system_mode | {"maxDuration": "1.00:00:00", "timingResolution": "01:00:00"}
    )

    with pytest.raises(vol.Invalid):
        schema(system_mode | timespans)


def _schedule(num_switchpoints: int, **switchpoint: object) -> dict[str, Any]:
    """Return a schedule with a number of switchpoints on Tuesday (and 1 on others)."""

    return {
        "daily_schedules": [
            {
                "day_of_week": camel_to_snake(day),
                "switchpoints": [
                    {"time_of_day": f"{6 + i:02}:03:00", **switchpoint}
                    for i in range(
                        num_switchpoints if day is TccDayOfWeek.TUESDAY else 1
                    )
                ],
            }
            for day in TccDayOfWeek
        ]
    }


def _tcs_config(fixture: str) -> Any:
    """Return the (pythonic) config of the first TCS of a fixture."""

    config: Any = user_locations_config_fixture(FIXTURES_V2 / fixture)
    return convert_keys_to_snake_case(config)[0]["gateways"][0][
        "temperature_control_systems"
    ][0]


@pytest.mark.parametrize(
    ("fixture", "valid", "invalid"),
    [
        ("default", (1, 6), (0, 7)),  # evohome
        ("system_004", (0, 6), (7,)),  # RoundWireless
        ("hass_118169", (0, 4), (5,)),  # FocusProWifi
        ("hass_102815", (0, 7), ()),  # FocusProWifi, without schedule capabilities
    ],
)
def test_factory_zon_schedule_limits(
    fixture: str,
    valid: tuple[int, ...],
    invalid: tuple[int, ...],
) -> None:
    """The number of switchpoints that is valid is as per the zone's config."""

    zone = next(
        z
        for z in _tcs_config(fixture)["zones"]
        if fixture != "system_004" or z["model_type"] == "RoundWireless"
    )
    validate = factory_zon_schedule(
        Case.PYTHONIC, schedule_capabilities=zone.get("schedule_capabilities")
    )

    for num in valid:
        validate(_schedule(num, heat_setpoint=20.0))

    for num in invalid:
        with pytest.raises(vol.MultipleInvalid) as exc_info:
            validate(_schedule(num, heat_setpoint=20.0))
        assert exc_info.value.path == ["daily_schedules", 1, "switchpoints"]


def test_factory_zon_schedule_setpoints() -> None:
    """The heat setpoints that are valid are as per the zone's config, if given."""

    zone = _tcs_config("hass_118169")["zones"][0]  # 4.5 to 32.0, not evohome's 5.0-35.0
    validate = factory_zon_schedule(
        Case.PYTHONIC, setpoint_capabilities=zone["setpoint_capabilities"]
    )

    for setpoint in (4.5, 32.0):
        validate(_schedule(1, heat_setpoint=setpoint))

    for setpoint in (4.0, 32.5):
        with pytest.raises(vol.MultipleInvalid) as exc_info:
            validate(_schedule(1, heat_setpoint=setpoint))
        assert exc_info.value.path[-1] == "heat_setpoint"

    # it is only for a schedule that is to be sent: one received has a wider range
    factory_zon_schedule(Case.PYTHONIC)(_schedule(1, heat_setpoint=32.5))


def test_factory_schedule_limits_vendor_casing() -> None:
    """The casing of the capabilities is as per the case of the schema."""

    tcs: Any = user_locations_config_fixture(FIXTURES_V2 / "default")
    tcs = tcs[0]["gateways"][0]["temperatureControlSystems"][0]

    def schedule(num_switchpoints: int, **switchpoint: object) -> dict[str, Any]:
        switchpoints = [{"timeOfDay": "06:00:00", **switchpoint}] * num_switchpoints
        return {
            "dailySchedules": [
                {"dayOfWeek": day, "switchpoints": switchpoints} for day in TccDayOfWeek
            ]
        }

    validate_dhw = factory_dhw_schedule(
        schedule_capabilities=tcs["dhw"]["scheduleCapabilitiesResponse"]
    )
    validate_dhw(schedule(6, dhwState="On"))
    with pytest.raises(vol.Invalid, match="at most 6"):
        validate_dhw(schedule(7, dhwState="On"))

    validate_zon = factory_zon_schedule(
        schedule_capabilities=tcs["zones"][0]["scheduleCapabilities"],
        setpoint_capabilities=tcs["zones"][0]["setpointCapabilities"],
    )
    validate_zon(schedule(6, heatSetpoint=5.0))
    with pytest.raises(vol.Invalid, match="at most 6"):
        validate_zon(schedule(7, heatSetpoint=5.0))
    with pytest.raises(vol.Invalid, match="heatSetpoint"):
        validate_zon(schedule(6, heatSetpoint=4.5))


def test_factory_dhw_schedule_limits() -> None:
    """The number of switchpoints that is valid is as per the DHW's config."""

    schedule_capabilities = _tcs_config("default")["dhw"][
        "schedule_capabilities_response"
    ]
    validate = factory_dhw_schedule(
        Case.PYTHONIC, schedule_capabilities=schedule_capabilities
    )

    validate(_schedule(6, dhw_state="On"))

    with pytest.raises(vol.Invalid, match="at most 6"):
        validate(_schedule(7, dhw_state="On"))

    # it is only for a schedule that is to be sent: any that is received is valid
    factory_dhw_schedule(Case.PYTHONIC)(_schedule(7, dhw_state="On"))


@pytest.mark.parametrize("case", Case)
def test_factory_schedule_days(case: Case) -> None:
    """A schedule to be sent must have each day of the week once; others needn't."""

    fnc = camel_to_snake if case is Case.PYTHONIC else str

    for factory, switchpoint in (
        (factory_dhw_schedule, {"dhwState": "On"}),
        (factory_zon_schedule, {"heatSetpoint": 20.0}),
    ):
        validate_get = factory(case)
        validate_put = factory(case, enforce_days_of_week=True)

        switchpoints = [
            {fnc(k): v for k, v in (switchpoint | {"timeOfDay": "06:00:00"}).items()}
        ]
        days = [
            {fnc("dayOfWeek"): fnc(day), "switchpoints": switchpoints}
            for day in TccDayOfWeek
        ]

        for valid in (days, days[::-1]):  # the order isn't checked
            validate_get({fnc("dailySchedules"): valid})
            validate_put({fnc("dailySchedules"): valid})

        for invalid in (
            [],  # a zone may have no schedule
            days[:1],
            days[:1] + days[2:],  # Mon, Wed-Sun
            [*days, days[0]],
            [*days[:-1], days[0]],  # seven, but Mon twice and no Sun
        ):
            validate_get({fnc("dailySchedules"): invalid})
            with pytest.raises(vol.Invalid, match="each day of the week exactly once"):
                validate_put({fnc("dailySchedules"): invalid})


def _zone_configs(
    fixture: str,
) -> list[tuple[Callable[[str], str], dict[str, Any]]]:
    """Return the config of a fixture's first zone, in each casing (with its fnc)."""

    config: Any = user_locations_config_fixture(FIXTURES_V2 / fixture)
    vendor = config[0]["gateways"][0]["temperatureControlSystems"][0]["zones"][0]
    pythonic = factory_zon_config(Case.PYTHONIC)(_tcs_config(fixture)["zones"][0])

    return [
        (noop, vendor),
        (camel_to_snake, dict(pythonic)),
    ]


def _check(
    validate: Any, valid: tuple[object, ...], invalid: tuple[object, ...]
) -> None:
    """Check which values are valid, and that they're not altered."""

    for value in valid:
        assert validate(value) == value

    for value in invalid:
        with pytest.raises(vol.Invalid):
            validate(value)


@pytest.mark.parametrize(
    ("fixture", "valid", "invalid"),
    [
        ("default", ("00:00:00", "06:10:00", "23:50:00"), ("06:15:00", "06:33:00")),
        ("hass_118169", ("00:00:00", "06:15:00", "23:45:00"), ("06:10:00",)),
    ],
    ids=["10_minutes", "15_minutes"],
)
def test_time_of_day_resolution(
    fixture: str, valid: tuple[object, ...], invalid: tuple[object, ...]
) -> None:
    """A time of day should be a multiple of the timing resolution."""

    for fnc, zone in _zone_configs(fixture):
        _check(
            _time_of_day_resolution_checker(fnc, zone[fnc("scheduleCapabilities")]),
            valid,
            invalid,
        )


def test_heat_setpoint_resolution() -> None:
    """A heat setpoint should be a multiple of the setpoint value resolution."""

    for fnc, zone in _zone_configs("default"):  # is 0.5
        _check(
            _heat_setpoint_resolution_checker(fnc, zone[fnc("scheduleCapabilities")]),
            (5.0, 20.5),
            (20.1, 20.25),
        )

    # division by 0.1 is inexact, but that must not make a multiple of it invalid
    _check(
        _heat_setpoint_resolution_checker(noop, {"setpointValueResolution": 0.1}),
        tuple(x / 10 for x in range(45, 351)),
        (20.15, 20.123),
    )


def test_cool_setpoint_range() -> None:
    """A cool setpoint should be within the zone's limits, if it has them."""

    for fnc, zone in _zone_configs("hass_102815"):  # is 10.0 to 37.0
        _check(
            _cool_setpoint_range(fnc, zone[fnc("setpointCapabilities")]),
            (10.0, 37.0),
            (9.5, 37.5),
        )

    for fnc, zone in _zone_configs("default"):  # has no such limits
        _check(
            _cool_setpoint_range(fnc, zone[fnc("setpointCapabilities")]),
            (0.0, 99.0),
            (),
        )


def test_dhw_states() -> None:
    """A DHW state should be one of those that the DHW allows."""

    config: Any = user_locations_config_fixture(FIXTURES_V2 / "default")
    dhw = config[0]["gateways"][0]["temperatureControlSystems"][0]["dhw"]

    _check(
        _dhw_states(noop, dhw["dhwStateCapabilitiesResponse"]), ("On", "Off"), ("Auto",)
    )

    # all known systems allow both states, so this config is an invention
    _check(_dhw_states(camel_to_snake, {"allowed_states": ["on"]}), ("on",), ("off",))


def test_factory_dhw_schedule_states() -> None:
    """A DHW schedule can only have the states that the DHW allows, if given these."""

    dhw = _tcs_config("default")["dhw"]
    only_on = dhw["dhw_state_capabilities_response"] | {"allowed_states": ["on"]}

    validate = factory_dhw_schedule(Case.PYTHONIC, state_capabilities=only_on)
    validate(_schedule(1, dhw_state="On"))

    with pytest.raises(vol.MultipleInvalid) as exc_info:
        validate(_schedule(1, dhw_state="Off"))
    assert exc_info.value.path[-1] == "dhw_state"

    factory_dhw_schedule(Case.PYTHONIC)(_schedule(1, dhw_state="Off"))


def test_fan_modes() -> None:
    """A fan mode should be one of those that the zone allows."""

    (_, zone_v), (_, zone_p) = _zone_configs("hass_102815")  # Auto, On

    _check(_fan_modes(noop, zone_v["allowedFanModes"]), ("Auto", "On"), ("Circulate",))
    _check(
        _fan_modes(camel_to_snake, zone_p["allowed_fan_modes"]),
        ("auto", "on"),
        ("circulate",),
    )
