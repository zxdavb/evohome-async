"""Helpers for the offline tests (tests/public, tests/internal)."""

from __future__ import annotations

import ast
import importlib
import inspect
import json
from datetime import datetime as dt
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, overload

import yaml
from freezegun.api import FakeDatetime  # to check schedules, setpoints

from _evohome import exceptions as _exc
from tests.const import TEST_LOC_IDX

if TYPE_CHECKING:
    import evohomeasync as evo1
    import evohomeasync2 as evo2
    from evohomeasync2.typedefs import EvoTcsRestoreResultT


@overload
def get_loc(
    ec: evo1.EvohomeClient,
) -> evo1.Location: ...


@overload
def get_loc(
    ec: evo2.EvohomeClient,
) -> evo2.Location: ...


def get_loc(
    ec: evo1.EvohomeClient | evo2.EvohomeClient,
) -> evo1.Location | evo2.Location:
    """Return the Location object to test against (see TEST_LOC_IDX)."""
    return ec.locations[TEST_LOC_IDX]


@overload
def get_tcs(
    ec: evo1.EvohomeClient,
) -> evo1.ControlSystem: ...


@overload
def get_tcs(
    ec: evo2.EvohomeClient,
) -> evo2.ControlSystem: ...


def get_tcs(
    ec: evo1.EvohomeClient | evo2.EvohomeClient,
) -> evo1.ControlSystem | evo2.ControlSystem:
    """Return the TCS of the location to test against.

    Raise IndexError if it has no TCS.
    """
    if (tcs := get_loc(ec).tcs) is None:
        raise IndexError("The location under test has no TCS")
    return tcs


def get_dhw(
    ec2: evo2.EvohomeClient,
) -> evo2.HotWater | None:
    """Return the first DHW object found across all TCSs of the location under test."""
    for gwy in get_loc(ec2).gateways:
        for tcs in gwy.systems:
            if tcs.hotwater:
                return tcs.hotwater
    return None


def get_zon(
    ec2: evo2.EvohomeClient,
    idx: int = 0,
) -> evo2.Zone | None:
    """Return a Zone object of the location under test (by default, its first).

    The zones are counted across all the TCSs of the location. Return None if it has
    no such zone (i.e. fewer than idx + 1 zones).
    """
    zones = [
        z for gwy in get_loc(ec2).gateways for tcs in gwy.systems for z in tcs.zones
    ]
    return zones[idx] if idx < len(zones) else None


def exceptions_constructed(*packages: str) -> set[str]:
    """Return the names of the library's exceptions that the packages' code constructs.

    Any call of one (whether raised there, or returned to be raised elsewhere) in the
    source of the packages (e.g. "_evohome", and an API's package).
    """

    errors = {
        name
        for name, obj in vars(_exc).items()
        if inspect.isclass(obj) and issubclass(obj, BaseException)
    }

    found: set[str] = set()
    for package in packages:
        src = Path(importlib.import_module(package).__file__ or "").parent
        for path in src.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(), str(path))):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = (
                    func.attr
                    if isinstance(func, ast.Attribute)
                    else getattr(func, "id", "")
                )
                if name in errors:
                    found.add(name)
    return found


def has_status(folder: Path) -> bool:
    """Return False if a v2 fixture has locations, but no status (it is config-only).

    Such a fixture can't instantiate a client, so is of no use to most tests.
    """

    locations = json.loads((folder / "user_locations.json").read_text())
    return not locations or any(folder.glob("status_*.json"))


def datetime_representer(dumper: yaml.Dumper, data: dt) -> yaml.nodes.ScalarNode:
    """Represent a datetime as an ISO 8601 string (with a 'T', not a space)."""
    return dumper.represent_scalar("tag:yaml.org,2002:str", data.isoformat())


yaml.add_representer(dt, datetime_representer)
yaml.add_representer(FakeDatetime, datetime_representer)


def get_property_methods(obj: object) -> list[str]:
    """Return a list of property methods of an object."""
    return [
        name
        for name, value in inspect.getmembers(obj.__class__)
        if isinstance(value, property | cached_property)
    ]


def serializable_attrs(
    obj: object, *, exclude: frozenset[str] = frozenset()
) -> dict[str, str]:
    """Return a dictionary of serializable attributes of an object."""

    result = {}
    for k in get_property_methods(obj) + list(vars(obj).keys()):
        if not k.startswith(("_", "SCH_")) and k not in exclude:  # nor any schemas
            try:
                result[k] = yaml.dump(getattr(obj, k))
            except TypeError:  # non-serializable, e.g. client, gateways, zone_by_name
                continue
            except _exc.InvalidGetScheduleError:  # e.g. schedule, if it is invalid
                continue
            except _exc.NotFetchedError:  # e.g. schedule, if get_schedule() raised
                continue

    return result


def restore_statuses(result: EvoTcsRestoreResultT) -> list[str]:
    """Return the status of each schedule in a restore: the zones, then any DHW."""
    dhw = [result["dhw"]] if "dhw" in result else []
    return [r["status"] for r in (*result["zones"], *dhw)]
