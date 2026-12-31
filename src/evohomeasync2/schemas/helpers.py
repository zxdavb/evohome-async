"""Helper utilities for the vendor's TCC v2 API."""

from __future__ import annotations

from datetime import datetime as dt
from typing import TYPE_CHECKING

import probatio as vol

from _evohome.helpers import Case, camel_to_snake

if TYPE_CHECKING:
    from collections.abc import Callable
    from enum import StrEnum


def extra_keys(_case: Case) -> int:
    """Return how a schema is to treat a key it doesn't know, per the casing convention.

    For now, raises vol.Invalid for both, so a new key invalidates the enclosing
    response.

    This very rarely causes a problem. There is one known case: the fan_mode in a zone's
    schedule, see: https://github.com/home-assistant/core/issues/179414
    """

    # To tolerate a new key at runtime, but not in the schemas that document the API:
    # return vol.PREVENT_EXTRA if _case is Case.VENDOR else vol.ALLOW_EXTRA
    return vol.PREVENT_EXTRA


# The enum-field validator that switches between vendor and pythonic output.


def factory_enum(
    case: Case,
    tcc_cls: type[StrEnum],
) -> vol.In | Callable[[object], StrEnum]:
    """Return a validator for an enum field, per the casing convention.

    For Case.VENDOR, validates the value is a member of the vendor (Tcc*) enum.

    For Case.PYTHONIC, coerces the vendor value (e.g. "Auto") to the matching
    user-facing enum member (e.g. SystemMode.AUTO).

    An unexpected value raises ValueError, which probatio reports as vol.Invalid.
    """

    if case is Case.VENDOR:
        return vol.In(tcc_cls)

    # the user-facing enums live in the (vendor-agnostic) parent package; import
    # them lazily as they, in turn, derive their values from these Tcc* enums
    from evohomeasync2 import const  # noqa: PLC0415

    evo_cls: type[StrEnum] = getattr(const, tcc_cls.__name__.removeprefix("Tcc"))

    def coerce_enum(value: object) -> StrEnum:
        return evo_cls(camel_to_snake(str(value)))

    return coerce_enum


def factory_enum_or_str(
    case: Case,
    tcc_cls: type[StrEnum],
) -> Callable[[object], StrEnum | str]:
    """Return a validator for an enum field that tolerates unexpected values.

    As per factory_enum(), except an unexpected value is passed through as a plain
    str, instead of raising ValueError.

    The casing convention still holds: for Case.PYTHONIC, such a str is snake_case
    (e.g. "no_such_fault_type"), as it would be if it were a known member.

    The vendor's enums are incompletely documented, so an unknown member must not
    invalidate the enclosing response: the alternative is to reject the entire
    payload (see: home-assistant/core#178493).
    """

    validator = factory_enum(case, tcc_cls)

    def coerce_enum_or_pass_thru(value: object) -> StrEnum | str:
        if not isinstance(value, str):
            raise vol.Invalid(f"expected a string, got {value!r}")
        try:
            member: StrEnum | str = validator(value)
        except (ValueError, vol.Invalid):
            # Keep vendor-case strings untouched, but normalize pythonic values.
            return value if case is Case.VENDOR else camel_to_snake(value)
        return member

    return coerce_enum_or_pass_thru


def factory_datetime(case: Case) -> Callable[[object], dt | str]:
    """Return a validator for a datetime field, per the casing convention.

    For Case.VENDOR, validates the value is an ISO 8601 string (and keeps it).

    For Case.PYTHONIC, coerces it to a datetime (a 'Z' suffix gives an aware UTC
    datetime; a naive string gives a naive datetime). The coercer is idempotent - a
    datetime passes through unchanged - so re-validating already-coerced data works.

    A value that cannot be parsed raises vol.Invalid.
    """

    if case is Case.VENDOR:

        def validate_dtm(value: object) -> str:
            if not isinstance(value, str):
                raise vol.Invalid(f"expected an ISO 8601 string, got {value!r}")
            try:
                dt.fromisoformat(value)  # validate only; keep the original string
            except ValueError as err:
                raise vol.Invalid(f"invalid datetime: {value!r}") from err
            return value

        return validate_dtm

    def coerce_dtm(value: object) -> dt:
        if isinstance(value, dt):  # idempotent (e.g. on re-validation)
            return value
        if isinstance(value, str):
            return dt.fromisoformat(value)
        raise vol.Invalid(f"expected a datetime or ISO 8601 string, got {value!r}")

    return coerce_dtm
