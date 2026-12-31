"""Schemas for the vendor's TCC v2 API - for GET account of User, etc.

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

from _evohome.helpers import Case, camel_to_snake, noop, redact

from .const import (
    OAUTH_ACCESS_TOKEN,
    OAUTH_EXPIRES_IN,
    OAUTH_REFRESH_TOKEN,
    OAUTH_SCOPE,
    OAUTH_TOKEN_TYPE,
    REGEX_TASK_ID,
    S2_CITY,
    S2_CODE,
    S2_COMMTASK_ID,
    S2_COUNTRY,
    S2_ERROR,
    S2_FIRSTNAME,
    S2_ID,
    S2_LANGUAGE,
    S2_LASTNAME,
    S2_MESSAGE,
    S2_PARAMETER_NAME,
    S2_POSTCODE,
    S2_STATE,
    S2_STREET_ADDRESS,
    S2_USER_ID,
    S2_USERNAME,
    TccCommTaskState,
)
from .helpers import extra_keys, factory_enum_or_str

if TYPE_CHECKING:
    from _evohome.helpers import Validator
    from evohomeasync2.schemas.const import TccFailureCode, TccOAuthError
    from evohomeasync2.typedefs import EvoCommTaskResponseT, EvoUsrAccountResponseT


#
# Vendor-native typed dicts for authentication URLs
# - this is the 'truth', as understood, for this undocumented API


# Successful Authentication requests respond with a token
class TccOAuthTokenResponseT(TypedDict):
    """Typed dict for responses from the vendor servers for successful authentication.

    This schema uses snake_case, unlike the RESTful API, which uses
    camelCase/PascalCase.
    """

    access_token: str
    expires_in: int
    refresh_token: str
    scope: NotRequired[str]  # "EMEA-V1-Basic EMEA-V1-Anonymous"
    token_type: str


def factory_post_oauth_token(
    _: Case = Case.VENDOR,
) -> Validator[TccOAuthTokenResponseT]:
    """Factory for the OAuth authorization response schema."""

    # NOTE: These keys are always in snake_case

    return vol.Schema(
        {
            vol.Required(OAUTH_ACCESS_TOKEN): vol.All(str, redact),
            vol.Required(OAUTH_EXPIRES_IN): int,  # seconds, usu. 1800 (or just under)
            vol.Required(OAUTH_REFRESH_TOKEN): vol.All(str, redact),
            vol.Optional(OAUTH_SCOPE): str,  # "EMEA-V1-Basic EMEA-V1-Anonymous"
            vol.Required(OAUTH_TOKEN_TYPE): str,
        }
    )


# Failed Authentication requests respond with an error
class TccOAuthErrorResponseT(TypedDict):
    """Typed dict for responses from the vendor servers for failed authentication."""

    error: TccOAuthError | str  # e.g. "invalid_grant"; enum is incomplete, so allow str


def factory_oauth_error_response(
    case: Case = Case.VENDOR,
) -> Validator[TccOAuthErrorResponseT]:
    """Factory for the OAuth error response schema (a failed authentication)."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    return vol.Schema(
        {
            vol.Required(fnc(S2_ERROR)): str,
        },
        extra=vol.PREVENT_EXTRA,
    )


#
# Vendor-native typed dicts for success/failure of authorization URLs
# - this is the 'truth', as understood, for this undocumented API


# Failed GETs / PUTs respond with a code/message structure
class TccFailureResponseT(TypedDict):
    """Typed dict for responses from the vendor servers for failed GETs / PUTs.

    A response is a list of these (one per error), e.g. a PUT of {} to a TCS's mode:
      [{"code": "ParameterIsMissing", "parameterName": "SystemMode", ...},
       {"code": "ParameterIsMissing", "parameterName": "Permanent", ...}]
    """

    code: TccFailureCode | str  # e.g. "InvalidInput"; enum is incomplete, so allow str
    parameterName: NotRequired[str]  # e.g. "SystemMode" (PascalCase), of some errors
    message: str


# Successful PUTs respond with a task ID
class TccTaskResponseT(TypedDict):
    """Typed dict for responses from the vendor servers for successful PUTs."""

    id: str  # {'id': '1668279943'}


def factory_task_response(case: Case = Case.VENDOR) -> Validator[TccTaskResponseT]:
    """Factory for the task response schema (a successful PUT)."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    return vol.Schema(
        {
            vol.Required(fnc(S2_ID)): vol.Match(REGEX_TASK_ID),
        },
        extra=vol.ALLOW_EXTRA,  # an extra key would otherwise fail a PUT that succeeded
    )


# GET /commTasks?commTaskId={task_id} responds with the state of that task
class TccCommTaskResponseT(TypedDict):
    """Typed dict for responses from the vendor servers for a comm task's state."""

    commtaskId: str  # '1668279943' (NOTE: not commTaskId)
    state: TccCommTaskState | str  # enum may be incomplete, so allow str


@overload
def factory_comm_task_response(
    case: Literal[Case.VENDOR] = ...,
) -> Validator[TccCommTaskResponseT]: ...


@overload
def factory_comm_task_response(
    case: Literal[Case.PYTHONIC],
) -> Validator[EvoCommTaskResponseT]: ...


@overload
def factory_comm_task_response(
    case: Case,
) -> Validator[TccCommTaskResponseT] | Validator[EvoCommTaskResponseT]: ...


def factory_comm_task_response(
    case: Case = Case.VENDOR,
) -> Validator[TccCommTaskResponseT] | Validator[EvoCommTaskResponseT]:
    """Factory for the comm task response schema (the state of a PUT's task).

    Only these keys have been observed (unlike for v1, which has many more).
    """

    fnc = noop if case is Case.VENDOR else camel_to_snake

    return vol.Schema(
        {
            vol.Required(fnc(S2_COMMTASK_ID)): vol.Match(REGEX_TASK_ID),
            vol.Required(fnc(S2_STATE)): factory_enum_or_str(case, TccCommTaskState),
        },
        extra=vol.ALLOW_EXTRA,
    )


def factory_failure_response(
    case: Case = Case.VENDOR,
) -> Validator[list[TccFailureResponseT]]:
    """Factory for the failure response schema (a failed GET / PUT)."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    entry_schema = vol.Schema(
        {
            vol.Required(fnc(S2_CODE)): str,
            vol.Optional(fnc(S2_PARAMETER_NAME)): str,
            vol.Required(fnc(S2_MESSAGE)): str,
        },
        extra=vol.PREVENT_EXTRA,
    )

    return vol.Schema(vol.All([entry_schema], vol.Length(min=1)))


#
# Vendor-native typed dicts for account URLs
# - this is the 'truth', as understood, for this undocumented API


class TccUsrAccountResponseT(TypedDict):
    """Response to GET /userAccount"""

    userId: str  # '12345678' (i.e. str, not int)
    username: str  # user@mailbox.com
    firstname: str
    lastname: str
    streetAddress: str  # of the user: is separate from that of any of their locations
    city: str
    postcode: str
    country: str  # UnitedKingdom
    language: str  # enGB


@overload
def factory_usr_account(
    case: Literal[Case.VENDOR] = ...,
) -> Validator[TccUsrAccountResponseT]: ...


@overload
def factory_usr_account(
    case: Literal[Case.PYTHONIC],
) -> Validator[EvoUsrAccountResponseT]: ...


@overload
def factory_usr_account(
    case: Case,
) -> Validator[TccUsrAccountResponseT] | Validator[EvoUsrAccountResponseT]: ...


def factory_usr_account(
    case: Case = Case.VENDOR,
) -> Validator[TccUsrAccountResponseT] | Validator[EvoUsrAccountResponseT]:
    """Factory for the user account schema."""

    fnc = noop if case is Case.VENDOR else camel_to_snake

    return vol.Schema(
        {
            vol.Required(fnc(S2_USER_ID)): str,
            # for username, cant use vol.Email() it is stricter than the vendor
            vol.Required(fnc(S2_USERNAME)): vol.All(str, redact),
            vol.Required(fnc(S2_FIRSTNAME)): str,
            vol.Required(fnc(S2_LASTNAME)): vol.All(str, redact),
            vol.Required(fnc(S2_STREET_ADDRESS)): vol.All(str, redact),
            vol.Required(fnc(S2_CITY)): vol.All(str, redact),
            vol.Required(fnc(S2_POSTCODE)): vol.All(str, redact),
            vol.Required(fnc(S2_COUNTRY)): str,
            vol.Required(fnc(S2_LANGUAGE)): str,
        },
        extra=extra_keys(case),
    )


#
# Vendor-native schemas

# POST /Auth/OAuth/Token (successes)
TCC_POST_OAUTH_TOKEN: Final[Validator[TccOAuthTokenResponseT]] = (
    factory_post_oauth_token()
)

# POST /Auth/OAuth/Token (failures)
TCC_POST_OAUTH_ERROR: Final[Validator[TccOAuthErrorResponseT]] = (
    factory_oauth_error_response()
)

# GET/PUT failures (e.g. /temperatureZone/{zone_id}/status)
TCC_FAILURE_RESPONSE: Final[Validator[list[TccFailureResponseT]]] = (
    factory_failure_response()
)

# PUT successes (e.g. /temperatureZone/{zone_id}/heatSetpoint)
TCC_TASK_RESPONSE: Final[Validator[TccTaskResponseT]] = factory_task_response()

# GET /commTasks?commTaskId={task_id} (successes)
TCC_GET_COMM_TASK: Final[Validator[TccCommTaskResponseT]] = factory_comm_task_response()

# GET /userAccount (successes)
TCC_GET_USR_ACCOUNT: Final[Validator[TccUsrAccountResponseT]] = factory_usr_account()
