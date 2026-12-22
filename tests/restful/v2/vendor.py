"""The vendor's v2 API: its endpoints, its conventions, and recorded responses.

The base URL is https://tccna.resideo.com/WebAPI/emea/api/v1 (URL_BASE_V2), and all
the endpoints below are relative to it, except the token's, which is off the host:
https://tccna.resideo.com/Auth/OAuth/Token (URL_CRED_V2). Both certificates are for
the hostname only (so not valid for its IP address).

  Entity    Method    Endpoint                                                       Tests
  --------  --------  -------------------------------------------------------------  ---------------
  token     POST      /Auth/OAuth/Token  (off the base URL)                          test_auth
  user      GET       /userAccount                                                   test_get
  location  GET       /location/installationInfo?userId={usr_id}&includeTemperatureControlSystems=True
                                                                                     test_get
            GET       /location/{loc_id}/installationInfo?includeTemperatureControlSystems=True
                                                                                     test_get_entity
            GET       /location/{loc_id}/status?includeTemperatureControlSystems=True
                                                                                     test_get
  gateway   GET       /gateway/{gwy_id}/installationInfo?includeTemperatureControlSystems=True
                                                                                     test_get_entity
            GET       /gateway/{gwy_id}/status?includeTemperatureControlSystems=True test_get_entity
  TCS       GET       /temperatureControlSystem/{tcs_id}/installationInfo            test_get_entity
            GET       /temperatureControlSystem/{tcs_id}/status                      test_get_entity
            PUT       /temperatureControlSystem/{tcs_id}/mode                        test_tcs_put
  zone      GET       /temperatureZone/{zon_id}/installationInfo                     test_get_entity
            GET       /temperatureZone/{zon_id}/status                               test_get_entity
            PUT       /temperatureZone/{zon_id}/heatSetpoint                         test_zone_put
            GET, PUT  /temperatureZone/{zon_id}/schedule                             test_schedule
  DHW       GET       /domesticHotWater/{dhw_id}/installationInfo                    test_get_entity
            GET       /domesticHotWater/{dhw_id}/status                              test_get_entity
            PUT       /domesticHotWater/{dhw_id}/state                               test_dhw_put
            GET, PUT  /domesticHotWater/{dhw_id}/schedule                            test_schedule
  task      GET       /commTasks?commTaskId={tsk_id}                                 test_comm_task

The API is regular:
- every entity has an installationInfo endpoint (its config) and a status endpoint (its
  state); those of a TCS always include those of its zones (and DHW), but those of a
  location or gateway include those of its TCSs if (and only if)
  includeTemperatureControlSystems=True
- each entity's installationInfo (or status) is the same object as is nested within that
  of its parent (e.g. a TCS's is as found within its gateway's)
- a GET is 200 (OK), and a PUT is 201 (Created), with the id of a comm task
- the response's keys are camelCase, but the path & query keys of a URL, and the keys &
  enum values of a request, are case-insensitive (but not snake_case: e.g. the enum
  value "permanentoverride" is accepted, "permanent_override" is not)

And its errors are regular:
- a failed request is answered with a list of errors, each with a code and a message
  (and sometimes a parameterName), e.g.:
    [{"code": "Unauthorized", "message": "You are not allowed to perform this action."}]
- an id that is not the user's (whether or not it exists, e.g. a deleted zone's) is a
  401 (Unauthorized), for every URL, GET or PUT; an id that is the user's, but of
  another type of entity, is a 400 (e.g. DHWNotFound); an id that is not numeric is a
  400 (InvalidInput, "Request was bad formatted or cannot find required ID parameter in
  the URL.")
- a bad (or expired) access token is a 401 too, but with a different message:
    [{"code": "Unauthorized", "message": "Unauthorized."}]
- an unknown path is a 404 whose body is HTML, not JSON; a known path without its
  required query key (e.g. userId) is a 404 whose body is JSON:
    {"message": "No HTTP resource was found that matches the request URI '...'."}
- a GET of a PUT-only URL is a 405 (Method Not Allowed), whose body is JSON:
    {"message": "The requested resource does not support http method 'GET'."}
  except for a zone's heatSetpoint, which is a 404 (HTML), as if it does not exist

The responses below are typed as the schema modules' Tcc*T TypedDicts, so that mypy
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

from evohomeasync2.schemas.account import TCC_GET_USR_ACCOUNT, TCC_TASK_RESPONSE
from evohomeasync2.schemas.config import (
    TCC_GET_DHW_CONFIG,
    TCC_GET_GWY_CONFIG,
    TCC_GET_LOC_CONFIG,
    TCC_GET_TCS_CONFIG,
    TCC_GET_USR_LOCATIONS,
    TCC_GET_ZON_CONFIG,
)
from evohomeasync2.schemas.const import (
    TccDayOfWeek,
    TccDhwState,
    TccFaultType,
    TccLocationType,
    TccSystemMode,
    TccTcsModelType,
    TccTimingMode,
    TccZoneMode,
    TccZoneModelType,
    TccZoneType,
)
from evohomeasync2.schemas.schedule import TCC_GET_DHW_SCHEDULE, TCC_GET_ZON_SCHEDULE
from evohomeasync2.schemas.status import (
    TCC_GET_DHW_STATUS,
    TCC_GET_GWY_STATUS,
    TCC_GET_LOC_STATUS,
    TCC_GET_TCS_STATUS,
    TCC_GET_ZON_STATUS,
)
from tests.restful.cases import Call, Case, Expect

if TYPE_CHECKING:
    from evohomeasync2.schemas.account import (
        TccOAuthTokenResponseT,
        TccUsrAccountResponseT,
    )
    from evohomeasync2.schemas.config import TccLocConfigResponseT
    from evohomeasync2.schemas.schedule import (
        TccDhwDailySchedulesT,
        TccZonDailySchedulesT,
    )
    from evohomeasync2.schemas.status import TccLocStatusResponseT


# the body of a 404 (Not Found) of an unknown path: it is HTML (from IIS), not JSON
# provenance: the old tests_rf (its comments), abridged
HTML_NOT_FOUND: Final = (
    '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" ...>'
    "<html><head><title>404 - File or directory not found.</title></head>"
    "<body>...</body></html>"
)


# the ids of the (redacted) user and their entities
USR_ID: Final = "2000001"
LOC_ID: Final = "2000010"
GWY_ID: Final = "2000020"
TCS_ID: Final = "2000030"
ZON_ID: Final = "2000041"  # the first zone: the one under test
ZON_ID_2: Final = "2000042"
DHW_ID: Final = "2000050"

# an id that is not the user's (the vendor does not say if it exists: either is a 401)
NOT_THE_USERS_ID: Final = "1234567"


# GET /userAccount
# provenance: tests/fixtures_v2/default/user_account.json (redacted)
USR_ACCOUNT: Final[TccUsrAccountResponseT] = {
    "userId": USR_ID,
    "username": "username@email.com",
    "firstname": "John",
    "lastname": "Smith",
    "streetAddress": "1 Main Street",
    "city": "London",
    "postcode": "E1 1AA",
    "country": "UnitedKingdom",
    "language": "enGB",
}


# GET /location/installationInfo?userId={USR_ID}&includeTemperatureControlSystems=True
# provenance: the old tests_rf/faked_server/const.py (MOCK_FULL_CONFIG, of the test
# system, with its 9 zones cut to 2), and tests/fixtures_v2/default (for its DHW)
# (redacted)
USR_LOCATIONS: Final[list[TccLocConfigResponseT]] = [
    {
        "locationInfo": {
            "locationId": LOC_ID,
            "name": "My Home",
            "streetAddress": "1 Main Street",
            "city": "London",
            "country": "UnitedKingdom",
            "postcode": "E1 1AA",
            "locationType": TccLocationType.RESIDENTIAL,
            "useDaylightSaveSwitching": True,
            "timeZone": {
                "timeZoneId": "GMTStandardTime",
                "displayName": "(UTC+00:00) Dublin, Edinburgh, Lisbon, London",
                "offsetMinutes": 0,
                "currentOffsetMinutes": 0,
                "supportsDaylightSaving": True,
            },
            "locationOwner": {
                "userId": USR_ID,
                "username": "username@email.com",
                "firstname": "John",
                "lastname": "Smith",
            },
        },
        "gateways": [
            {
                "gatewayInfo": {
                    "gatewayId": GWY_ID,
                    "mac": "00D02DEE0000",
                    "crc": "0000",
                    "isWiFi": False,
                },
                "temperatureControlSystems": [
                    {
                        "systemId": TCS_ID,
                        "modelType": TccTcsModelType.EVO_TOUCH,
                        "zones": [
                            {
                                "zoneId": ZON_ID,
                                "modelType": TccZoneModelType.HEATING_ZONE,
                                "setpointCapabilities": {
                                    "maxHeatSetpoint": 35.0,
                                    "minHeatSetpoint": 5.0,
                                    "valueResolution": 0.5,
                                    "canControlHeat": True,
                                    "canControlCool": False,
                                    "allowedSetpointModes": [
                                        TccZoneMode.PERMANENT_OVERRIDE,
                                        TccZoneMode.FOLLOW_SCHEDULE,
                                        TccZoneMode.TEMPORARY_OVERRIDE,
                                    ],
                                    "maxDuration": "1.00:00:00",
                                    "timingResolution": "00:10:00",
                                },
                                "scheduleCapabilities": {
                                    "maxSwitchpointsPerDay": 6,
                                    "minSwitchpointsPerDay": 1,
                                    "timingResolution": "00:10:00",
                                    "setpointValueResolution": 0.5,
                                },
                                "name": "Main Room",
                                "zoneType": TccZoneType.RADIATOR_ZONE,
                            },
                            {
                                "zoneId": ZON_ID_2,
                                "modelType": TccZoneModelType.HEATING_ZONE,
                                "setpointCapabilities": {
                                    "maxHeatSetpoint": 35.0,
                                    "minHeatSetpoint": 5.0,
                                    "valueResolution": 0.5,
                                    "canControlHeat": True,
                                    "canControlCool": False,
                                    "allowedSetpointModes": [
                                        TccZoneMode.PERMANENT_OVERRIDE,
                                        TccZoneMode.FOLLOW_SCHEDULE,
                                        TccZoneMode.TEMPORARY_OVERRIDE,
                                    ],
                                    "maxDuration": "1.00:00:00",
                                    "timingResolution": "00:10:00",
                                },
                                "scheduleCapabilities": {
                                    "maxSwitchpointsPerDay": 6,
                                    "minSwitchpointsPerDay": 1,
                                    "timingResolution": "00:10:00",
                                    "setpointValueResolution": 0.5,
                                },
                                "name": "Front Room",
                                "zoneType": TccZoneType.RADIATOR_ZONE,
                            },
                        ],
                        "dhw": {
                            "dhwId": DHW_ID,
                            "dhwStateCapabilitiesResponse": {
                                "allowedStates": [TccDhwState.ON, TccDhwState.OFF],
                                "allowedModes": [
                                    TccZoneMode.FOLLOW_SCHEDULE,
                                    TccZoneMode.PERMANENT_OVERRIDE,
                                    TccZoneMode.TEMPORARY_OVERRIDE,
                                ],
                                "maxDuration": "1.00:00:00",
                                "timingResolution": "00:10:00",
                            },
                            "scheduleCapabilitiesResponse": {
                                "maxSwitchpointsPerDay": 6,
                                "minSwitchpointsPerDay": 1,
                                "timingResolution": "00:10:00",
                            },
                        },
                        "allowedSystemModes": [
                            {
                                "systemMode": TccSystemMode.AUTO,
                                "canBePermanent": True,
                                "canBeTemporary": False,
                            },
                            {
                                "systemMode": TccSystemMode.AUTO_WITH_ECO,
                                "canBePermanent": True,
                                "canBeTemporary": True,
                                "maxDuration": "1.00:00:00",
                                "timingResolution": "01:00:00",
                                "timingMode": TccTimingMode.DURATION,
                            },
                            {
                                "systemMode": TccSystemMode.AUTO_WITH_RESET,
                                "canBePermanent": True,
                                "canBeTemporary": False,
                            },
                            {
                                "systemMode": TccSystemMode.AWAY,
                                "canBePermanent": True,
                                "canBeTemporary": True,
                                "maxDuration": "99.00:00:00",
                                "timingResolution": "1.00:00:00",
                                "timingMode": TccTimingMode.PERIOD,
                            },
                            {
                                "systemMode": TccSystemMode.DAY_OFF,
                                "canBePermanent": True,
                                "canBeTemporary": True,
                                "maxDuration": "99.00:00:00",
                                "timingResolution": "1.00:00:00",
                                "timingMode": TccTimingMode.PERIOD,
                            },
                            {
                                "systemMode": TccSystemMode.HEATING_OFF,
                                "canBePermanent": True,
                                "canBeTemporary": False,
                            },
                            {
                                "systemMode": TccSystemMode.CUSTOM,
                                "canBePermanent": True,
                                "canBeTemporary": True,
                                "maxDuration": "99.00:00:00",
                                "timingResolution": "1.00:00:00",
                                "timingMode": TccTimingMode.PERIOD,
                            },
                        ],
                    }
                ],
            }
        ],
    }
]


# GET /location/{LOC_ID}/status?includeTemperatureControlSystems=True
# provenance: the old tests_rf/faked_server/const.py (MOCK_LOCN_STATUS, with its 9
# zones cut to 2), and tests/fixtures_v2/default/status_2738909.json (for its DHW)
# (redacted)
LOC_STATUS: Final[TccLocStatusResponseT] = {
    "locationId": LOC_ID,
    "gateways": [
        {
            "gatewayId": GWY_ID,
            "temperatureControlSystems": [
                {
                    "systemId": TCS_ID,
                    "zones": [
                        {
                            "zoneId": ZON_ID,
                            "temperatureStatus": {
                                "temperature": 19.5,
                                "isAvailable": True,
                            },
                            "activeFaults": [],
                            "setpointStatus": {
                                "targetHeatTemperature": 17.0,
                                "setpointMode": TccZoneMode.FOLLOW_SCHEDULE,
                            },
                            "name": "Main Room",
                        },
                        {
                            "zoneId": ZON_ID_2,
                            "temperatureStatus": {"isAvailable": False},
                            "activeFaults": [
                                {
                                    "faultType": TccFaultType.ZON_S_CL,
                                    "since": "2023-10-09T01:45:04",
                                }
                            ],
                            "setpointStatus": {
                                "targetHeatTemperature": 21.5,
                                "setpointMode": TccZoneMode.TEMPORARY_OVERRIDE,
                                "until": "2026-11-13T18:00:00Z",
                            },
                            "name": "Front Room",
                        },
                    ],
                    "dhw": {
                        "dhwId": DHW_ID,
                        "temperatureStatus": {"temperature": 55.0, "isAvailable": True},
                        "stateStatus": {
                            "state": TccDhwState.OFF,
                            "mode": TccZoneMode.FOLLOW_SCHEDULE,
                        },
                        "activeFaults": [],
                    },
                    "activeFaults": [],
                    "systemModeStatus": {
                        "mode": TccSystemMode.AUTO,
                        "isPermanent": True,
                    },
                }
            ],
            "activeFaults": [],
        }
    ],
}


# GET /location/{LOC_ID}/status?includeTemperatureControlSystems=True (another time)
# provenance: as LOC_STATUS, but with each entity overridden (the TCS until midnight, a
# zone permanently, the DHW temporarily), and a gateway fault as seen by the old
# tests_rf/test_v2_urls.py (its since is fractional and TZ-naive) (redacted)
LOC_STATUS_OVERRIDDEN: Final[TccLocStatusResponseT] = {
    "locationId": LOC_ID,
    "gateways": [
        {
            "gatewayId": GWY_ID,
            "temperatureControlSystems": [
                {
                    "systemId": TCS_ID,
                    "zones": [
                        {
                            "zoneId": ZON_ID,
                            "temperatureStatus": {
                                "temperature": 20.5,
                                "isAvailable": True,
                            },
                            "activeFaults": [],
                            "setpointStatus": {
                                "targetHeatTemperature": 21.0,
                                "setpointMode": TccZoneMode.PERMANENT_OVERRIDE,
                            },
                            "name": "Main Room",
                        },
                        {
                            "zoneId": ZON_ID_2,
                            "temperatureStatus": {"isAvailable": False},
                            "activeFaults": [
                                {
                                    "faultType": TccFaultType.ZON_S_CL,
                                    "since": "2023-10-09T01:45:04",
                                }
                            ],
                            "setpointStatus": {
                                "targetHeatTemperature": 17.0,
                                "setpointMode": TccZoneMode.FOLLOW_SCHEDULE,
                            },
                            "name": "Front Room",
                        },
                    ],
                    "dhw": {
                        "dhwId": DHW_ID,
                        "temperatureStatus": {"temperature": 55.0, "isAvailable": True},
                        "stateStatus": {
                            "state": TccDhwState.ON,
                            "mode": TccZoneMode.TEMPORARY_OVERRIDE,
                            "until": "2026-11-13T18:00:00Z",
                        },
                        "activeFaults": [],
                    },
                    "activeFaults": [],
                    "systemModeStatus": {
                        "mode": TccSystemMode.AWAY,
                        "isPermanent": False,
                        "timeUntil": "2026-11-15T00:00:00Z",
                    },
                }
            ],
            "activeFaults": [
                {
                    "faultType": TccFaultType.GWY_X_CL,
                    "since": "2025-02-23T22:34:25.04",
                }
            ],
        }
    ],
}


# The installationInfo (and status) of each entity is the same object as is nested
# within that of its parent: so these are taken from the location's (see above)

# GET /location/{LOC_ID}/installationInfo?includeTemperatureControlSystems=True
LOC_CONFIG: Final = USR_LOCATIONS[0]

# GET /gateway/{GWY_ID}/installationInfo?includeTemperatureControlSystems=True
GWY_CONFIG: Final = LOC_CONFIG["gateways"][0]

# GET /gateway/{GWY_ID}/status?includeTemperatureControlSystems=True
GWY_STATUS: Final = LOC_STATUS["gateways"][0]

# GET /temperatureControlSystem/{TCS_ID}/installationInfo (it always has its zones)
TCS_CONFIG: Final = GWY_CONFIG["temperatureControlSystems"][0]

# GET /temperatureControlSystem/{TCS_ID}/status (it always has its zones)
TCS_STATUS: Final = GWY_STATUS["temperatureControlSystems"][0]

# GET /temperatureZone/{ZON_ID}/installationInfo
ZON_CONFIG: Final = TCS_CONFIG["zones"][0]

# GET /temperatureZone/{ZON_ID}/status
ZON_STATUS: Final = TCS_STATUS["zones"][0]

# GET /domesticHotWater/{DHW_ID}/installationInfo
DHW_CONFIG: Final = TCS_CONFIG["dhw"]

# GET /domesticHotWater/{DHW_ID}/status
DHW_STATUS: Final = TCS_STATUS["dhw"]


# Without includeTemperatureControlSystems=True, a location's (or a gateway's)
# installationInfo and status omit its TCSs (there is no TypedDict for these)
# provenance: the old tests_rf/test_v2_urls.py (which asserted their keys)

# GET /gateway/{GWY_ID}/installationInfo (its only key is gatewayInfo)
GWY_CONFIG_SANS_TCSS: Final[dict[str, object]] = {
    "gatewayInfo": GWY_CONFIG["gatewayInfo"],
}

# GET /gateway/{GWY_ID}/status (its only keys are gatewayId and activeFaults)
GWY_STATUS_SANS_TCSS: Final[dict[str, object]] = {
    "gatewayId": GWY_ID,
    "activeFaults": [],
}

# GET /location/{LOC_ID}/installationInfo
LOC_CONFIG_SANS_TCSS: Final[dict[str, object]] = {
    "locationInfo": LOC_CONFIG["locationInfo"],
    "gateways": [GWY_CONFIG_SANS_TCSS],
}

# GET /location/{LOC_ID}/status
LOC_STATUS_SANS_TCSS: Final[dict[str, object]] = {
    "locationId": LOC_ID,
    "gateways": [GWY_STATUS_SANS_TCSS],
}


# GET /temperatureZone/{ZON_ID}/schedule
# provenance: the old tests_rf/faked_server/const.py (MOCK_SCHEDULE_ZONE)
ZON_SCHEDULE: Final[TccZonDailySchedulesT] = {
    "dailySchedules": [
        {
            "dayOfWeek": TccDayOfWeek.MONDAY,
            "switchpoints": [
                {"heatSetpoint": 19.0, "timeOfDay": "06:30:00"},
                {"heatSetpoint": 18.0, "timeOfDay": "08:00:00"},
                {"heatSetpoint": 18.5, "timeOfDay": "17:00:00"},
                {"heatSetpoint": 14.9, "timeOfDay": "21:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.TUESDAY,
            "switchpoints": [
                {"heatSetpoint": 19.0, "timeOfDay": "06:30:00"},
                {"heatSetpoint": 18.0, "timeOfDay": "08:00:00"},
                {"heatSetpoint": 18.5, "timeOfDay": "17:00:00"},
                {"heatSetpoint": 14.9, "timeOfDay": "21:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.WEDNESDAY,
            "switchpoints": [
                {"heatSetpoint": 19.0, "timeOfDay": "06:30:00"},
                {"heatSetpoint": 18.0, "timeOfDay": "08:00:00"},
                {"heatSetpoint": 18.5, "timeOfDay": "17:00:00"},
                {"heatSetpoint": 14.9, "timeOfDay": "21:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.THURSDAY,
            "switchpoints": [
                {"heatSetpoint": 19.0, "timeOfDay": "06:30:00"},
                {"heatSetpoint": 18.0, "timeOfDay": "08:00:00"},
                {"heatSetpoint": 18.5, "timeOfDay": "17:00:00"},
                {"heatSetpoint": 14.9, "timeOfDay": "21:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.FRIDAY,
            "switchpoints": [
                {"heatSetpoint": 19.0, "timeOfDay": "06:30:00"},
                {"heatSetpoint": 18.0, "timeOfDay": "08:00:00"},
                {"heatSetpoint": 18.5, "timeOfDay": "17:00:00"},
                {"heatSetpoint": 14.9, "timeOfDay": "21:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.SATURDAY,
            "switchpoints": [
                {"heatSetpoint": 19.0, "timeOfDay": "07:30:00"},
                {"heatSetpoint": 18.5, "timeOfDay": "11:00:00"},
                {"heatSetpoint": 14.9, "timeOfDay": "21:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.SUNDAY,
            "switchpoints": [
                {"heatSetpoint": 19.0, "timeOfDay": "07:30:00"},
                {"heatSetpoint": 18.5, "timeOfDay": "11:00:00"},
                {"heatSetpoint": 14.9, "timeOfDay": "21:30:00"},
            ],
        },
    ]
}


# GET /domesticHotWater/{DHW_ID}/schedule
# provenance: the old tests_rf/faked_server/const.py (MOCK_SCHEDULE_DHW, with 6
# switchpoints a day cut to 4)
DHW_SCHEDULE: Final[TccDhwDailySchedulesT] = {
    "dailySchedules": [
        {
            "dayOfWeek": TccDayOfWeek.MONDAY,
            "switchpoints": [
                {"dhwState": TccDhwState.ON, "timeOfDay": "06:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "08:30:00"},
                {"dhwState": TccDhwState.ON, "timeOfDay": "16:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "22:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.TUESDAY,
            "switchpoints": [
                {"dhwState": TccDhwState.ON, "timeOfDay": "06:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "08:30:00"},
                {"dhwState": TccDhwState.ON, "timeOfDay": "16:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "22:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.WEDNESDAY,
            "switchpoints": [
                {"dhwState": TccDhwState.ON, "timeOfDay": "06:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "08:30:00"},
                {"dhwState": TccDhwState.ON, "timeOfDay": "16:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "22:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.THURSDAY,
            "switchpoints": [
                {"dhwState": TccDhwState.ON, "timeOfDay": "06:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "08:30:00"},
                {"dhwState": TccDhwState.ON, "timeOfDay": "16:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "22:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.FRIDAY,
            "switchpoints": [
                {"dhwState": TccDhwState.ON, "timeOfDay": "06:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "08:30:00"},
                {"dhwState": TccDhwState.ON, "timeOfDay": "16:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "22:30:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.SATURDAY,
            "switchpoints": [
                {"dhwState": TccDhwState.ON, "timeOfDay": "06:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "09:30:00"},
                {"dhwState": TccDhwState.ON, "timeOfDay": "16:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "23:00:00"},
            ],
        },
        {
            "dayOfWeek": TccDayOfWeek.SUNDAY,
            "switchpoints": [
                {"dhwState": TccDhwState.ON, "timeOfDay": "06:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "09:30:00"},
                {"dhwState": TccDhwState.ON, "timeOfDay": "16:30:00"},
                {"dhwState": TccDhwState.OFF, "timeOfDay": "23:00:00"},
            ],
        },
    ]
}


# provenance: the old tests_rf/test_v2_urls_cred.py (probed 2024-ish; scope is optional)
TOKEN: Final[TccOAuthTokenResponseT] = {
    "access_token": "HojUMRvmn...",
    "token_type": "bearer",
    "expires_in": 1799,
    "refresh_token": "vdBdHjxK...",
    "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
}


# The cases: each request (as the client makes it, or a probe), and the vendor's answer
# (see tests/restful/cases.py): tests/vendor replays them all against its servers

INC_TCS: Final = "includeTemperatureControlSystems=True"

UNAUTHORIZED: Final = Expect(S.UNAUTHORIZED, code="Unauthorized")
NOT_FOUND_HTML: Final = Expect(S.NOT_FOUND, html=True)
NOT_FOUND_JSON: Final = Expect(S.NOT_FOUND)
NOT_ALLOWED: Final = Expect(S.METHOD_NOT_ALLOWED)
SERVER_ERROR: Final = Expect(S.INTERNAL_SERVER_ERROR)
TASK: Final = Expect(S.CREATED, schema=TCC_TASK_RESPONSE)


def _bad(code: str) -> Expect:
    return Expect(S.BAD_REQUEST, code=code)


_GET: Final = "test_get.py::"
_ENT: Final = "test_get_entity.py::"
_SCH: Final = "test_schedule.py::"
_TSK: Final = "test_comm_task.py::"
_TCS: Final = "test_tcs_put.py::"
_ZON: Final = "test_zone_put.py::"
_DHW: Final = "test_dhw_put.py::"

_TCS_MODE: Final = "temperatureControlSystem/{tcs}/mode"
_ZON_MODE: Final = "temperatureZone/{zon}/heatSetpoint"
_DHW_MODE: Final = "domesticHotWater/{dhw}/state"

GETS: Final[list[Case]] = [
    # the config & status of each entity
    Case(
        "usr_account",
        Call(M.GET, "userAccount"),
        Expect(S.OK, schema=TCC_GET_USR_ACCOUNT),
        f"{_GET}test_setup",
    ),
    Case(
        "usr_locations",
        Call(M.GET, f"location/installationInfo?userId={{usr}}&{INC_TCS}"),
        Expect(S.OK, schema=TCC_GET_USR_LOCATIONS),
        f"{_GET}test_setup",
    ),
    Case(
        "usr_locations_sans_tcss",
        Call(M.GET, "location/installationInfo?userId={usr}"),
        Expect(S.OK, absent="temperatureControlSystems"),
    ),
    Case(
        "loc_config",
        Call(M.GET, f"location/{{loc}}/installationInfo?{INC_TCS}"),
        Expect(S.OK, schema=TCC_GET_LOC_CONFIG),
        f"{_ENT}test_get",
    ),
    Case(
        "loc_config_sans_tcss",
        Call(M.GET, "location/{loc}/installationInfo"),
        Expect(S.OK, absent="temperatureControlSystems"),
        f"{_ENT}test_get_sans_tcss",
    ),
    Case(
        "loc_status",
        Call(M.GET, f"location/{{loc}}/status?{INC_TCS}"),
        Expect(S.OK, schema=TCC_GET_LOC_STATUS),
        f"{_GET}test_get_status",
    ),
    Case(
        "loc_status_sans_tcss",
        Call(M.GET, "location/{loc}/status"),
        Expect(S.OK, absent="temperatureControlSystems"),
        f"{_ENT}test_get_sans_tcss",
    ),
    Case(
        "gwy_config",
        Call(M.GET, f"gateway/{{gwy}}/installationInfo?{INC_TCS}"),
        Expect(S.OK, schema=TCC_GET_GWY_CONFIG),
        f"{_ENT}test_get",
    ),
    Case(
        "gwy_config_sans_tcss",
        Call(M.GET, "gateway/{gwy}/installationInfo"),
        Expect(S.OK, absent="temperatureControlSystems"),
        f"{_ENT}test_get_sans_tcss",
    ),
    Case(
        "gwy_status",
        Call(M.GET, f"gateway/{{gwy}}/status?{INC_TCS}"),
        Expect(S.OK, schema=TCC_GET_GWY_STATUS),
        f"{_ENT}test_get",
    ),
    Case(
        "gwy_status_sans_tcss",
        Call(M.GET, "gateway/{gwy}/status"),
        Expect(S.OK, absent="temperatureControlSystems"),
        f"{_ENT}test_get_sans_tcss",
    ),
    Case(
        "tcs_config",
        Call(M.GET, "temperatureControlSystem/{tcs}/installationInfo"),
        Expect(S.OK, schema=TCC_GET_TCS_CONFIG),
        f"{_ENT}test_get",
    ),
    Case(
        "tcs_status",
        Call(M.GET, "temperatureControlSystem/{tcs}/status"),
        Expect(S.OK, schema=TCC_GET_TCS_STATUS),
        f"{_ENT}test_get",
    ),
    Case(
        "zon_config",
        Call(M.GET, "temperatureZone/{zon}/installationInfo"),
        Expect(S.OK, schema=TCC_GET_ZON_CONFIG),
        f"{_ENT}test_get",
    ),
    Case(
        "zon_status",
        Call(M.GET, "temperatureZone/{zon}/status"),
        Expect(S.OK, schema=TCC_GET_ZON_STATUS),
        f"{_ENT}test_get",
    ),
    Case(
        "zon_schedule",
        Call(M.GET, "temperatureZone/{zon}/schedule"),
        Expect(S.OK, schema=TCC_GET_ZON_SCHEDULE),
        f"{_SCH}test_zone_get_schedule",
    ),
    Case(
        "dhw_config",
        Call(M.GET, "domesticHotWater/{dhw}/installationInfo"),
        Expect(S.OK, schema=TCC_GET_DHW_CONFIG),
        f"{_ENT}test_get",
    ),
    Case(
        "dhw_status",
        Call(M.GET, "domesticHotWater/{dhw}/status"),
        Expect(S.OK, schema=TCC_GET_DHW_STATUS),
        f"{_ENT}test_get",
    ),
    Case(
        "dhw_schedule",
        Call(M.GET, "domesticHotWater/{dhw}/schedule"),
        Expect(S.OK, schema=TCC_GET_DHW_SCHEDULE),
        f"{_SCH}test_dhw_get_schedule",
    ),
    # an unknown path, or a known path without its required query key
    Case(
        "unknown_path",
        Call(M.GET, "userXxxxxxx"),
        NOT_FOUND_HTML,
        f"{_GET}test_get_unknown_path",
    ),
    Case(
        "no_user_id",
        Call(M.GET, "location/installationInfo?xxxxXx=xxxxxxx"),
        NOT_FOUND_JSON,
        f"{_GET}test_get_without_query_key",
    ),
    Case("loc_no_verb", Call(M.GET, "location/{loc}"), NOT_FOUND_HTML),
    Case("loc_bad_verb", Call(M.GET, "location/{loc}/xxxxxxx"), NOT_FOUND_HTML),
    # an id that is not the user's (whether or not it exists)
    Case(
        "usr_locations_not_the_users",
        Call(M.GET, f"location/installationInfo?userId={NOT_THE_USERS_ID}&{INC_TCS}"),
        UNAUTHORIZED,
        f"{_GET}test_get_not_the_users",
    ),
    Case(
        "loc_config_not_the_users",
        Call(M.GET, f"location/{NOT_THE_USERS_ID}/installationInfo?{INC_TCS}"),
        UNAUTHORIZED,
    ),
    Case(  # e.g. a location that the user has since deleted
        "loc_status_not_the_users",
        Call(M.GET, f"location/{NOT_THE_USERS_ID}/status?{INC_TCS}"),
        UNAUTHORIZED,
        f"{_GET}test_get_status_location_inaccessible",
    ),
    Case(
        "tcs_status_not_the_users",
        Call(M.GET, f"temperatureControlSystem/{NOT_THE_USERS_ID}/status"),
        UNAUTHORIZED,
    ),
    Case(
        "zon_status_not_the_users",
        Call(M.GET, f"temperatureZone/{NOT_THE_USERS_ID}/status"),
        UNAUTHORIZED,
    ),
    Case(
        "zon_schedule_not_the_users",
        Call(M.GET, f"temperatureZone/{NOT_THE_USERS_ID}/schedule"),
        UNAUTHORIZED,
        f"{_SCH}test_get_schedule_not_the_users",
    ),
    Case(
        "dhw_status_not_the_users",
        Call(M.GET, f"domesticHotWater/{NOT_THE_USERS_ID}/status"),
        UNAUTHORIZED,
    ),
    Case(
        "dhw_schedule_not_the_users",
        Call(M.GET, f"domesticHotWater/{NOT_THE_USERS_ID}/schedule"),
        UNAUTHORIZED,
    ),
    # an id that is not numeric
    Case(
        "usr_locations_not_numeric",
        Call(M.GET, "location/installationInfo?userId=xxxxxxx"),
        Expect(S.BAD_REQUEST),
    ),
    Case(
        "loc_status_not_numeric",
        Call(M.GET, "location/xxxxxxx/status"),
        Expect(S.BAD_REQUEST),
    ),
    # an id that is the user's, but of another type of entity
    Case(
        "zon_status_of_tcs",
        Call(M.GET, "temperatureZone/{tcs}/status"),
        _bad("TemperatureZoneNotFound"),
        f"{_ENT}test_get_id_of_another_type",
    ),
    Case(
        "zon_schedule_of_tcs",
        Call(M.GET, "temperatureZone/{tcs}/schedule"),
        _bad("ScheduleNotFound"),
        f"{_SCH}test_zone_get_schedule_not_found",
    ),
    Case(
        "dhw_status_of_zon",
        Call(M.GET, "domesticHotWater/{zon}/status"),
        _bad("DHWNotFound"),
        f"{_ENT}test_get_id_of_another_type",
    ),
    Case(
        "dhw_schedule_of_zon",
        Call(M.GET, "domesticHotWater/{zon}/schedule"),
        _bad("DHWNotFound"),
        f"{_SCH}test_dhw_get_schedule_not_found",
    ),
    # the wrong method (a GET of a PUT-only URL, or vice versa)
    Case("tcs_mode", Call(M.GET, _TCS_MODE), NOT_ALLOWED),
    Case(  # not a 405, unlike the others
        "zon_heat_setpoint", Call(M.GET, _ZON_MODE), NOT_FOUND_HTML
    ),
    Case("dhw_state", Call(M.GET, _DHW_MODE), NOT_ALLOWED),
    Case("put_usr_account", Call(M.PUT, "userAccount", json={}), NOT_ALLOWED),
    Case(
        "put_loc_status",
        Call(M.PUT, f"location/{{loc}}/status?{INC_TCS}", json={}),
        NOT_ALLOWED,
    ),
    Case(
        "put_dhw_status",
        Call(M.PUT, "domesticHotWater/{dhw}/status", json={}),
        NOT_ALLOWED,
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
        _bad("ParameterIsMissing"),
        f"{_TSK}test_get_state_of_empty_id",
    ),
    Case(
        "task_no_id",
        Call(M.GET, "commTasks"),
        NOT_FOUND_JSON,
        f"{_TSK}test_get_without_id",
    ),
]

PUTS: Final[list[Case]] = [
    # a TCS's mode
    Case(
        "tcs_away_temporary",
        Call(
            M.PUT,
            _TCS_MODE,
            {"systemMode": "Away", "permanent": False, "timeUntil": "{until}"},
        ),
        TASK,
        f"{_TCS}test_put_mode_temporary",
    ),
    Case(
        "tcs_auto",
        Call(M.PUT, _TCS_MODE, {"systemMode": "Auto", "permanent": True}),
        TASK,
        f"{_TCS}test_put_mode_permanent",
    ),
    Case(
        "tcs_until_time",
        Call(
            M.PUT,
            _TCS_MODE,
            {"systemMode": "Away", "permanent": False, "untilTime": "{until}"},
        ),
        _bad("SystemModeChangeTimeUntilNotSet"),
        f"{_TCS}test_put_mode_rejected",
    ),
    Case(
        "tcs_empty",
        Call(M.PUT, _TCS_MODE, {}),
        _bad("ParameterIsMissing"),
        f"{_TCS}test_put_mode_rejected",
    ),
    Case(
        "tcs_invalid_mode",
        Call(M.PUT, _TCS_MODE, {"systemMode": "xxxxx", "permanent": True}),
        _bad("InvalidInput"),
        f"{_TCS}test_put_mode_rejected",
    ),
    Case(
        "tcs_cool",
        Call(M.PUT, _TCS_MODE, {"systemMode": "Cool", "permanent": True}),
        SERVER_ERROR,
        f"{_TCS}test_put_mode_not_the_tcss",
    ),
    Case(
        "tcs_not_the_users",
        Call(
            M.PUT,
            f"temperatureControlSystem/{NOT_THE_USERS_ID}/mode",
            {"systemMode": "Auto", "permanent": True},
        ),
        UNAUTHORIZED,
        f"{_TCS}test_put_mode_not_the_users",
    ),
    Case(
        "tcs_bad_verb",
        Call(
            M.PUT,
            "temperatureControlSystem/{tcs}/systemMode",
            {"systemMode": "Auto", "permanent": True},
        ),
        NOT_FOUND_HTML,
    ),
    # a zone's mode
    Case(
        "zon_temporary",
        Call(
            M.PUT,
            _ZON_MODE,
            {
                "setpointMode": "TemporaryOverride",
                "heatSetpointValue": 20.5,
                "timeUntil": "{until}",
            },
        ),
        TASK,
        f"{_ZON}test_put_mode",
    ),
    Case(
        "zon_permanent_pascal_case",
        Call(
            M.PUT,
            _ZON_MODE,
            {"setpointMode": "PermanentOverride", "HeatSetpointValue": 20.5},
        ),
        TASK,
    ),
    Case(
        "zon_follow_schedule",
        Call(M.PUT, _ZON_MODE, {"setpointMode": "FollowSchedule"}),
        TASK,
        f"{_ZON}test_put_mode",
    ),
    Case(
        "zon_no_value",
        Call(M.PUT, _ZON_MODE, {"setpointMode": "PermanentOverride"}),
        _bad("HeatSetpointChangeTargetTemperatureNotSet"),
        f"{_ZON}test_put_mode_rejected",
    ),
    Case(
        "zon_no_until",
        Call(
            M.PUT,
            _ZON_MODE,
            {"setpointMode": "TemporaryOverride", "heatSetpointValue": 19.5},
        ),
        _bad("HeatSetpointChangeTimeUntilNotSet"),
        f"{_ZON}test_put_mode_rejected",
    ),
    Case(
        "zon_until_time",
        Call(
            M.PUT,
            _ZON_MODE,
            {
                "setpointMode": "TemporaryOverride",
                "heatSetpointValue": 19.5,
                "untilTime": "{until}",
            },
        ),
        _bad("HeatSetpointChangeTimeUntilNotSet"),
    ),
    Case(  # lower case is recognised...
        "zon_lower_case",
        Call(M.PUT, _ZON_MODE, {"setpointMode": "permanentoverride"}),
        _bad("HeatSetpointChangeTargetTemperatureNotSet"),
    ),
    Case(  # ...but snake_case is not
        "zon_snake_case",
        Call(M.PUT, _ZON_MODE, {"setpointMode": "permanent_override"}),
        _bad("InvalidInput"),
    ),
    Case(
        "zon_advanced_override",
        Call(
            M.PUT,
            _ZON_MODE,
            {
                "setpointMode": "AdvancedOverride",
                "heatSetpointValue": 20.0,
                "timeUntil": "{until}",
            },
        ),
        _bad("InvalidInput"),
        f"{_ZON}test_put_mode_invalid_input",
    ),
    Case(
        "zon_mode_as_int",
        Call(
            M.PUT,
            _ZON_MODE,
            {"setpointMode": 4, "heatSetpointValue": 20.0, "timeUntil": "{until}"},
        ),
        SERVER_ERROR,
        f"{_ZON}test_put_mode_as_int",
    ),
    Case(
        "zon_vacation_hold",
        Call(
            M.PUT,
            _ZON_MODE,
            {
                "setpointMode": "VacationHold",
                "heatSetpointValue": 12.0,
                "timeUntil": "{until}",
            },
        ),
        Expect(S.CREATED, schema=TCC_TASK_RESPONSE, task="Failed"),
    ),
    Case(
        "zon_not_the_users",
        Call(
            M.PUT,
            f"temperatureZone/{NOT_THE_USERS_ID}/heatSetpoint",
            {"setpointMode": "FollowSchedule"},
        ),
        UNAUTHORIZED,
        f"{_ZON}test_put_mode_not_the_users",
    ),
    # a DHW's mode
    Case(
        "dhw_temporary",
        Call(
            M.PUT,
            _DHW_MODE,
            {"mode": "TemporaryOverride", "state": "On", "untilTime": "{until}"},
        ),
        TASK,
        f"{_DHW}test_put_mode",
    ),
    Case(
        "dhw_permanent_pascal_case",
        Call(M.PUT, _DHW_MODE, {"Mode": "PermanentOverride", "State": "Off"}),
        TASK,
    ),
    Case(
        "dhw_follow_schedule",
        Call(M.PUT, _DHW_MODE, {"mode": "FollowSchedule"}),
        TASK,
        f"{_DHW}test_put_mode",
    ),
    Case(
        "dhw_empty",
        Call(M.PUT, _DHW_MODE, {}),
        _bad("ParameterIsMissing"),
        f"{_DHW}test_put_mode_parameter_is_missing",
    ),
    Case(
        "dhw_swapped",
        Call(M.PUT, _DHW_MODE, {"state": "TemporaryOverride", "mode": "Off"}),
        _bad("InvalidInput"),
        f"{_DHW}test_put_mode_invalid_input",
    ),
    Case(
        "dhw_no_state",
        Call(M.PUT, _DHW_MODE, {"mode": "PermanentOverride"}),
        _bad("DHWStateNotSet"),
        f"{_DHW}test_put_mode_rejected",
    ),
    Case(
        "dhw_time_until",
        Call(
            M.PUT,
            _DHW_MODE,
            {"mode": "TemporaryOverride", "state": "On", "timeUntil": "{until}"},
        ),
        _bad("DHWUntilTimeNotSet"),
        f"{_DHW}test_put_mode_rejected",
    ),
    Case(
        "dhw_not_the_users",
        Call(
            M.PUT,
            f"domesticHotWater/{NOT_THE_USERS_ID}/state",
            {"mode": "FollowSchedule"},
        ),
        UNAUTHORIZED,
        f"{_DHW}test_put_mode_not_the_users",
    ),
    Case(
        "dhw_bad_verb",
        Call(M.PUT, "domesticHotWater/{dhw}/mode", {"mode": "FollowSchedule"}),
        NOT_FOUND_HTML,
    ),
    # a schedule (PUT as it was got: so a no-op)
    Case(
        "put_zon_schedule",
        Call(M.PUT, "temperatureZone/{zon}/schedule", "{zon_schedule}"),
        TASK,
        f"{_SCH}test_zone_set_schedule",
    ),
    Case(
        "put_zon_schedule_empty",
        Call(M.PUT, "temperatureZone/{zon}/schedule", {}),
        _bad("DayOfWeekMissing"),
        f"{_SCH}test_put_schedule_without_days",
    ),
    Case(  # without a body (i.e. null)
        "put_zon_schedule_null",
        Call(M.PUT, "temperatureZone/{zon}/schedule"),
        _bad("ParameterIsMissing"),
        f"{_SCH}test_put_schedule_null",
    ),
    Case(
        "put_zon_schedule_not_the_users",
        Call(M.PUT, f"temperatureZone/{NOT_THE_USERS_ID}/schedule", "{zon_schedule}"),
        UNAUTHORIZED,
        f"{_SCH}test_get_schedule_not_the_users",
    ),
    Case(
        "put_dhw_schedule",
        Call(M.PUT, "domesticHotWater/{dhw}/schedule", "{dhw_schedule}"),
        TASK,
        f"{_SCH}test_dhw_set_schedule",
    ),
]

CASES: Final = GETS + PUTS
