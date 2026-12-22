"""Helpers for the offline tests."""

from __future__ import annotations

import inspect
import json
from datetime import datetime as dt
from functools import cached_property
from typing import TYPE_CHECKING

import yaml
from freezegun.api import FakeDatetime  # to check schedules, setpoints

from _evohome import exceptions as exc

if TYPE_CHECKING:
    from pathlib import Path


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
        if not k.startswith("_") and k not in exclude:
            try:
                result[k] = yaml.dump(getattr(obj, k))
            except TypeError:  # non-serializable, e.g. client, gateways, zone_by_name
                continue
            except exc.InvalidGetScheduleError:  # e.g. schedule, if it is invalid
                continue
            except exc.NotFetchedError:  # e.g. schedule, if get_schedule() raised
                continue

    return result
