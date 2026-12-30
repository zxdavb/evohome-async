"""Check what a reset of a TCS does to an override of its DHW, on a real system.

Unlike test_v2.py, these tests check the effect of the PUTs (not only the vendor's
answers), so they need a system that is online and has DHW. They are skipped unless
_DBG_WAIT_FOR_COMM_TASKS. To run them, set that flag and _DBG_USE_REAL_AIOHTTP (in
tests/const.py), and see conftest.py for the credentials:

    pytest tests/vendor/test_v2_reset.py -v -rs

A TCS can honour AutoWithReset even if it isn't one of its allowed modes, as listed by the
vendor (seen 2026-12-30), so it is used regardless. The first zone is also given an
override, to show that the mode had an effect: this can be some time after its comm task
has succeeded. Other modes (e.g. AutoWithEco) also clear a zone's temporary override.

The overrides are temporary: AutoWithReset was seen to clear a permanent one of the DHW
(once, 2026-12-30), but AutoWithEco was not.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime as dt, timedelta as td
from typing import TYPE_CHECKING, Final

import pytest

import evohomeasync2 as evo2
from evohomeasync2 import ControlSystem, DhwState, SystemMode, ZoneMode
from tests.const import (
    _DBG_USE_REAL_AIOHTTP,
    _DBG_WAIT_FOR_COMM_TASKS,
    TEST_LOC_IDX,
    TIMEOUT_COMM_TASK,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    import aiohttp

    from evohome_cli.auth import TokenCacheManager
    from evohomeasync2 import CommTask, HotWater, Zone
    from evohomeasync2.typedefs import EvoAllowedSystemModesT


pytestmark = pytest.mark.skipif(
    not (_DBG_USE_REAL_AIOHTTP and _DBG_WAIT_FOR_COMM_TASKS),
    reason="requires the vendor's servers, and waiting for comm tasks",
)

# with either of these faults, a comm task will not succeed
_OFFLINE_FAULTS: Final = (
    "gateway_communication_lost",
    "temp_control_system_communication_lost",
)

# as it is in the config of a TCS that lists it
_AUTO_WITH_RESET: Final[EvoAllowedSystemModesT] = {
    "system_mode": SystemMode.AUTO_WITH_RESET,
    "can_be_permanent": True,
    "can_be_temporary": False,
}

_TIMEOUT_STATUS: Final = 90  # secs, for a status to show the effect of a comm task
_SETTLE_TIME: Final = 60  # secs, before concluding that an override was left in place


@pytest.fixture
async def tcs(
    credentials_manager: TokenCacheManager,
    client_session: aiohttp.ClientSession,
    monkeypatch: pytest.MonkeyPatch,
) -> ControlSystem:
    """Return the TCS under test, in auto mode, with its first zone & DHW overridden.

    Skip the test if the TCS has no DHW, or is offline.
    """

    ec2 = evo2.EvohomeClient(credentials_manager, websession=client_session)
    await ec2.setup()

    gwy = ec2.locations[TEST_LOC_IDX].gateways[0]
    tcs = gwy.systems[0]

    if tcs.hotwater is None:
        pytest.skip(f"{tcs} has no DHW")

    # so that reset() uses AutoWithReset, rather than emulates it (the other attrs are
    # derived from this one, when first used)
    if all(
        m["system_mode"] != SystemMode.AUTO_WITH_RESET for m in tcs.allowed_system_modes
    ):
        monkeypatch.setattr(
            tcs, "allowed_system_modes", (*tcs.allowed_system_modes, _AUTO_WITH_RESET)
        )
    assert SystemMode.AUTO_WITH_RESET in tcs.allowed_modes

    await tcs.location.get_status()

    faults = [str(f["fault_type"]) for f in (*gwy.active_faults, *tcs.active_faults)]
    if offline := [f for f in faults if f in _OFFLINE_FAULTS]:
        pytest.skip(f"{tcs} is offline: {offline}")

    await _wait_for(await tcs.set_mode(SystemMode.AUTO))

    # a new until each time, as the vendor may answer a PUT that is equivalent to an
    # earlier one with the earlier one's comm task, and not apply it
    until = dt.now(tz=UTC).replace(microsecond=0) + td(hours=1)

    zone, dhw = tcs.zones[0], tcs.hotwater
    temperature = zone.min_heat_setpoint + 1  # unlikely to be the scheduled value
    state = DhwState.OFF if dhw.state == DhwState.ON else DhwState.ON

    await _wait_for(
        await zone.set_temperature(temperature, until=until),
        await dhw.set_state(state, until=until),
    )

    assert await _status_shows(
        tcs,
        lambda: (
            (_is_overridden(zone) and zone.target_heat_temperature == temperature)
            and (_is_overridden(dhw) and dhw.state == state)
        ),
    ), "the overrides were not applied"

    return tcs


async def _wait_for(
    *tasks: CommTask,
) -> None:
    """Wait for each comm task to succeed (skip the test if one takes too long)."""

    for task in tasks:
        try:
            async with asyncio.timeout(TIMEOUT_COMM_TASK):
                await task.wait(interval=1)
        except TimeoutError:
            pytest.skip(f"{task} did not succeed in {TIMEOUT_COMM_TASK}s")


async def _status_shows(
    tcs: ControlSystem,
    predicate: Callable[[], bool],
) -> bool:
    """Poll the status until the predicate is true (False if it takes too long)."""

    for _ in range(_TIMEOUT_STATUS):
        await tcs.location.get_status()
        if predicate():
            return True
        await asyncio.sleep(1)
    return False


def _is_overridden(
    entity: HotWater | Zone,
) -> bool:
    """Return True if the zone/DHW is not following its schedule."""
    return entity.mode != ZoneMode.FOLLOW_SCHEDULE


async def test_auto_with_reset_leaves_dhw_override(
    tcs: ControlSystem,
) -> None:
    """The vendor's AutoWithReset leaves a temporary override of the DHW in place.

    If this fails as the DHW was reset, then reset() needn't also reset the DHW.
    """

    zone, dhw = tcs.zones[0], tcs.hotwater
    assert dhw is not None  # as per the fixture

    await _wait_for(await tcs.set_mode(SystemMode.AUTO_WITH_RESET))

    assert await _status_shows(tcs, lambda: not _is_overridden(zone)), (
        "AutoWithReset did not reset the zone, so this says nothing about the DHW"
    )

    await asyncio.sleep(_SETTLE_TIME)  # in case the DHW is reset after the zones
    await tcs.location.get_status()

    assert _is_overridden(dhw), "AutoWithReset did reset the DHW"


async def test_reset_includes_dhw(
    tcs: ControlSystem,
) -> None:
    """ControlSystem.reset() resets the DHW too, if it uses AutoWithReset."""

    zone, dhw = tcs.zones[0], tcs.hotwater
    assert dhw is not None  # as per the fixture

    await _wait_for(*await tcs.reset())

    assert await _status_shows(tcs, lambda: not _is_overridden(zone)), (
        "the zone was not reset"
    )
    assert await _status_shows(tcs, lambda: not _is_overridden(dhw)), (
        "the DHW was not reset"
    )
