"""Test that the deprecated names warn, but still work.

The deprecated methods (the `update()`s) are tested in test_client_setup.py.
"""

from __future__ import annotations

import importlib
import warnings

import pytest

import evohomeasync2 as evo2

# the public modules that export the exceptions
_MODULES_V1 = ("evohomeasync", "evohomeasync.exceptions")
_MODULES_V2 = ("evohomeasync2", "evohomeasync2.exceptions")

# (module, deprecated name, the name of its replacement)
ALIASES = [
    (module, "ApiRequestFailedError", "ApiCallFailedError")
    for module in _MODULES_V1 + _MODULES_V2
] + [
    (module, "InvalidSystemModeError", "InvalidSetModeError") for module in _MODULES_V2
]


# (module, previous name, its new name): the previous names are still used (e.g. by HA),
# so they are aliases that do not (yet) warn; they are to be deprecated in v4.0
_RENAMED = {
    "InvalidConfigError": "InvalidGetConfigError",
    "InvalidModeRequestError": "InvalidSetModeError",  # v1 has never exported it
    "InvalidScheduleError": "InvalidGetScheduleError",
    "InvalidScheduleRequestError": "InvalidSetScheduleError",
    "InvalidStatusError": "InvalidGetStatusError",
}
RENAMED = [
    (module, name, new)
    for module in _MODULES_V1 + _MODULES_V2
    for name, new in _RENAMED.items()
    if module not in _MODULES_V1 or name != "InvalidModeRequestError"
]


@pytest.mark.parametrize(("module", "name", "new"), RENAMED)
def test_previous_name_is_an_alias(
    module: str,
    name: str,
    new: str,
) -> None:
    """Test a previous name is its new name, and does not warn (not yet deprecated)."""

    mod = importlib.import_module(module)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        alias = getattr(mod, name)

    assert alias is getattr(mod, new)
    assert name in mod.__all__


@pytest.mark.parametrize(("module", "name", "new"), ALIASES)
def test_alias_warns(
    module: str,
    name: str,
    new: str,
) -> None:
    """Test a deprecated alias warns (naming its replacement), and is its replacement."""

    mod = importlib.import_module(module)

    with pytest.warns(DeprecationWarning, match=f"use {new} instead"):
        alias = getattr(mod, name)

    assert alias is getattr(mod, new)


def _catch_with_alias(err: evo2.ApiCallFailedError) -> evo2.ApiCallFailedError:
    """Raise the error, and catch it with a deprecated alias (as HA's except clauses)."""

    try:
        raise err
    except evo2.ApiRequestFailedError as caught:
        return caught


def test_alias_still_catches() -> None:
    """Test an except clause with a deprecated alias still catches its replacement."""

    err = evo2.ApiCallFailedError("no reply")

    with pytest.warns(DeprecationWarning, match="use ApiCallFailedError instead"):
        caught = _catch_with_alias(err)

    assert caught is err


@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("evohomeasync", "InvalidSystemModeError"),  # v1 has never exported it
        ("evohomeasync2", "NoSuchError"),
    ],
)
def test_unknown_name_raises(
    module: str,
    name: str,
) -> None:
    """Test a name that isn't a (deprecated) alias still raises AttributeError."""

    mod = importlib.import_module(module)

    with pytest.raises(AttributeError, match=f"has no attribute {name!r}"):
        getattr(mod, name)
