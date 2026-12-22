"""The vendor's v1 API: its endpoints, its conventions, and recorded responses.

The base URL is https://tccna.resideo.com/WebAPI/api (URL_BASE_V1), and all the
endpoints below are relative to it (the session's too). Its certificate is for the
hostname only (so not valid for its IP address).

  Entity    Method    Endpoint                                                   Tests
  --------  --------  ---------------------------------------------------------  ---------------
  session   POST      /session                                                   test_auth
  user      GET       /accountInfo                                               test_get
  location  GET       /locations?userId={usr_id}&allData=True                    test_get
            GET       /locations?locationId={loc_id}&allData=True                test_get_device
  gateway   GET       /gateways?locationId={loc_id}[&allData=True]               test_get_device
  device    GET       /devices?locationId={loc_id}[&allData=True]                test_get_device
            GET       /devices/{dev_id}                                          test_get_device
            GET       /devices/{dev_id}/thermostat                               test_get_device
            GET, PUT  /devices/{dev_id}/thermostat/changeableValues              test_get_device,
                                                                                 test_dhw_put,
                                                                                 test_zone_put
            PUT       /devices/{zon_id}/thermostat/changeableValues/heatSetpoint test_zone_put
  TCS       PUT       /evoTouchSystems?locationId={loc_id}  (removed: a 404)     test_tcs_put
  task      GET       /commTasks?commTaskId={tsk_id}                             test_comm_task

Zones and DHW are both devices, distinguished by thermostatModelType (e.g. EMEA_ZONE,
or DOMESTIC_HOT_WATER), and so share the same URLs, except that only a zone has
.../heatSetpoint (a shortcut to the heatSetpoint of its changeableValues). There is no
longer any v1 URL to change a TCS's mode (the vendor removed evoTouchSystems).

The API is regular:
- allData=True adds an entity's children: a location's devices and oneTouchButtons
  (and its weather, and contractor, if it has them), a gateway's devices, and a
  device's thermostat and alertSettings
- an entity's own URL returns the same object as is nested within its parent's (but
  locations?locationId= returns a dict, not a list of one), except that a device's
  thermostat excludes its changeableValues, and that a GET of changeableValues adds the
  source of each change (e.g. {"modeChangeSource": {"partnerName": "EMEA", "changeTag":
  ""}}, and heatSetpointChangeSource for a zone), which is absent for a lost device
- a GET is 200 (OK), and a PUT is 201 (Created), with the id of a comm task (an int,
  unlike the v2 API's str)
- the response's keys are camelCase, but its ids are cased inconsistently: userID,
  locationID, deviceID, and gatewayID (of a gateway), but gatewayId (of a device), and
  locationId (of a gateway); the ids are ints; and one key is misspelt by the vendor:
  outdootHumidityAvailable
- the path & query keys of a URL, and the keys & enum values of a request, are
  case-insensitive (the older, non-async client sent PascalCase keys, e.g. "Status",
  and this library camelCase, e.g. "status")
- its datetimes are the location's local time, not UTC: a nextTime is returned without
  a Z, and the Z of one that is sent is ignored

And its errors are regular:
- a failed request is answered with a list of errors, each with a code and a message,
  e.g. [{"code": "DeviceIsLost", "message": "Device is lost."}]
- an id that is not the user's is a 401 (Unauthorized, "You are not allowed to perform
  this action."); an id that is not numeric is a 400; a bad session id is a 401 too,
  but: [{"code": "Unauthorized", "message": "Unauthorized"}] (without the full stop of
  the v2 API's)
- a PUT to a device that is not alive (its gateway is offline) is a 400: its errors
  are DeviceIsLost, followed by any others of its body (e.g. a ParameterIsMissing),
  except a body that can't be deserialised (InvalidInput), whose error is alone
- an unknown path is a 404 whose body is HTML, as is a GET of a PUT-only URL (not a
  405, unlike the v2 API), and a PUT of a GET-only URL (e.g. locations); a known path
  without its required query key (e.g. userId) is a 404 whose body is JSON:
    {"message": "No HTTP resource was found that matches the request URI '...'."}

The responses below are typed as the schema module's Tcc*T TypedDicts, so that mypy
checks this record against them (an enum value is given as its Tcc* StrEnum, which is
the same on the wire). Their ids, names and addresses are redacted.

The cases (CASES, at the end) are each request (as the client makes it, or a probe) and
the vendor's answer, in status, code and shape: tests/vendor replays them all against
its servers. A recorded case names the test here that mocks its answer (its mocked_by:
test_cases.py checks that it exists); a probe is replayed live only, as it is of the
vendor's API, not of the client's (see tests/restful/cases.py).
"""

from __future__ import annotations

from http import HTTPMethod as M, HTTPStatus as S
from typing import TYPE_CHECKING, Final

from evohomeasync.schemas import (
    TCC_GET_USR_INFO,
    TCC_GET_USR_LOCS,
    TCC_TASK_RESPONSE,
    TccDhwMode,
    TccLocationType,
    TccSensorStatus,
    TccSetpointStatus,
    TccThermostatMode,
    TccThermostatModelType,
    _DhwIdT,
    _GatewayIdT,
    _LocationIdT,
    _UserIdT,
    _ZoneIdT,
)
from tests.restful.cases import Call, Case, Expect

if TYPE_CHECKING:
    from evohomeasync.schemas import (
        TccLocationResponseT,
        TccSessionResponseT,
        TccUserAccountInfoResponseT,
    )


# the body of a 404 (Not Found) of an unknown path: it is HTML (from IIS), not JSON
# provenance: the old tests_rf (its comments), abridged
HTML_NOT_FOUND: Final = (
    '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" ...>'
    "<html><head><title>404 - File or directory not found.</title></head>"
    "<body>...</body></html>"
)


# the ids of the (redacted) user and their entities (as are sent: ints)
USR_ID: Final = 2000001
LOC_ID: Final = 2000010
GWY_ID: Final = 2000020
ZON_ID: Final = 2000041  # the first zone: the one under test (is alive)
ZON_ID_2: Final = 2000042  # a lost zone (is not alive)
DHW_ID: Final = 2000050

# an id that is not the user's
NOT_THE_USERS_ID: Final = 123456


# POST /session (its sessionId is a GUID)
# provenance: the USER_DATA of the old tests_rf/test_v1_urls_auth.py, and the old
# tests_rf/test_v1_urls_cred.py (its comments) (redacted)
SESSION: Final[TccSessionResponseT] = {
    "sessionId": "BE5F40A6-1234-1234-1234-A708947D6399",
    "userInfo": {
        "userID": _UserIdT(USR_ID),
        "username": "username@email.com",
        "firstname": "John",
        "lastname": "Smith",
        "streetAddress": "1 Main Street",
        "city": "London",
        "zipcode": "E1 1AA",
        "country": "GB",
        "telephone": "",
        "userLanguage": "en-GB",
        "isActivated": True,
        "deviceCount": 0,
        "tenantID": 5,
        "securityQuestion1": "NotUsed",
        "securityQuestion2": "NotUsed",
        "securityQuestion3": "NotUsed",
        "latestEulaAccepted": False,
    },
}


# GET /accountInfo
# provenance: tests/fixtures_v1/default/user_info.json (its userInfo) (redacted)
USR_INFO: Final[TccUserAccountInfoResponseT] = {
    "userID": _UserIdT(USR_ID),
    "username": "username@email.com",
    "firstname": "John",
    "lastname": "Smith",
    "streetAddress": "1 Main Street",
    "city": "London",
    "zipcode": "E1 1AA",
    "country": "GB",
    "telephone": "",
    "userLanguage": "en-GB",
}


# GET /locations?userId={USR_ID}&allData=True
# provenance: tests/fixtures_v1/default/user_locs.json (with its 9 zones cut to 2),
# and the FULL_DATA of the old tests_rf/test_v1_urls_auth.py
# (for its contractor) (redacted)
USR_LOCS: Final[list[TccLocationResponseT]] = [
    {
        "locationID": _LocationIdT(LOC_ID),
        "name": "My Home",
        "streetAddress": "1 Main Street",
        "city": "London",
        "state": "",
        "country": "GB",
        "zipcode": "E1 1AA",
        "type": TccLocationType.RESIDENTIAL,
        "hasStation": True,
        "devices": [
            {
                "gatewayId": _GatewayIdT(GWY_ID),
                "deviceID": _DhwIdT(DHW_ID),
                "thermostatModelType": TccThermostatModelType.DOMESTIC_HOT_WATER,
                "deviceType": 128,
                "name": "",
                "scheduleCapable": False,
                "holdUntilCapable": False,
                "thermostat": {
                    "units": "Celsius",
                    "indoorTemperature": 38.91,
                    "outdoorTemperature": 128.0,
                    "outdoorTemperatureAvailable": False,
                    "outdoorHumidity": 128.0,
                    "outdootHumidityAvailable": False,
                    "indoorHumidity": 128.0,
                    "indoorTemperatureStatus": TccSensorStatus.MEASURED,
                    "indoorHumidityStatus": TccSensorStatus.NOT_AVAILABLE,
                    "outdoorTemperatureStatus": TccSensorStatus.NOT_AVAILABLE,
                    "outdoorHumidityStatus": TccSensorStatus.NOT_AVAILABLE,
                    "isCommercial": False,
                    "allowedModes": [TccDhwMode.DHW_ON, TccDhwMode.DHW_OFF],
                    "deadband": 0.0,
                    "minHeatSetpoint": 5.0,
                    "maxHeatSetpoint": 30.0,
                    "minCoolSetpoint": 50.0,
                    "maxCoolSetpoint": 90.0,
                    "changeableValues": {
                        "mode": TccDhwMode.DHW_OFF,
                        "status": TccSetpointStatus.SCHEDULED,
                    },
                    "scheduleCapable": False,
                    "vacationHoldChangeable": False,
                    "vacationHoldCancelable": False,
                    "scheduleHeatSp": 0.0,
                    "scheduleCoolSp": 0.0,
                },
                "alertSettings": {
                    "deviceID": DHW_ID,
                    "tempHigherThanActive": True,
                    "tempHigherThan": 30.0,
                    "tempHigherThanMinutes": 0,
                    "tempLowerThanActive": True,
                    "tempLowerThan": 5.0,
                    "tempLowerThanMinutes": 0,
                    "faultConditionExistsActive": False,
                    "faultConditionExistsHours": 0,
                    "normalConditionsActive": True,
                    "communicationLostActive": False,
                    "communicationLostHours": 0,
                    "communicationFailureActive": True,
                    "communicationFailureMinutes": 15,
                    "deviceLostActive": False,
                    "deviceLostHours": 0,
                },
                "isUpgrading": False,
                "isAlive": True,
                "thermostatVersion": "02.00.19.33",
                "macID": "00D02DEE0000",
                "locationID": _LocationIdT(LOC_ID),
                "domainID": 20054,
                "instance": 250,
            },
            {
                "gatewayId": _GatewayIdT(GWY_ID),
                "deviceID": _ZoneIdT(ZON_ID),
                "thermostatModelType": TccThermostatModelType.EMEA_ZONE,
                "deviceType": 128,
                "name": "Main Room",
                "scheduleCapable": False,
                "holdUntilCapable": False,
                "thermostat": {
                    "units": "Celsius",
                    "indoorTemperature": 16.78,
                    "outdoorTemperature": 128.0,
                    "outdoorTemperatureAvailable": False,
                    "outdoorHumidity": 128.0,
                    "outdootHumidityAvailable": False,
                    "indoorHumidity": 128.0,
                    "indoorTemperatureStatus": TccSensorStatus.MEASURED,
                    "indoorHumidityStatus": TccSensorStatus.NOT_AVAILABLE,
                    "outdoorTemperatureStatus": TccSensorStatus.NOT_AVAILABLE,
                    "outdoorHumidityStatus": TccSensorStatus.NOT_AVAILABLE,
                    "isCommercial": False,
                    "allowedModes": [TccThermostatMode.HEAT, TccThermostatMode.OFF],
                    "deadband": 0.0,
                    "minHeatSetpoint": 5.0,
                    "maxHeatSetpoint": 35.0,
                    "minCoolSetpoint": 50.0,
                    "maxCoolSetpoint": 90.0,
                    "changeableValues": {
                        "mode": TccThermostatMode.OFF,
                        "heatSetpoint": {
                            "value": 19.5,
                            "status": TccSetpointStatus.SCHEDULED,
                        },
                        "vacationHoldDays": 0,
                    },
                    "scheduleCapable": False,
                    "vacationHoldChangeable": False,
                    "vacationHoldCancelable": False,
                    "scheduleHeatSp": 0.0,
                    "scheduleCoolSp": 0.0,
                },
                "alertSettings": {
                    "deviceID": ZON_ID,
                    "tempHigherThanActive": True,
                    "tempHigherThan": 30.0,
                    "tempHigherThanMinutes": 0,
                    "tempLowerThanActive": True,
                    "tempLowerThan": 5.0,
                    "tempLowerThanMinutes": 0,
                    "faultConditionExistsActive": False,
                    "faultConditionExistsHours": 0,
                    "normalConditionsActive": True,
                    "communicationLostActive": False,
                    "communicationLostHours": 0,
                    "communicationFailureActive": True,
                    "communicationFailureMinutes": 15,
                    "deviceLostActive": False,
                    "deviceLostHours": 0,
                },
                "isUpgrading": False,
                "isAlive": True,
                "thermostatVersion": "02.00.19.33",
                "macID": "00D02DEE0000",
                "locationID": _LocationIdT(LOC_ID),
                "domainID": 20054,
                "instance": 1,
            },
            {
                "gatewayId": _GatewayIdT(GWY_ID),
                "deviceID": _ZoneIdT(ZON_ID_2),
                "thermostatModelType": TccThermostatModelType.EMEA_ZONE,
                "deviceType": 128,
                "name": "Front Room",
                "scheduleCapable": False,
                "holdUntilCapable": False,
                "thermostat": {
                    "units": "Celsius",
                    "indoorTemperature": 128.0,
                    "outdoorTemperature": 128.0,
                    "outdoorTemperatureAvailable": False,
                    "outdoorHumidity": 128.0,
                    "outdootHumidityAvailable": False,
                    "indoorHumidity": 128.0,
                    "indoorTemperatureStatus": TccSensorStatus.NOT_AVAILABLE,
                    "indoorHumidityStatus": TccSensorStatus.NOT_AVAILABLE,
                    "outdoorTemperatureStatus": TccSensorStatus.NOT_AVAILABLE,
                    "outdoorHumidityStatus": TccSensorStatus.NOT_AVAILABLE,
                    "isCommercial": False,
                    "allowedModes": [TccThermostatMode.HEAT, TccThermostatMode.OFF],
                    "deadband": 0.0,
                    "minHeatSetpoint": 5.0,
                    "maxHeatSetpoint": 35.0,
                    "minCoolSetpoint": 50.0,
                    "maxCoolSetpoint": 90.0,
                    "changeableValues": {
                        "mode": TccThermostatMode.OFF,
                        "heatSetpoint": {
                            "value": 21.5,
                            "status": TccSetpointStatus.TEMPORARY,
                            "nextTime": "2026-11-13T18:00:00",
                        },
                        "vacationHoldDays": 0,
                    },
                    "scheduleCapable": False,
                    "vacationHoldChangeable": False,
                    "vacationHoldCancelable": False,
                    "scheduleHeatSp": 0.0,
                    "scheduleCoolSp": 0.0,
                },
                "alertSettings": {
                    "deviceID": ZON_ID_2,
                    "tempHigherThanActive": True,
                    "tempHigherThan": 30.0,
                    "tempHigherThanMinutes": 0,
                    "tempLowerThanActive": True,
                    "tempLowerThan": 5.0,
                    "tempLowerThanMinutes": 0,
                    "faultConditionExistsActive": False,
                    "faultConditionExistsHours": 0,
                    "normalConditionsActive": True,
                    "communicationLostActive": False,
                    "communicationLostHours": 0,
                    "communicationFailureActive": True,
                    "communicationFailureMinutes": 15,
                    "deviceLostActive": False,
                    "deviceLostHours": 0,
                },
                "isUpgrading": False,
                "isAlive": False,
                "thermostatVersion": "02.00.19.33",
                "macID": "00D02DEE0000",
                "locationID": _LocationIdT(LOC_ID),
                "domainID": 20054,
                "instance": 2,
            },
        ],
        "oneTouchButtons": [],
        "weather": {
            "condition": "NightClear",
            "temperature": 9.0,
            "units": "Celsius",
            "humidity": 87,
            "phrase": "Clear",
        },
        "daylightSavingTimeEnabled": True,
        "timeZone": {
            "id": "GMT Standard Time",
            "displayName": "(UTC+00:00) Dublin, Edinburgh, Lisbon, London",
            "offsetMinutes": 0,
            "currentOffsetMinutes": 0,
            "usingDaylightSavingTime": True,
        },
        "oneTouchActionsSuspended": False,
        "isLocationOwner": True,
        "locationOwnerID": USR_ID,
        "locationOwnerName": "John Smith",
        "locationOwnerUserName": "username@email.com",
        "canSearchForContractors": True,
        "contractor": {
            "info": {"contractorID": 1839},
            "monitoring": {"levelOfAccess": "Partial", "contactPreferences": []},
        },
    }
]


# The client GETs only the user's locations (with allData=True); the other GETs return
# the same objects (as nested within them), with or without their children: so these
# are taken from USR_LOCS (see above)
# provenance: the old tests_rf/test_v1_urls.py (which asserted their keys)

# the keys that allData=True adds (a location's weather & contractor, only if it has
# them), which the other GETs omit without it
LOC_ALL_DATA_KEYS: Final = ("devices", "oneTouchButtons", "weather", "contractor")
DEV_ALL_DATA_KEYS: Final = ("thermostat", "alertSettings")

# GET /locations?locationId={LOC_ID}&allData=True (a dict, not a list of one)
LOCATION: Final = USR_LOCS[0]

# GET /locations?locationId={LOC_ID} (and each of GET /locations?userId={USR_ID})
LOCATION_SANS_ALL_DATA: Final[dict[str, object]] = {
    k: v for k, v in LOCATION.items() if k not in LOC_ALL_DATA_KEYS
}

# GET /devices?locationId={LOC_ID}&allData=True
DEVICES: Final = LOCATION["devices"]

# GET /devices?locationId={LOC_ID} (and each is as per GET /devices/{dev_id})
DEVICES_SANS_ALL_DATA: Final[list[dict[str, object]]] = [
    {k: v for k, v in d.items() if k not in DEV_ALL_DATA_KEYS} for d in DEVICES
]

# GET /gateways?locationId={LOC_ID} (note gatewayID, but locationId)
# provenance: the old tests_rf/test_v1_urls.py (its docstring) (redacted)
GATEWAYS: Final[list[dict[str, object]]] = [
    {
        "gatewayID": GWY_ID,
        "mac": "00D02DEE0000",
        "crc": "0000",
        "locationId": LOC_ID,
        "isUpgrading": False,
        "isRedlinkGateway": False,
    }
]

# GET /gateways?locationId={LOC_ID}&allData=True (it adds the gateway's devices)
GATEWAYS_ALL_DATA: Final[list[dict[str, object]]] = [GATEWAYS[0] | {"devices": DEVICES}]

# GET /devices/{ZON_ID}/thermostat (it is without its changeableValues)
ZON_THERMOSTAT: Final[dict[str, object]] = {
    k: v for k, v in DEVICES[1]["thermostat"].items() if k != "changeableValues"
}

# GET /devices/{ZON_ID}/thermostat/changeableValues (it adds the source of each change,
# for a live device; a DHW's has only a modeChangeSource)
ZON_CHANGEABLE_VALUES: Final[dict[str, object]] = dict(
    DEVICES[1]["thermostat"]["changeableValues"]
) | {
    "modeChangeSource": {"partnerName": "EMEA", "changeTag": ""},
    "heatSetpointChangeSource": {"partnerName": "EMEA", "changeTag": ""},
}


# The cases: each request (as the client makes it, or a probe), and the vendor's answer
# (see tests/restful/cases.py): tests/vendor replays them all against its servers

NOT_FOUND_HTML: Final = Expect(S.NOT_FOUND, html=True)
NOT_FOUND_JSON: Final = Expect(S.NOT_FOUND)
TASK: Final = Expect(S.CREATED, schema=TCC_TASK_RESPONSE)
DEVICE_IS_LOST: Final = Expect(S.BAD_REQUEST, code="DeviceIsLost")


def _bad(code: str) -> Expect:
    return Expect(S.BAD_REQUEST, code=code)


def _loc(body: object) -> object:
    """Validate a location (as is a list of one, by its schema)."""
    return TCC_GET_USR_LOCS([body])


_GET: Final = "test_get.py::"
_DEV: Final = "test_get_device.py::"
_TSK: Final = "test_comm_task.py::"
_TCS: Final = "test_tcs_put.py::"
_ZON: Final = "test_zone_put.py::"
_DHW: Final = "test_dhw_put.py::"

_ZON_MODE: Final = "devices/{zon}/thermostat/changeableValues/heatSetpoint"
_ZON_VALUES: Final = "devices/{zon}/thermostat/changeableValues"
_DHW_VALUES: Final = "devices/{dhw}/thermostat/changeableValues"

GETS: Final[list[Case]] = [
    Case(
        "account_info",
        Call(M.GET, "accountInfo"),
        Expect(S.OK, schema=TCC_GET_USR_INFO),
        f"{_GET}test_setup",
    ),
    Case(
        "locations",
        Call(M.GET, "locations?userId={usr}&allData=True"),
        Expect(S.OK, schema=TCC_GET_USR_LOCS),
        f"{_GET}test_setup",
    ),
    Case(
        "locations_sans_all_data",
        Call(M.GET, "locations?userId={usr}"),
        Expect(S.OK, absent='"devices"'),
        f"{_DEV}test_get",
    ),
    Case(
        "location",
        Call(M.GET, "locations?locationId={loc}&allData=True"),
        Expect(S.OK, schema=_loc),
        f"{_DEV}test_get",
    ),
    Case(
        "location_sans_all_data",
        Call(M.GET, "locations?locationId={loc}"),
        Expect(S.OK, absent='"devices"'),
        f"{_DEV}test_get",
    ),
    Case(
        "gateways",
        Call(M.GET, "gateways?locationId={loc}&allData=True"),
        Expect(S.OK),
        f"{_DEV}test_get",
    ),
    Case(
        "gateways_sans_all_data",
        Call(M.GET, "gateways?locationId={loc}"),
        Expect(S.OK, absent='"devices"'),
        f"{_DEV}test_get",
    ),
    Case(
        "devices",
        Call(M.GET, "devices?locationId={loc}&allData=True"),
        Expect(S.OK),
        f"{_DEV}test_get",
    ),
    Case(
        "devices_sans_all_data",
        Call(M.GET, "devices?locationId={loc}"),
        Expect(S.OK, absent='"thermostat"'),
        f"{_DEV}test_get_sans_all_data",
    ),
    Case(
        "device",
        Call(M.GET, "devices/{zon}"),
        Expect(S.OK, absent='"thermostat"'),
        f"{_DEV}test_get",
    ),
    Case(
        "thermostat",
        Call(M.GET, "devices/{zon}/thermostat"),
        Expect(S.OK, absent='"changeableValues"'),
        f"{_DEV}test_get",
    ),
    Case(
        "changeable_values",
        Call(M.GET, _ZON_VALUES),
        Expect(S.OK),
        f"{_DEV}test_get",
    ),
    # the wrong method (a GET of a PUT-only URL, or vice versa)
    Case("get_heat_setpoint", Call(M.GET, _ZON_MODE), NOT_FOUND_HTML),
    Case(
        "put_locations",
        Call(M.PUT, "locations?userId={usr}&allData=True", {}),
        NOT_FOUND_JSON,
    ),
    # an unknown path, or a known path without its required query key
    Case(
        "unknown_path",
        Call(M.GET, "xxxxxxx"),
        NOT_FOUND_HTML,
        f"{_GET}test_get_unknown_path",
    ),
    Case(
        "no_user_id",
        Call(M.GET, "locations?noSuchKey={usr}"),
        NOT_FOUND_JSON,
        f"{_GET}test_get_without_query_key",
    ),
    # an id that is not the user's, or is not numeric
    Case(
        "locations_not_the_users",
        Call(M.GET, f"locations?userId={NOT_THE_USERS_ID}&allData=True"),
        Expect(S.UNAUTHORIZED, code="Unauthorized"),
        f"{_GET}test_get_not_the_users",
    ),
    Case(
        "locations_not_numeric",
        Call(M.GET, f"locations?userId='{NOT_THE_USERS_ID}'"),
        Expect(S.BAD_REQUEST),
    ),
    # comm tasks (of no task, or with a bad id)
    Case(
        "task_not_found",
        Call(M.GET, "commTasks?commTaskId=12345678"),
        Expect(S.NOT_FOUND, code="CommTaskNotFound"),
        f"{_TSK}test_get_state_of_bad_id",
    ),
    Case(
        "task_not_numeric",
        Call(M.GET, "commTasks?commTaskId=ABC"),
        _bad("InvalidInput"),
        f"{_TSK}test_get_state_of_bad_id",
    ),
    Case(
        "task_empty",
        Call(M.GET, "commTasks?commTaskId="),
        _bad("InvalidInput"),
        f"{_TSK}test_get_state_of_bad_id",
    ),
    Case(
        "task_no_id",
        Call(M.GET, "commTasks"),
        NOT_FOUND_JSON,
        f"{_TSK}test_get_without_id",
    ),
    # the TCS's mode (its URL has been removed)
    Case(
        "get_tcs_mode",
        Call(M.GET, "evoTouchSystems?locationId={loc}"),
        NOT_FOUND_HTML,
        f"{_TCS}test_get",
    ),
    Case(
        "put_tcs_mode",
        Call(
            M.PUT,
            "evoTouchSystems?locationId={loc}",
            {"QuickAction": "Auto", "QuickActionNextTime": None},
        ),
        NOT_FOUND_HTML,
        f"{_TCS}test_put",
    ),
]

# the PUTs of a device: each that would be a 201 has the device that it changes (as a
# PUT to a lost device is a DeviceIsLost)
PUTS: Final[list[Case]] = [
    # a zone's setpoint
    Case(
        "zon_temporary",
        Call(
            M.PUT,
            _ZON_MODE,
            {
                "status": "Temporary",
                "value": "{zon_setpoint}",
                "nextTime": "{until_local}",
            },
        ),
        TASK,
        f"{_ZON}test_set_heat_setpoint",
        device="zon",
    ),
    Case(
        "zon_hold_pascal_case",
        Call(M.PUT, _ZON_MODE, {"Status": "Hold", "Value": "{zon_setpoint}"}),
        TASK,
        device="zon",
    ),
    Case(
        "zon_scheduled",
        Call(M.PUT, _ZON_MODE, {"status": "Scheduled"}),
        TASK,
        f"{_ZON}test_set_heat_setpoint",
        device="zon",
    ),
    Case(  # the older client's body
        "zon_scheduled_older_client",
        Call(
            M.PUT, _ZON_MODE, {"Value": None, "Status": "Scheduled", "NextTime": None}
        ),
        TASK,
        device="zon",
    ),
    Case(
        "zon_changeable_values",
        Call(
            M.PUT,
            _ZON_VALUES,
            {
                "mode": "{zon_mode}",
                "heatSetpoint": {
                    "value": None,
                    "status": "Scheduled",
                    "nextTime": None,
                },
            },
        ),
        TASK,
        f"{_ZON}test_changeable_values",
        device="zon",
    ),
    Case(
        "zon_empty",
        Call(M.PUT, _ZON_MODE, {}),
        _bad("ParameterIsMissing"),
        f"{_ZON}test_put_rejected",
    ),
    Case(
        "zon_hold_no_value",
        Call(M.PUT, _ZON_MODE, {"status": "Hold"}),
        _bad("ParameterIsMissing"),
        f"{_ZON}test_put_rejected",
    ),
    Case(
        "zon_hold_upper_lower_case",
        Call(M.PUT, _ZON_MODE, {"STATUS": "hold"}),
        _bad("ParameterIsMissing"),
    ),
    Case(
        "zon_invalid_status",
        Call(M.PUT, _ZON_MODE, {"status": "NoSuchStatus"}),
        _bad("InvalidInput"),
        f"{_ZON}test_put_rejected",
    ),
    Case(
        "zon_mode_not_allowed",
        Call(M.PUT, _ZON_VALUES, {"mode": "Cool"}),
        _bad("ThermostatModeNotAllowed"),
        f"{_ZON}test_put_rejected",
    ),
    # a DHW's mode
    Case(
        "dhw_mode",
        Call(M.PUT, _DHW_VALUES, {"mode": "{dhw_mode}"}),
        TASK,
        f"{_DHW}test_put_mode_only",
        device="dhw",
    ),
    Case(
        "dhw_mode_pascal_case",
        Call(M.PUT, _DHW_VALUES, {"Mode": "{dhw_mode}"}),
        TASK,
        device="dhw",
    ),
    Case(  # the older client's body, without its Status
        "dhw_older_client_sans_status",
        Call(
            M.PUT,
            _DHW_VALUES,
            {
                "Mode": "{dhw_mode}",
                "NextTime": None,
                "SpecialModes": None,
                "HeatSetpoint": None,
                "CoolSetpoint": None,
            },
        ),
        TASK,
        device="dhw",
    ),
    Case("dhw_empty", Call(M.PUT, _DHW_VALUES, {}), _bad("ParameterIsMissing")),
    Case(
        "dhw_mode_null",
        Call(M.PUT, _DHW_VALUES, {"mode": None}),
        _bad("ParameterIsMissing"),
        f"{_DHW}test_put_rejected",
    ),
    Case(  # on the test system
        "dhw_status_forbidden",
        Call(M.PUT, _DHW_VALUES, {"mode": "{dhw_mode}", "status": "Hold"}),
        _bad("ForbiddenParameter"),
        f"{_DHW}test_put_rejected",
    ),
    Case(  # on the test system
        "dhw_next_time_forbidden",
        Call(M.PUT, _DHW_VALUES, {"mode": "{dhw_mode}", "nextTime": "{until_local}"}),
        _bad("ForbiddenParameter"),
        f"{_DHW}test_put_rejected",
    ),
    Case(  # on the test system: the library's set_dhw_auto() (see O1)
        "dhw_set_dhw_auto",
        Call(M.PUT, _DHW_VALUES, {"status": "Scheduled", "mode": None}),
        Expect(S.BAD_REQUEST),
        f"{_DHW}test_set_dhw_auto_forbidden",
    ),
    Case(
        "dhw_mode_not_allowed",
        Call(M.PUT, _DHW_VALUES, {"mode": "Off"}),
        _bad("ThermostatModeNotAllowed"),
        f"{_DHW}test_put_rejected",
    ),
    Case(
        "dhw_invalid_mode",
        Call(M.PUT, _DHW_VALUES, {"mode": "Auto"}),
        _bad("InvalidInput"),
        f"{_DHW}test_put_rejected",
    ),
]

CASES: Final = GETS + PUTS
