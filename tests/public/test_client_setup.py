"""Test the setup() and get_status() methods of both clients."""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

import evohomeasync as evo1
import evohomeasync2 as evo2
from tests.common import get_loc, get_tcs, get_zon
from tests.fakes import FIXTURES_V1, FIXTURES_V2, auth_get

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path
    from types import ModuleType

    from tests.managers import SessionManager, TokenManager


async def test_v2_setup(
    token_manager: TokenManager,
) -> None:
    """Test setup() gets the config only, and Location.get_status() the status."""

    with patch("evohomeasync2.auth.Auth.get", auth_get(FIXTURES_V2 / "default")):
        ec2 = evo2.EvohomeClient(token_manager)

        with pytest.raises(evo2.EvohomeError):
            _ = ec2.locations
        with pytest.raises(evo2.NotFetchedError):
            _ = ec2.tzinfo

        await ec2.setup()

        _ = ec2.tzinfo  # no longer raises (it is None if the host's TZ is not known)

        loc = get_loc(ec2)  # the config is available...
        zone = get_zon(ec2)
        assert zone is not None  # the default/ fixture has zones

        with pytest.raises(evo2.EvohomeError):  # ... but not the status
            _ = zone.status

        status = await loc.get_status()

        assert status["location_id"] == loc.id
        assert zone.status["zone_id"] == zone.id  # no longer raises


async def test_v2_update_is_unchanged(
    token_manager: TokenManager,
) -> None:
    """Test update() is still setup() plus the status of every location."""

    with patch("evohomeasync2.auth.Auth.get", auth_get(FIXTURES_V2 / "default")):
        ec2 = evo2.EvohomeClient(token_manager)
        with pytest.warns(
            DeprecationWarning, match=r"use \.setup\(\), then Location\.get_status\(\)"
        ):
            await ec2.update()  # ty: ignore[deprecated]

        zone = get_zon(ec2)
        assert zone is not None  # the default/ fixture has zones
        assert zone.status["zone_id"] == zone.id  # update() got the status too

        loc = get_loc(ec2)
        with pytest.warns(DeprecationWarning, match=r"use \.get_status\(\)"):
            status = await loc.update()  # ty: ignore[deprecated]
        assert status == await loc.get_status()


async def test_v2_update_without_status(
    token_manager: TokenManager,
) -> None:
    """Test update(dont_update_status=True) still gets the config only (as setup())."""

    with patch("evohomeasync2.auth.Auth.get", auth_get(FIXTURES_V2 / "default")):
        ec2 = evo2.EvohomeClient(token_manager)
        with pytest.warns(
            DeprecationWarning, match=r"use \.setup\(\), then Location\.get_status\(\)"
        ):
            await ec2.update(dont_update_status=True)  # ty: ignore[deprecated]

    zone = get_zon(ec2)
    assert zone is not None  # the default/ fixture has zones

    with pytest.raises(evo2.EvohomeError):
        _ = zone.status


async def test_v1_setup(
    session_manager: SessionManager,
) -> None:
    """Test setup() gets the config and, as v1 has them in one GET, the status."""

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "default")):
        ec1 = evo1.EvohomeClient(session_manager)

        with pytest.raises(evo1.EvohomeError):
            _ = ec1.locations

        await ec1.setup()

        assert get_tcs(ec1).zones[0].temperature is not None


async def test_v1_get_status(
    session_manager: SessionManager,
) -> None:
    """Test get_status() gets the latest status every time it is called."""

    calls: list[str] = []

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "default", calls)):
        ec1 = evo1.EvohomeClient(session_manager)

        await ec1.get_status()  # also gets the config, as it is first

        calls.clear()
        await ec1.get_status()

    assert len(calls) == 1
    assert calls[0].startswith("locations?userId=")


async def test_v1_get_status_updates_temperatures(
    session_manager: SessionManager,
) -> None:
    """Test get_status() updates the temperature of every zone, and of the DHW."""

    get = auth_get(FIXTURES_V1 / "default")

    async def warmer_get(*args: Any, **kwargs: Any) -> Any:
        """Answer with each device having a temperature of its own (from 30.0C)."""
        user_locs = await get(*args, **kwargs)
        for i, device in enumerate(user_locs[0]["devices"]):
            device["thermostat"] |= {
                "indoor_temperature": 30.0 + i,
                "indoor_temperature_status": "Measured",
            }
        return user_locs

    with patch("evohomeasync.auth.Auth.get", get):
        ec1 = evo1.EvohomeClient(session_manager)
        await ec1.setup()

    tcs = get_tcs(ec1)
    assert tcs.hotwater is not None  # the default/ fixture has a DHW

    devices = [tcs.hotwater, *tcs.zones]
    assert not any(d.temperature in range(30, 40) for d in devices)

    with patch("evohomeasync.auth.Auth.get", warmer_get):
        await ec1.get_status()

    # the DHW is the first device of the fixture, and the zones are in its order
    assert [d.temperature for d in devices] == [30.0 + i for i in range(len(devices))]


async def test_v1_update_is_unchanged(
    session_manager: SessionManager,
) -> None:
    """Test update() is still get_status(), so it gets the latest status."""

    calls: list[str] = []

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "default", calls)):
        ec1 = evo1.EvohomeClient(session_manager)

        result = await ec1.get_status()
        calls.clear()

        with pytest.warns(
            DeprecationWarning, match=r"use \.setup\(\), then \.get_status\(\)"
        ):
            assert result == await ec1.update()  # ty: ignore[deprecated]

    assert _paths(calls) == ["locations"]


def _paths(calls: list[str]) -> list[str]:
    """Return the path of each URL (i.e. without its query), in order."""
    return [url.split("?")[0] for url in calls]


def _slow_get(
    folder: Path,
    calls: list[str],
    *,
    fail_first: bool = False,
) -> Callable[..., Any]:
    """Return an auth_get() that, as a real GET, lets concurrent callers run."""

    get = auth_get(folder, calls)

    async def slow_get(*args: Any, **kwargs: Any) -> Any:
        is_first = not calls
        result = await get(*args, **kwargs)
        await asyncio.sleep(0)
        if fail_first and is_first:
            raise TimeoutError
        return result

    return slow_get


async def test_v2_setup_concurrently(
    token_manager: TokenManager,
) -> None:
    """Test concurrent callers of setup() share its GETs, and so its locations."""

    calls: list[str] = []

    async def setup(ec2: evo2.EvohomeClient) -> list[evo2.Location]:
        await ec2.setup()
        return ec2.locations

    with patch(
        "evohomeasync2.auth.Auth.get", _slow_get(FIXTURES_V2 / "default", calls)
    ):
        ec2 = evo2.EvohomeClient(token_manager)
        results = await asyncio.gather(setup(ec2), setup(ec2), setup(ec2))

    assert _paths(calls) == ["userAccount", "location/installationInfo"]
    assert all(r is ec2.locations for r in results)


async def test_v2_setup_concurrently_first_fails(
    token_manager: TokenManager,
) -> None:
    """Test if a caller of setup() fails, one that was waiting for it tries again."""

    with patch(
        "evohomeasync2.auth.Auth.get",
        _slow_get(FIXTURES_V2 / "default", [], fail_first=True),
    ):
        ec2 = evo2.EvohomeClient(token_manager)
        results = await asyncio.gather(ec2.setup(), ec2.setup(), return_exceptions=True)

    assert [type(r) for r in results] == [TimeoutError, type(None)]
    assert ec2.locations


async def test_v1_setup_concurrently(
    session_manager: SessionManager,
) -> None:
    """Test concurrent callers of setup() share its GETs, and so its locations.

    As does a get_status(), but it then does its own GET (as its status is the latest).
    """

    calls: list[str] = []

    async def setup(ec1: evo1.EvohomeClient) -> list[evo1.Location]:
        await ec1.setup()
        return ec1.locations

    async def get_status(ec1: evo1.EvohomeClient) -> list[evo1.Location]:
        await ec1.get_status()
        return ec1.locations

    with patch("evohomeasync.auth.Auth.get", _slow_get(FIXTURES_V1 / "default", calls)):
        ec1 = evo1.EvohomeClient(session_manager)
        results = await asyncio.gather(setup(ec1), setup(ec1))

        assert _paths(calls) == ["accountInfo", "locations"]
        assert all(r is ec1.locations for r in results)

        calls.clear()
        ec1 = evo1.EvohomeClient(session_manager)
        results = await asyncio.gather(setup(ec1), get_status(ec1))

    assert _paths(calls) == ["accountInfo", "locations", "locations"]
    assert all(r is ec1.locations for r in results)


async def test_v1_setup_once(
    session_manager: SessionManager,
) -> None:
    """Test setup() makes no API calls once the config is retrieved (as for v2)."""

    calls: list[str] = []

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "default", calls)):
        ec1 = evo1.EvohomeClient(session_manager)

        await ec1.setup()  # the user info, and then the config/status of locations
        assert calls[0] == "accountInfo"
        assert calls[1].startswith("locations?userId=")

        calls.clear()
        await ec1.setup()

    assert calls == []


# a client of either API, made with the credentials manager of its API
type _NewClient = Callable[
    [SessionManager, TokenManager], evo1.EvohomeClient | evo2.EvohomeClient
]


def _new_v1(session_manager: SessionManager, _: TokenManager) -> evo1.EvohomeClient:
    return evo1.EvohomeClient(session_manager)


def _new_v2(_: SessionManager, token_manager: TokenManager) -> evo2.EvohomeClient:
    return evo2.EvohomeClient(token_manager)


@pytest.mark.parametrize(
    ("api", "client", "fixtures"),
    [
        pytest.param(evo1, _new_v1, FIXTURES_V1, id="v1"),
        pytest.param(evo2, _new_v2, FIXTURES_V2, id="v2"),
    ],
)
async def test_vx_setup_fails_cleanly(
    session_manager: SessionManager,
    token_manager: TokenManager,
    api: ModuleType,
    client: _NewClient,
    fixtures: Path,
) -> None:
    """Test a failure while creating the locations leaves no (partial) config.

    So that the next call retries it (rather than treating it as done).
    """

    error = api.EvohomeError("unable to create the location")

    with patch(f"{api.__name__}.auth.Auth.get", auth_get(fixtures / "default")):
        ec = client(session_manager, token_manager)

        with (
            patch(f"{api.__name__}.main.create_location", side_effect=error),
            pytest.raises(api.EvohomeError) as err,
        ):
            await ec.setup()

        assert err.value is error

        with pytest.raises(api.NotFetchedError):
            _ = ec.locations
        with pytest.raises(api.NotFetchedError):
            _ = ec.location_by_id

        await ec.setup()  # retries the config, rather than treating it as done

    assert ec.locations
    assert list(ec.location_by_id.values()) == ec.locations


async def test_v2_location_tcs(
    token_manager: TokenManager,
) -> None:
    """Test Location.tcs is the TCS of a location (each has 0-1 TCSs)."""

    with patch("evohomeasync2.auth.Auth.get", auth_get(FIXTURES_V2 / "system_004")):
        ec2 = evo2.EvohomeClient(token_manager)
        await ec2.setup()

    *locs, loc_sans_gwy = ec2.locations  # the last location has no gateway

    for loc in locs:
        assert loc.tcs is loc.gateways[0].systems[0]

    assert loc_sans_gwy.tcs is None


@pytest.mark.parametrize(
    "fixture",
    [
        pytest.param("null_system_1", id="no_gateway"),
        pytest.param("null_system_2", id="no_tcs"),
    ],
)
async def test_v2_location_tcs_none(
    token_manager: TokenManager,
    fixture: str,
) -> None:
    """Test Location.tcs is None if the location has no TCS."""

    with patch("evohomeasync2.auth.Auth.get", auth_get(FIXTURES_V2 / fixture)):
        ec2 = evo2.EvohomeClient(token_manager)
        await ec2.setup()

    assert get_loc(ec2).tcs is None


async def test_v1_location_tcs(
    session_manager: SessionManager,
) -> None:
    """Test Location.tcs has the location's devices, or is None if it has none."""

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "default")):
        ec1 = evo1.EvohomeClient(session_manager)
        await ec1.setup()

    loc = get_loc(ec1)
    assert (tcs := loc.tcs) is not None
    assert tcs is loc.gateways[0].systems[0]
    assert tcs.hotwater is not None  # the default/ fixture has a DHW

    dev_ids = {str(d["device_id"]) for d in loc.config["devices"]}
    assert dev_ids == set(tcs.zone_by_id) | {tcs.hotwater.id}

    config = copy.deepcopy(loc.config)
    config["devices"] = []

    assert (await evo1.entities.create_location(ec1, config)).tcs is None


async def test_vx_user_id(
    session_manager: SessionManager,
    token_manager: TokenManager,
) -> None:
    """Test the user id is the same via the v1 and v2 APIs (and is a str).

    The system_009/ fixtures are of the same account, captured at the same time.
    """

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "system_009")):
        ec1 = evo1.EvohomeClient(session_manager)
        await ec1.setup()

    with patch("evohomeasync2.auth.Auth.get", auth_get(FIXTURES_V2 / "system_009")):
        ec2 = evo2.EvohomeClient(token_manager)
        await ec2.setup()

    assert ec1.user_id == ec2.user_id == "2512649"


async def test_vx_location_tcs(
    session_manager: SessionManager,
    token_manager: TokenManager,
) -> None:
    """Test each location's gateway/TCS has the same ids via the v1 and v2 APIs.

    The system_009/ fixtures are of the same (multi-location) account, captured at the
    same time. Its locations are in a different order for each API.
    """

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "system_009")):
        ec1 = evo1.EvohomeClient(session_manager)
        await ec1.setup()

    with patch("evohomeasync2.auth.Auth.get", auth_get(FIXTURES_V2 / "system_009")):
        ec2 = evo2.EvohomeClient(token_manager)
        await ec2.setup()

    def devices(tcs: evo1.ControlSystem | evo2.ControlSystem | None) -> set[str] | None:
        if tcs is None:
            return None
        dhw = {tcs.hotwater.id} if tcs.hotwater else set()
        return {z.id for z in tcs.zones} | dhw

    for loc in ec1.locations + ec2.locations:
        assert len(loc.gateways) <= 1  # a location has 0-1 gateways...
        assert all(len(g.systems) <= 1 for g in loc.gateways)  # ...each with 0-1 TCSs

        gwy = loc.gateways[0] if loc.gateways else None
        assert loc.tcs is (gwy.systems[0] if gwy and gwy.systems else None)

    v1_gwys = {
        loc.id: [(g.id, g.mac_address) for g in loc.gateways] for loc in ec1.locations
    }
    v2_gwys = {
        loc.id: [(g.id, g.mac_address) for g in loc.gateways] for loc in ec2.locations
    }

    assert v1_gwys == v2_gwys
    assert v1_gwys == {
        "2738909": [("2499896", "00D02DEE4E56")],
        "3164610": [],
        "8380809": [("2678129", "00D02D67C990")],
    }

    v1_devs = {loc.id: devices(loc.tcs) for loc in ec1.locations}
    v2_devs = {loc.id: devices(loc.tcs) for loc in ec2.locations}

    assert v1_devs == v2_devs
    assert v1_devs == {
        "2738909": {"3432521"},
        "3164610": None,  # this location has no devices (v1), nor gateway (v2)
        "8380809": {"3744415", "6860918"},
    }


@pytest.mark.parametrize(
    ("evo_cls", "target", "fixtures"),
    [
        pytest.param(_new_v1, "evohomeasync", FIXTURES_V1, id="v1"),
        pytest.param(_new_v2, "evohomeasync2", FIXTURES_V2, id="v2"),
    ],
)
async def test_vx_client_tcs(
    session_manager: SessionManager,
    token_manager: TokenManager,
    evo_cls: _NewClient,
    target: str,
    fixtures: Path,
) -> None:
    """Test the deprecated EvohomeClient.tcs is the TCS of the single location."""

    with patch(f"{target}.auth.Auth.get", auth_get(fixtures / "default")):
        ec = evo_cls(session_manager, token_manager)
        await ec.setup()

    with pytest.warns(DeprecationWarning, match=r"use Location\.tcs"):
        tcs = ec.tcs  # ty: ignore[deprecated]

    assert tcs is ec.locations[0].tcs is not None


@pytest.mark.parametrize(
    ("evo_cls", "api", "fixture", "match"),
    [
        pytest.param(
            _new_v1,
            evo1,
            FIXTURES_V1 / "system_009",
            "not a single location",
            id="v1_multi_location",
        ),
        pytest.param(
            _new_v2,
            evo2,
            FIXTURES_V2 / "system_009",
            "not a single location",
            id="v2_multi_location",
        ),
        pytest.param(
            _new_v2,
            evo2,
            FIXTURES_V2 / "null_system_1",
            "has no TCS",
            id="v2_no_tcs",
        ),
    ],
)
async def test_vx_client_tcs_raises(
    session_manager: SessionManager,
    token_manager: TokenManager,
    *,
    evo_cls: _NewClient,
    api: ModuleType,
    fixture: Path,
    match: str,
) -> None:
    """Test the deprecated EvohomeClient.tcs raises if there is no single TCS."""

    with patch(f"{api.__name__}.auth.Auth.get", auth_get(fixture)):
        ec = evo_cls(session_manager, token_manager)
        await ec.setup()

    with (
        pytest.warns(DeprecationWarning, match=r"use Location\.tcs"),
        pytest.raises(api.ClientStateError, match=match),
    ):
        _ = ec.tcs  # ty: ignore[deprecated]


async def test_v1_location_get_temperatures(
    session_manager: SessionManager,
) -> None:
    """Test the deprecated v1 Location.get_temperatures() is that of its TCS."""

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "default")):
        ec1 = evo1.EvohomeClient(session_manager)
        await ec1.setup()

    loc = ec1.locations[0]
    assert loc.tcs is not None

    with pytest.warns(DeprecationWarning, match=r"use Location\.tcs\.get_temp"):
        temps = await loc.get_temperatures(dont_update_status=True)  # ty: ignore[deprecated]

    assert temps == await loc.tcs.get_temperatures(dont_update_status=True)
    assert temps  # the default fixture has zones


async def test_v1_location_get_temperatures_raises(
    session_manager: SessionManager,
) -> None:
    """Test the deprecated v1 Location.get_temperatures() raises if it has no TCS."""

    with patch("evohomeasync.auth.Auth.get", auth_get(FIXTURES_V1 / "system_009")):
        ec1 = evo1.EvohomeClient(session_manager)
        await ec1.setup()

    loc = ec1.location_by_id["3164610"]  # this location has no devices
    assert loc.tcs is None

    with (
        pytest.warns(DeprecationWarning, match=r"use Location\.tcs\.get_temp"),
        pytest.raises(evo1.ClientStateError, match="has no TCS"),
    ):
        await loc.get_temperatures(dont_update_status=True)  # ty: ignore[deprecated]


@pytest.fixture
def library_loggers() -> Generator[dict[str, logging.Logger]]:
    """Yield the logger of each package, at WARNING (restoring its level afterwards)."""

    loggers = {name: logging.getLogger(name) for name in (evo1.__name__, evo2.__name__)}
    levels = {name: logger.level for name, logger in loggers.items()}

    for logger in loggers.values():
        logger.setLevel(logging.WARNING)

    try:
        yield loggers
    finally:
        for name, logger in loggers.items():
            logger.setLevel(levels[name])


@pytest.mark.parametrize(
    ("debug", "level"),
    [(False, logging.WARNING), (True, logging.DEBUG)],
    ids=["default", "debug"],
)
def test_v1_debug(
    session_manager: SessionManager,
    library_loggers: dict[str, logging.Logger],
    *,
    debug: bool,
    level: int,
) -> None:
    """Test the client changes the level of its logger only if asked to (by debug)."""

    ec1 = evo1.EvohomeClient(session_manager, debug=debug)

    assert ec1.logger is library_loggers["evohomeasync"]
    assert ec1.logger.level == level


@pytest.mark.parametrize(
    ("debug", "level"),
    [(False, logging.WARNING), (True, logging.DEBUG)],
    ids=["default", "debug"],
)
def test_v2_debug(
    token_manager: TokenManager,
    library_loggers: dict[str, logging.Logger],
    *,
    debug: bool,
    level: int,
) -> None:
    """Test the client changes the level of its logger only if asked to (by debug)."""

    ec2 = evo2.EvohomeClient(token_manager, debug=debug)

    assert ec2.logger is library_loggers["evohomeasync2"]
    assert ec2.logger.level == level
