"""Replay the v1 cases against the vendor's servers (see tests/restful/v1/vendor.py).

Each case's request is made as listed (with the ids of the user under test), and its
answer is checked in status, content type and shape (not values). A recorded case's
answer is the one that tests/restful mocks; a probe's is of the vendor's API only (so
this suite covers more than tests/restful). Every PUT is made (as is), so changes the
test system; its comm task is checked only if _DBG_WAIT_FOR_COMM_TASKS (conftest.py).

A PUT to a device that is not alive (i.e. its gateway is offline) is a 400
(DeviceIsLost), whatever its body: so a PUT that would be a 201 is expected to be that,
if its device is lost (e.g. the test system's, 2026-11-04 to 13, its gateway offline).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod as M, HTTPStatus as S
from typing import TYPE_CHECKING, Final

import pytest

from evohomeasync.auth import _APPLICATION_ID, Auth
from evohomeasync.schemas import (
    TCC_GET_COMM_TASK,
    TCC_GET_USR_INFO,
    TCC_GET_USR_LOCS,
    TCC_POST_USR_SESSION,
)
from tests.const import (
    _DBG_TEST_CRED_URLS,
    _DBG_USE_REAL_AIOHTTP,
    _DBG_WAIT_FOR_COMM_TASKS,
    HEADERS_BASE,
    HEADERS_CRED_V1,
    TIMEOUT_COMM_TASK_V1,
    URL_BASE_V1,
    URL_CRED_V1,
)
from tests.restful.cases import Call, Expect
from tests.restful.v1.vendor import DEVICE_IS_LOST, GETS, PUTS

from .common import Answer, check, replay

if TYPE_CHECKING:
    import aiohttp

    from evohome_cli.auth import TokenCacheManager


pytestmark = pytest.mark.skipif(
    not _DBG_USE_REAL_AIOHTTP, reason="requires the vendor's servers"
)

_LOCAL_STRFTIME: Final = "%Y-%m-%dT%H:%M:%S"  # i.e. a nextTime (local, without a Z)

GETS_V1: Final = [  # i.e. tests/restful/v1/vendor.py's
    pytest.param(c.call, c.expect, id=c.id) for c in GETS
]
PUTS_V1: Final = [pytest.param(c.call, c.expect, c.device, id=c.id) for c in PUTS]


@pytest.fixture
def auth(
    credentials_manager: TokenCacheManager,
    client_session: aiohttp.ClientSession,
) -> Auth:
    """Return the client's Auth (with its session id, from the cache if valid)."""
    return Auth(credentials_manager, client_session)


@pytest.fixture
async def ids(
    auth: Auth,
) -> dict[str, object]:
    """Return the ids of the user's first location, and its devices (and more).

    Also whether each device is alive, the first zone's current setpoint and mode, the
    DHW's current mode, and a nextTime (an hour hence, in the location's local time).
    A key is absent if the location has no such device.
    """

    usr = TCC_GET_USR_INFO(await auth._make_request(M.GET, "accountInfo"))
    locs = TCC_GET_USR_LOCS(
        await auth._make_request(
            M.GET, f"locations?userId={usr['userID']}&allData=True"
        )
    )

    loc = locs[0]
    offset = td(minutes=loc["timeZone"]["currentOffsetMinutes"])

    result: dict[str, object] = {
        "usr": usr["userID"],
        "loc": loc["locationID"],
        "until_local": (dt.now(tz=UTC) + offset + td(hours=1)).strftime(
            _LOCAL_STRFTIME
        ),
    }

    for dev in loc["devices"]:
        values = dict(dev["thermostat"]["changeableValues"])
        if dev["thermostatModelType"] == "DOMESTIC_HOT_WATER" and "dhw" not in result:
            result |= {"dhw": dev["deviceID"], "dhw_alive": dev["isAlive"]}
            result["dhw_mode"] = values["mode"]
        elif "zon" not in result:
            result |= {"zon": dev["deviceID"], "zon_alive": dev["isAlive"]}
            result["zon_mode"] = values["mode"]
            setpoint = values["heatSetpoint"]
            assert isinstance(setpoint, dict)  # mypy
            result["zon_setpoint"] = setpoint["value"]

    return result


async def _wait_for_task(
    auth: Auth,
    task_id: str,
) -> str:
    """Poll a comm task until it ends (its state is Succeeded or Failed).

    Return its final state, or skip the test after TIMEOUT_COMM_TASK_V1 seconds (e.g.
    as the gateway is offline, when its tasks never end).
    """

    try:
        async with asyncio.timeout(TIMEOUT_COMM_TASK_V1):
            while True:
                task = TCC_GET_COMM_TASK(
                    await auth._make_request(M.GET, f"commTasks?commTaskId={task_id}")
                )
                if task["state"] in ("Succeeded", "Failed"):
                    return task["state"]
                await asyncio.sleep(1)
    except TimeoutError:
        pytest.skip(f"Comm task {task_id} did not end in {TIMEOUT_COMM_TASK_V1}s")


async def _replay_and_check(
    auth: Auth,
    ids: dict[str, object],
    call: Call,
    expect: Expect,
) -> None:
    """Replay the request, check its answer, and (maybe) check its comm task."""

    answer: Answer = await replay(auth, call, ids)

    check(answer, expect)

    if answer.status == S.CREATED and _DBG_WAIT_FOR_COMM_TASKS:
        state = await _wait_for_task(auth, str(answer.body["id"]))
        assert state == expect.task, (call, answer)


@pytest.mark.parametrize(("call", "expect"), GETS_V1)
async def test_replay_get(
    auth: Auth,
    ids: dict[str, object],
    call: Call,
    expect: Expect,
) -> None:
    """The vendor answers each recorded request as recorded."""

    await _replay_and_check(auth, ids, call, expect)


@pytest.mark.parametrize(("call", "expect", "device"), PUTS_V1)
async def test_replay_put(
    auth: Auth,
    ids: dict[str, object],
    call: Call,
    expect: Expect,
    device: str | None,
) -> None:
    """The vendor answers each recorded PUT as recorded (DeviceIsLost if it is lost)."""

    if device is not None and ids.get(f"{device}_alive") is False:
        expect = DEVICE_IS_LOST

    await _replay_and_check(auth, ids, call, expect)


@pytest.mark.parametrize(
    "path",
    [
        "WebAPI/api/accountinfo",
        "WebAPI/api/ACCOUNTINFO",
        "webapi/API/accountInfo",
        "WEBAPI/API/ACCOUNTINFO",
    ],
)
async def test_url_case_insensitive(
    auth: Auth,
    path: str,
) -> None:
    """The path of a URL (including its base path) is case-insensitive."""

    url = f"{URL_BASE_V1.split('/WebAPI')[0]}/{path}"
    async with auth.websession.get(url, headers=await auth._headers({})) as rsp:
        assert rsp.status == S.OK, url
        TCC_GET_USR_INFO(await rsp.json())


@pytest.mark.parametrize(
    "url",
    [
        "locations?USERID={usr}&ALLDATA=True",
        "locations?userid={usr}&alldata=True",
        "LOCATIONS?UserId={usr}&AllData=True",
    ],
)
async def test_query_case_insensitive(
    auth: Auth,
    ids: dict[str, object],
    url: str,
) -> None:
    """The query keys of a URL are case-insensitive (but are recognised)."""

    check(
        await replay(auth, Call(M.GET, url), ids),
        Expect(S.OK, schema=TCC_GET_USR_LOCS),
    )


async def test_session_id_invalid(
    client_session: aiohttp.ClientSession,
) -> None:
    """A bad session id is a 401 (Unauthorized, 'Unauthorized')."""

    headers = HEADERS_BASE | {"sessionId": "bad session id"}
    async with client_session.get(f"{URL_BASE_V1}/accountInfo", headers=headers) as rsp:
        assert rsp.status == S.UNAUTHORIZED
        body = await rsp.json()

    assert body == [{"code": "Unauthorized", "message": "Unauthorized"}]


@pytest.mark.skipif(not _DBG_TEST_CRED_URLS, reason="may invalidate the token cache")
async def test_session(
    client_session: aiohttp.ClientSession,
    credentials: tuple[str, str],
) -> None:
    """The session POST of good credentials is a 200."""

    data = {
        "applicationId": _APPLICATION_ID,
        "username": credentials[0],
        "password": credentials[1],
    }
    async with client_session.post(
        URL_CRED_V1, headers=HEADERS_CRED_V1, data=data
    ) as rsp:
        assert rsp.status == S.OK
        TCC_POST_USR_SESSION(await rsp.json())


@pytest.mark.skipif(not _DBG_TEST_CRED_URLS, reason="may invalidate the token cache")
async def test_session_invalid(
    client_session: aiohttp.ClientSession,
) -> None:
    """Bad credentials are a 401 (EmailOrPasswordIncorrect)."""

    data = {"applicationId": _APPLICATION_ID, "username": "x", "password": ""}
    async with client_session.post(
        URL_CRED_V1, headers=HEADERS_CRED_V1, data=data
    ) as rsp:
        assert rsp.status == S.UNAUTHORIZED
        body = await rsp.json()

    assert body[0]["code"] == "EmailOrPasswordIncorrect"
