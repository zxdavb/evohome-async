"""Helpers (case conversion, datetimes, redaction) shared by the v1 and v2 clients."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping  # used at runtime
from datetime import UTC, datetime as dt, timedelta as td
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, overload

from .const import _DBG_DONT_REDACT_SECRETS, REGEX_EMAIL_ADDRESS
from .exceptions import (
    BadApiRequestError,
    BadApiResponseError,
    RequestErrorReason,
    ResponseErrorReason,
)
from .time_zone import SZ_DISPLAY_NAME

if TYPE_CHECKING:
    from datetime import tzinfo


# A schema (validator) whose output is known to be of type T, e.g. a TypedDict
type Validator[T] = Callable[[object], T]


class Case(StrEnum):
    """Selects the casing convention a schema factory should produce."""

    VENDOR = "vendor"  # camelCase keys, PascalCase enum strings (validate only)
    PYTHONIC = "pythonic"  # snake_case keys, coerced to user-facing enum members


# Vendor API datetime format (ISO 8601, UTC, no fractional seconds)
TCC_DTM_STRFTIME: Final = "%Y-%m-%dT%H:%M:%SZ"
# ...but the v1 API's is the location's local time (so is without a Z)
TCC_DTM_LOCAL_STRFTIME: Final = "%Y-%m-%dT%H:%M:%S"

# However, the 'since' datetime used for Faults is naive, and has milliseconds
# NOTE: "2023-05-04T18:47:36.7727046" (7, not 6 digits) seen with gateway fault

# A .NET TimeSpan, as used by the vendor for durations, e.g. "1.00:00:00", "01:00:00"
# (days capped at 9 digits, as timedelta's limit is 999,999,999 days)
TCC_TIMESPAN_REGEX: Final = re.compile(
    r"^(?:(?P<days>\d{1,9})\.)?(?P<hours>[01]?\d|2[0-3])"
    r":(?P<minutes>[0-5]\d):(?P<seconds>[0-5]\d)\Z"  # $ would allow a trailing \n
)

_REDACTED_EMAIL_ADDRESS = "no-reply@redacted.xxx"
_REDACTED_STRING = "********"

# as in the v1 & v2 clients (which can't be imported here, as they import this module)
_SZ_PARAMETER_NAME: Final = "parameter_name"  # as in VendorErrorT (a literal, as a key)
_SZ_SESSION_ID_EXPIRES: Final = "session_id_expires"
_SZ_TOKEN_TYPE: Final = "token_type"  # noqa: S105


def _normalise_key(key: str) -> str:
    """Return a key in a form that is the same for camelCase and snake_case."""
    return key.lower().replace("_", "")


# The value of a key is redacted if the key (once normalised) includes any of these, so
# that keys not yet known are covered too: it is better to redact too much than too
# little (if it is too much, add the key to the allowlist).
_REDACTION_BLOCKLIST: Final = tuple(
    _normalise_key(fragment)
    for fragment in (
        "address",  # e.g. streetAddress
        "city",
        "crc",
        "email",
        "mac",  # e.g. macID
        "name",  # e.g. username, locationOwnerName
        "password",
        "phone",  # e.g. telephone
        "postcode",
        "security",  # e.g. securityQuestion1
        "session_id",
        "token",  # e.g. access_token
        "zipcode",
    )
)

# ...unless it is one of these (these are whole keys, once normalised)
_REDACTION_ALLOWLIST: Final = frozenset(
    {
        _normalise_key(SZ_DISPLAY_NAME),  # of a time zone
        _normalise_key(_SZ_PARAMETER_NAME),  # of a vendor's error, e.g. "SystemMode"
        _normalise_key(_SZ_SESSION_ID_EXPIRES),  # a datetime
        _normalise_key(_SZ_TOKEN_TYPE),  # of an access token, e.g. "bearer"
    }
)


# Datetimes (and TimeSpans)...


def _raise_if_naive(dtm: dt) -> None:
    """Raise BadApiRequestError if the datetime is naive (has no tzinfo)."""

    if dtm.tzinfo is None:
        raise BadApiRequestError(
            f"Datetime must be TZ-aware (not naive): {dtm!r}",
            reason=RequestErrorReason.TIMEZONE_REQUIRED,
        )


def as_aware_dtm(dtm: dt | str) -> dt:
    """Return an aware datetime from a datetime or an ISO 8601 string.

    Strings are parsed via fromisoformat; a naive datetime is rejected, as its UTC
    instant would otherwise be ambiguous. Used to normalise a user-supplied 'until'
    before it is sent to the vendor API.
    """

    if isinstance(dtm, str):
        try:
            dtm = dt.fromisoformat(dtm)
        except ValueError as err:
            raise BadApiRequestError(
                f"Invalid datetime string: {dtm!r}",
                reason=RequestErrorReason.DATETIME_INVALID,
            ) from err

    _raise_if_naive(dtm)
    return dtm


def as_local_dtm(dtm: dt | str, tzinfo: tzinfo) -> dt:
    """Convert a datetime into an aware datetime in the given TZ.

    If the datetime is naive, assume it is in the same timezone as tzinfo.
    """

    if isinstance(dtm, str):
        dtm = dt.fromisoformat(dtm)

    return dtm.replace(tzinfo=tzinfo) if dtm.tzinfo is None else dtm.astimezone(tzinfo)


def as_local_str(dtm: dt, tzinfo: tzinfo) -> str:
    """Return a vendor (ISO 8601) datetime string, in a location's local time (no Z).

    The v1 API treats a datetime that is sent to it (e.g. a NextTime) as the location's
    local time, and ignores any Z. So, an aware datetime is converted to the location's
    TZ before formatting (and so is sent as the correct instant). A naive datetime is
    rejected, as with as_utc_str().
    """

    _raise_if_naive(dtm)  # else astimezone() would assume the local TZ
    return dtm.astimezone(tzinfo).strftime(TCC_DTM_LOCAL_STRFTIME)


def as_timedelta(timespan: str) -> td:
    """Return a timedelta from a vendor TimeSpan string (e.g. "99.00:00:00").

    Raise BadApiResponseError if the string is not in the expected format (the string
    is the vendor's, e.g. a maxDuration, so it is a bad response, not a bad request).
    """

    if not (match := TCC_TIMESPAN_REGEX.match(timespan)):
        raise BadApiResponseError(
            f"The timespan is invalid: {timespan!r}",
            reason=ResponseErrorReason.TIMESPAN_INVALID,
        )

    return td(**{k: int(v or 0) for k, v in match.groupdict().items()})


def as_utc_str(dtm: dt) -> str:
    """Return a vendor (ISO 8601, UTC) datetime string from an aware datetime.

    The datetime is converted to UTC before formatting, so the trailing 'Z' in
    TCC_DTM_STRFTIME is truthful (an aware non-UTC datetime is sent as the correct UTC
    instant, not its wall-clock fields relabelled as UTC). A naive datetime is rejected.
    """

    _raise_if_naive(dtm)  # else astimezone() would assume the local TZ
    return dtm.astimezone(UTC).strftime(TCC_DTM_STRFTIME)


# Case conversion (of a single string)...

_STEP_1 = re.compile(r"(.)([A-Z][a-z]+)")
_STEP_2 = re.compile(r"([a-z0-9])([A-Z])")
_STEP_3 = re.compile(r"([a-zA-Z])([0-9])")  # e.g. securityQuestion1 -> ..._question_1


def camel_to_pascal(s: str) -> str:
    """Return a string converted (from camelCase) to PascalCase."""
    if " " in s:
        raise ValueError("Input string should not contain spaces")
    return s[:1].upper() + s[1:]


def camel_to_snake(s: str) -> str:
    """Return a string converted (from camelCase) to snake_case.

    A trailing digit is treated as its own component, so securityQuestion1 becomes
    security_question_1 (and snake_to_camel() round-trips it back).
    """
    if " " in s:
        raise ValueError("Input string should not contain spaces")
    s = _STEP_2.sub(r"\1_\2", _STEP_1.sub(r"\1_\2", s))
    return _STEP_3.sub(r"\1_\2", s).lower()


pascal_to_snake = camel_to_snake  # PascalCase is a subset of camelCase


def snake_to_camel(s: str) -> str:
    """Return a string converted (from snake_case) to camelCase."""
    if " " in s:
        raise ValueError("Input string should not contain spaces")
    components = s.split("_")
    return components[0] + "".join(x.title() for x in components[1:])


def snake_to_pascal(s: str) -> str:
    """Return a string converted (from snake_case) to PascalCase."""
    if " " in s:
        raise ValueError("Input string should not contain spaces")
    return camel_to_pascal(snake_to_camel(s))


def noop[T](s: T) -> T:
    """Return a value (usually a string) unconverted."""
    return s


# These are used after retrieving (or before sending) JSON via the vendor API...


def _recurse_keys[T](data: T, fnc: Callable[[str], str]) -> T:
    """Recursively convert JSON keys as per some function.

    For example, converts all string keys to snake_case, or CamelCase, etc.
    """

    def recurse(data_: Any) -> Any:
        if isinstance(data_, Mapping):
            return {fnc(k): recurse(v) for k, v in data_.items()}

        if isinstance(data_, list):
            return [recurse(i) for i in data_]

        return data_

    return recurse(data)  # type: ignore[no-any-return]


def _recurse_dtm_vals[T](data: T, fnc: Callable[[dt], dt | str]) -> T:
    """Recursively convert JSON datetime objects as per some function.

    For example, converts all datetimes to local TZ.
    """

    def recurse(data_: Any) -> Any:
        if isinstance(data_, Mapping):
            return {k: recurse(v) for k, v in data_.items()}

        if isinstance(data_, list):
            return [recurse(i) for i in data_]

        if not isinstance(data_, dt):
            return data_

        return fnc(data_)

    return recurse(data)  # type: ignore[no-any-return]


def _recurse_enum_vals[T](data: T, fnc: Callable[[str], str]) -> T:
    """Recursively convert JSON StrEnum values as per some function."""
    return _recurse_str_vals(data, lambda s: fnc(s) if isinstance(s, StrEnum) else s)


def _recurse_str_vals[T](data: T, fnc: Callable[[str], str]) -> T:
    """Recursively convert JSON string values as per some function.

    For example, converts all StrEnum values to PascalCase (see _recurse_enum_vals).
    """

    def recurse(data_: Any) -> Any:
        if isinstance(data_, Mapping):
            return {k: recurse(v) for k, v in data_.items()}

        if isinstance(data_, list):
            return [recurse(i) for i in data_]

        if not isinstance(data_, str):
            return data_

        return fnc(data_)

    return recurse(data)  # type: ignore[no-any-return]


def convert_dtms_to_local_aware[T](data: T, tzinfo: tzinfo) -> T:
    """Recursively convert all datetimes to TZ-aware datetimes in the given TZ."""
    return _recurse_dtm_vals(data, lambda d: as_local_dtm(d, tzinfo))


def convert_dtms_to_utc_str[T](data: T) -> T:
    """Recursively convert JSON datetime objects to ISO 8601 UTC strings."""
    return _recurse_dtm_vals(data, as_utc_str)


def convert_keys_to_camel_case[T](data: T) -> T:
    """Recursively convert all dict keys from snake_case to camelCase."""
    return _recurse_keys(data, snake_to_camel)


def convert_keys_to_snake_case[T](data: T) -> T:
    """Recursively convert all dict keys from camelCase to snake_case."""
    return _recurse_keys(data, camel_to_snake)


def convert_str_enums_to_pascal_case[T](data: T) -> T:
    """Recursively convert all StrEnum values from snake_case to PascalCase.

    Used before sending JSON to the vendor API. Only StrEnum members are converted;
    plain strings (names, datetimes, etc.) are left unchanged.
    """
    return _recurse_enum_vals(data, snake_to_pascal)


# Redaction (of secrets, when logging)...


@overload
def redact(value: bool) -> bool | None: ...  # type: ignore[overload-overlap] # noqa: FBT001
@overload
def redact(value: int) -> int: ...
@overload
def redact(value: str) -> str: ...


def redact(value: bool | int | str) -> bool | int | str | None:  # noqa: FBT001
    """Redact a value (usually to protect secrets when logging)."""

    if _DBG_DONT_REDACT_SECRETS:
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return 0
    if not isinstance(value, str):
        raise TypeError(f"redact() expects bool | int | str, got {type(value)}")
    if REGEX_EMAIL_ADDRESS.match(value):
        return _REDACTED_EMAIL_ADDRESS
    return _REDACTED_STRING


def _should_redact(key: str) -> bool:
    """Return True if a dict key indicates its value may be a secret."""
    key = _normalise_key(key)
    if key in _REDACTION_ALLOWLIST:
        return False
    return any(fragment in key for fragment in _REDACTION_BLOCKLIST)


def _redact_value(key: str, val: Any) -> Any:
    """Redact a value under a sensitive key."""
    if val is None:
        return None
    if isinstance(val, bool | int):
        return redact(val)
    if not isinstance(val, str):  # e.g. a dict (not expected, but must not raise)
        return _REDACTED_STRING
    if REGEX_EMAIL_ADDRESS.match(val):
        return _REDACTED_EMAIL_ADDRESS
    if "name" in key.lower():
        return val[:2].ljust(len(val), "*")
    return "".join("*" if char != " " else " " for char in val)


def redact_secrets[T](data: T) -> T:
    """Recursively redact all dict/list values that might be secrets.

    Used when logging JSON received from the vendor API.
    """

    def recurse(data_: Any) -> Any:
        if isinstance(data_, list):  # or Sequence?
            return [recurse(i) for i in data_]

        if isinstance(data_, tuple):
            return tuple(recurse(i) for i in data_)

        if not isinstance(data_, Mapping):
            return data_

        return {
            k: _redact_value(k, v) if _should_redact(k) else recurse(v)
            for k, v in data_.items()
        }

    return data if _DBG_DONT_REDACT_SECRETS else recurse(data)


def _describe_type(val: object) -> str:
    """Return the type of a value (but None as is, and whether a string is empty)."""
    if val is None:
        return "None"
    if val == "":
        return "<str: empty>"
    return f"<{type(val).__name__}>"


def describe_secrets(data: object) -> str:
    """Return the repr of some JSON, but with only the types of any secrets.

    For example: {'access_token': <str>, 'token_type': 'bearer', 'expires_in': 1799}

    Used when logging JSON that is invalid, as (unlike redact_secrets) it shows if the
    value of a sensitive key is of the wrong type.
    """

    def recurse(data_: object) -> str:
        if isinstance(data_, list):
            return f"[{', '.join(recurse(i) for i in data_)}]"

        if not isinstance(data_, Mapping):
            return repr(data_)

        return (
            "{"
            + ", ".join(
                f"{k!r}: {_describe_type(v) if _should_redact(k) else recurse(v)}"
                for k, v in data_.items()
            )
            + "}"
        )

    if _DBG_DONT_REDACT_SECRETS:
        return repr(data)
    if not isinstance(data, Mapping | list):  # has no key to say if it is a secret
        return _describe_type(data)
    return recurse(data)
