"""Schemas for the vendor's TCC v2 API - for PUT state of TCS/Zone/DHW.

These TypedDicts serve as documentation of the vendor's API, even if they are unused by
this library. Unlike the other modules, this one has no factory functions (nor probatio
schemas), as these are requests, not responses: the library builds them, and does not
validate them. The tests of the PUTs (tests/restful/v2) check them against the wire.

The vendor's convention for well-known strings:
- camelCase for JSON keys, URL params (e.g. "userId", "streetAddress", "period")
- PascalCase for JSON values that are enum strings (e.g. "TemporaryOverride", "Period")
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from .const import TccDhwState, TccSystemMode, TccZoneMode


class TccSetDhwModeT(TypedDict):
    """PUT /domesticHotWater/{dhw_id}/state"""

    mode: TccZoneMode
    state: NotRequired[TccDhwState | None]  # required by override modes
    untilTime: NotRequired[str | None]  # required by TemporaryOverride mode


class TccSetTcsModeT(TypedDict):
    """PUT /temperatureControlSystem/{tcs_id}/mode"""

    systemMode: TccSystemMode
    permanent: bool
    timeUntil: NotRequired[str]


class TccSetZonModeT(TypedDict):
    """PUT /temperatureZone/{zon_id}/heatSetpoint"""

    setpointMode: TccZoneMode
    heatSetpointValue: NotRequired[float]  # required by override modes
    timeUntil: NotRequired[str]  # required by TemporaryOverride mode
