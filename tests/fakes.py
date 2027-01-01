"""The fake vendor of the offline tests (tests/public, tests/internal).

It answers the library's GETs from a folder of fixtures (fixtures_v1/, fixtures_v2/), and
fails any request it does not expect. The fixtures here are re-exported by the conftest
of each suite.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NoReturn
from unittest.mock import AsyncMock, patch

import aiohttp
import probatio as vol
import pytest

from _evohome import exceptions as exc
from _evohome.helpers import convert_keys_to_snake_case
from evohomeasync import EvohomeClient as EvohomeClientV1
from evohomeasync2 import ControlSystem, EvohomeClient as EvohomeClientV2, Gateway
from tests.common import get_loc
from tests.managers import (
    SessionManager,
    TokenManager,
    session_manager_with_valid_session,
    token_manager_with_valid_token,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Generator

    from aiohttp.typedefs import StrOrURL

    from _evohome.helpers import Validator
    from evohomeasync2 import HotWater, Location, Zone
    from evohomeasync2.auth import Auth


type JsonValueType = (
    dict[str, "JsonValueType"] | list["JsonValueType"] | str | int | float | bool | None
)
type JsonArrayType = list["JsonValueType"]
type JsonObjectType = dict[str, "JsonValueType"]


@pytest.fixture(autouse=True)
def fail_on_unmocked_request() -> Generator[None]:
    """Fail any test that makes a request it hasn't mocked, so none reach the vendor.

    A test that expects a request mocks it above the wire (e.g. by patching
    AbstractAuth.request()), so only an unexpected request reaches the ClientSession.
    (Tests of requests on the wire are in tests/restful.)
    """

    async def _request(
        self: aiohttp.ClientSession, method: str, str_or_url: StrOrURL, **kwargs: Any
    ) -> NoReturn:
        # not the payload, as a POST to the auth server would include the credentials
        pytest.fail(f"Unexpected {method} {str_or_url}")

    with patch.object(aiohttp.ClientSession, "_request", _request):
        yield


@pytest.fixture
def put_requests() -> Generator[AsyncMock]:
    """Answer each of the library's requests as a successful PUT, and yield their mock.

    The client fixtures answer the GETs: any other request (i.e. a PUT) is answered with
    the id of a comm task (see PUT_RESPONSE_V2), and recorded, so a test can check what
    was sent (or that nothing was).
    """

    with patch(
        "_evohome.auth.AbstractAuth.request",
        new_callable=AsyncMock,
        return_value=PUT_RESPONSE_V2,
    ) as mock:
        yield mock


@pytest.fixture
def no_faults() -> Generator[None]:
    """Have no active faults of any v2 gateway or TCS, whatever their status says.

    Some of the systems have lost communications, so a restore can't be confirmed.
    """

    with (
        patch.object(Gateway, "active_faults", ()),
        patch.object(ControlSystem, "active_faults", ()),
    ):
        yield


@pytest.fixture  # @pytest_asyncio.fixture(scope="session", loop_scope="session")
async def client_session() -> AsyncGenerator[aiohttp.ClientSession]:
    """Yield an aiohttp.ClientSession (never faked)."""

    client_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))

    try:
        yield client_session
    finally:
        await client_session.close()


@lru_cache
def load_fixture(file: Path) -> JsonArrayType | JsonObjectType:
    """Load a file fixture."""

    data = json.loads(Path(file).read_text())

    if not isinstance(data, dict | list):
        pytest.fail(f"Fixture is not a JSON object or array: {file}")
    return data


# the vendor's response to a successful PUT: the id of its comm task
PUT_RESPONSE_V2: Final = {"id": "1234567890"}

FIXTURES_V1 = Path(__file__).parent / "fixtures_v1"
FIXTURES_V2 = Path(__file__).parent / "fixtures_v2"


def _load_fixture(folder: Path, file_name: str) -> JsonArrayType | JsonObjectType:
    """Load a fixture file; fail the test if it is not present.

    There is no fallback to the default folder.
    """

    try:
        return load_fixture(folder / file_name)
    except FileNotFoundError:
        pytest.fail(f"Fixture file not found: {file_name}")


def _load_schedule_fixture(
    folder: Path, file_name: str
) -> JsonArrayType | JsonObjectType:
    """Load a schedule fixture; fall back to default/ if not present.

    Schedule files are generic enough to share across systems.
    """

    try:
        try:
            return load_fixture(folder / file_name)
        except FileNotFoundError:
            return load_fixture(folder.parent / "default" / file_name)
    except FileNotFoundError:
        pytest.fail(f"Fixture file not found: {file_name}")


def _load_object_fixture(folder: Path, file_name: str) -> JsonObjectType:
    """Load a fixture file that is a JSON object."""

    data = _load_fixture(folder, file_name)
    if not isinstance(data, dict):
        pytest.fail(f"Fixture is not a JSON object: {file_name}")
    return data


def _load_array_fixture(folder: Path, file_name: str) -> JsonArrayType:
    """Load a fixture file that is a JSON array."""

    data = _load_fixture(folder, file_name)
    if not isinstance(data, list):
        pytest.fail(f"Fixture is not a JSON array: {file_name}")
    return data


def user_info_fixture(folder: Path) -> JsonObjectType:
    """Load the JSON of the v1 user information."""
    return _load_object_fixture(folder, "user_info.json")


def user_locs_fixture(folder: Path) -> JsonArrayType:
    """Load the JSON of the v1 user installation (locations)."""
    return _load_array_fixture(folder, "user_locs.json")


def user_account_fixture(folder: Path) -> JsonObjectType:
    """Load the JSON of the user installation."""
    return _load_object_fixture(folder, "user_account.json")


def user_locations_config_fixture(folder: Path) -> JsonArrayType:
    """Load the JSON of the config of a user's installation (a list of locations)."""
    return _load_array_fixture(folder, "user_locations.json")


def location_status_fixture(folder: Path, loc_id: str) -> JsonObjectType:
    """Load the JSON of the status of a location."""
    return _load_object_fixture(folder, f"status_{loc_id}.json")


def zone_schedule_fixture(folder: Path, zon_type: str, zon_id: str) -> JsonObjectType:
    """Load the JSON of the schedule of a dhw/zone.

    Use the dhw/zone's own schedule (schedule_{id}.json), if the fixture has one.
    """

    try:
        schedule = load_fixture(folder / f"schedule_{zon_id}.json")
    except FileNotFoundError:
        schedule = _load_schedule_fixture(
            folder,
            f"schedule_{'dhw' if zon_type == 'domesticHotWater' else 'zone'}.json",
        )

    assert isinstance(schedule, dict), schedule  # a schedule is a JSON object
    return schedule


def auth_get(
    fixture: Path, urls: list[str] | None = None
) -> Callable[[Any, str, Validator[Any]], Any]:
    """Return a mock of Auth.get() for both v1 and v2 API.

    If given a list, append the URL of each GET to it.
    """

    get = _auth_get(fixture)

    if urls is None:
        return get

    async def recording_get[T](self: object, url: str, /, schema: Validator[T]) -> T:
        urls.append(url)
        result: T = await get(self, url, schema)
        return result

    return recording_get


def _get_comm_task[T](url: str, schema: Validator[T]) -> T:
    """Return the comm task of any PUT (see PUT_RESPONSE_V2), as having succeeded."""

    # f"commTasks?commTaskId={task_id}"
    task_id = url.rsplit("=", maxsplit=1)[-1]
    return schema({"commtask_id": task_id, "state": "Succeeded"})


def _auth_get(fixture: Path) -> Callable[[Any, str, Validator[Any]], Any]:
    """Return a mock of Auth.get() for both v1 and v2 API."""

    def _get[T](url: str, schema: Validator[T]) -> T:
        # mirror what auth.request() + auth.get() do: snake-case keys, then apply
        # the schema the model passes (it is required) so enum values are coerced to members
        # (a failure of that schema is wrapped by get(), below)
        data: object

        # "accountInfo"
        if "accountInfo" in url:
            data = convert_keys_to_snake_case(user_info_fixture(fixture)["userInfo"])
            return schema(data)

        # f"locations?userId={usr_id}&allData=True"
        if "locations" in url:
            data = convert_keys_to_snake_case(user_locs_fixture(fixture))
            return schema(data)

        # "userAccount"
        if "userAccount" in url:
            data = convert_keys_to_snake_case(user_account_fixture(fixture))
            return schema(data)

        # f"location/installationInfo?userId={usr_id}&includeTemperatureControlSystems=True"
        if "installationInfo" in url:
            data = convert_keys_to_snake_case(user_locations_config_fixture(fixture))
            return schema(data)

        # f"{_TCC_TYPE}/{id}/status?includeTemperatureControlSystems=True"
        if "status" in url:
            data = convert_keys_to_snake_case(
                location_status_fixture(fixture, url.split("/")[1])
            )
            return schema(data)

        # f"{_TCC_TYPE}/{id}/schedule"
        if "schedule" in url:
            data = convert_keys_to_snake_case(
                zone_schedule_fixture(fixture, *url.split("/")[:2])
            )
            return schema(data)

        pytest.fail(f"Unexpected/unknown URL: {url}")

    async def get[T](
        self: object,
        url: str,
        /,
        schema: Validator[T],
    ) -> T:
        try:
            return (
                _get_comm_task(url, schema) if "commTasks" in url else _get(url, schema)
            )
        except vol.Invalid as err:  # as does Auth.get()
            raise exc.BadApiResponseError(
                f"GET {url}: response is invalid: {err}"
            ) from err

    return get


# #####################################################################################


@pytest.fixture
def session_manager(
    credentials: tuple[str, str],
    client_session: aiohttp.ClientSession,
) -> SessionManager:
    """Return an in-memory session manager (v1), with a valid session id."""
    return session_manager_with_valid_session(credentials, client_session)


@pytest.fixture
def token_manager(
    credentials: tuple[str, str],
    client_session: aiohttp.ClientSession,
) -> TokenManager:
    """Return an in-memory token manager (v2), with a valid access token."""
    return token_manager_with_valid_token(credentials, client_session)


@pytest.fixture
async def ec1(
    session_manager: SessionManager,
    fixture_folder: Path,
) -> AsyncGenerator[EvohomeClientV1]:
    """Yield an instance of a v1 EvohomeClient."""

    with patch("evohomeasync.auth.Auth.get", auth_get(fixture_folder)):
        ec1 = EvohomeClientV1(session_manager)

        await ec1.setup()

        try:
            yield ec1
        finally:
            pass


@pytest.fixture
async def ec2(
    token_manager: TokenManager,
    fixture_folder: Path,
) -> AsyncGenerator[EvohomeClientV2]:
    """Yield an instance of a v2 EvohomeClient."""

    with patch("evohomeasync2.auth.Auth.get", auth_get(fixture_folder)):
        ec2 = EvohomeClientV2(token_manager)

        await ec2.setup()
        for loc in ec2.locations:
            await loc.get_status()

        try:
            yield ec2
        finally:
            pass


@pytest.fixture
def auth(
    ec2: EvohomeClientV2,
) -> Auth:
    """Return the Auth object of the client (e.g. to create a CommTask)."""
    return ec2.auth


@pytest.fixture
def loc(
    ec2: EvohomeClientV2,
) -> Location:
    """Return the location under test (see get_loc()), with its config and status.

    Fail the test if there is none, as then the test is using the wrong fixture.
    """
    try:
        return get_loc(ec2)
    except IndexError:
        pytest.fail("The user has no location")


@pytest.fixture
def tcs(
    loc: Location,
) -> ControlSystem:
    """Return the TCS of the location under test.

    Fail the test if there is none, as then the test is using the wrong fixture.
    """
    if (tcs := loc.tcs) is None:
        pytest.fail("The location under test has no TCS")
    return tcs


@pytest.fixture
def zone(
    tcs: ControlSystem,
) -> Zone:
    """Return the first zone of the TCS under test.

    Fail the test if there is none, as then the test is using the wrong fixture.
    """
    if not tcs.zones:
        pytest.fail("The TCS under test has no zones")
    return tcs.zones[0]


@pytest.fixture
def dhw(
    tcs: ControlSystem,
) -> HotWater:
    """Return the DHW of the TCS under test.

    Fail the test if there is none, as then the test is using the wrong fixture.
    """
    if (dhw := tcs.hotwater) is None:
        pytest.fail("The TCS under test has no DHW")
    return dhw
