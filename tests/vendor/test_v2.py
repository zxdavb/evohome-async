"""Replay the v2 cases against the vendor's servers (see tests/restful/v2/vendor.py).

Each case's request is made as listed (with the ids of the user under test), and its
answer is checked in status, content type and shape (not values). A recorded case's
answer is the one that tests/restful mocks; a probe's is of the vendor's API only (so
this suite covers more than tests/restful). Every PUT is made (as is), so changes the
test system; its comm task is checked only if _DBG_WAIT_FOR_COMM_TASKS (conftest.py).

The token POSTs (off the base URL) are tested here too, each as is its twin of
tests/restful/v2/test_auth.py.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime as dt, timedelta as td
from http import HTTPMethod as M, HTTPStatus as S
from typing import TYPE_CHECKING, Final

import pytest

from _evohome.helpers import TCC_DTM_STRFTIME
from evohomeasync2.auth import Auth
from evohomeasync2.schemas.account import TCC_GET_COMM_TASK, TCC_GET_USR_ACCOUNT
from evohomeasync2.schemas.config import TCC_GET_USR_LOCATIONS
from tests.const import (
    _DBG_TEST_CRED_URLS,
    _DBG_USE_REAL_AIOHTTP,
    _DBG_WAIT_FOR_COMM_TASKS,
    HEADERS_BASE,
    HEADERS_CRED_V2,
    TIMEOUT_COMM_TASK,
    URL_BASE_V2,
    URL_CRED_V2,
)
from tests.restful.cases import Call, Expect
from tests.restful.v2.vendor import CASES, INC_TCS, TASK

from .common import Answer, check, replay

if TYPE_CHECKING:
    import aiohttp

    from evohome_cli.auth import TokenCacheManager


pytestmark = pytest.mark.skipif(
    not _DBG_USE_REAL_AIOHTTP, reason="requires the vendor's servers"
)

CASES_V2: Final = [  # i.e. tests/restful/v2/vendor.py's
    pytest.param(c.call, c.expect, id=c.id) for c in CASES
]


@pytest.fixture
def auth(
    credentials_manager: TokenCacheManager,
    client_session: aiohttp.ClientSession,
) -> Auth:
    """Return the client's Auth (with its access token, from the cache if valid)."""
    return Auth(credentials_manager, client_session)


@pytest.fixture
async def ids(
    auth: Auth,
) -> dict[str, object]:
    """Return the ids of the user's first location, and its entities (and more).

    Also an until (an hour hence), and the schedules of its first zone and its DHW (to
    PUT back as they are). A key is absent if the location has no such entity.
    """

    usr = TCC_GET_USR_ACCOUNT(await auth._make_request(M.GET, "userAccount"))
    locs = TCC_GET_USR_LOCATIONS(
        await auth._make_request(
            M.GET, f"location/installationInfo?userId={usr['userId']}&{INC_TCS}"
        )
    )

    gwy = locs[0]["gateways"][0]
    tcs = gwy["temperatureControlSystems"][0]

    result: dict[str, object] = {
        "usr": usr["userId"],
        "loc": locs[0]["locationInfo"]["locationId"],
        "gwy": gwy["gatewayInfo"]["gatewayId"],
        "tcs": tcs["systemId"],
        "zon": tcs["zones"][0]["zoneId"],
        "until": (dt.now(tz=UTC) + td(hours=1)).strftime(TCC_DTM_STRFTIME),
    }
    result["zon_schedule"] = await auth._make_request(
        M.GET, f"temperatureZone/{result['zon']}/schedule"
    )
    if "dhw" in tcs:
        result["dhw"] = tcs["dhw"]["dhwId"]
        result["dhw_schedule"] = await auth._make_request(
            M.GET, f"domesticHotWater/{result['dhw']}/schedule"
        )
    return result


async def _wait_for_task(
    auth: Auth,
    task_id: str,
) -> str:
    """Poll a comm task until it ends (its state is Succeeded or Failed).

    Return its final state, or skip the test after TIMEOUT_COMM_TASK seconds (e.g. as
    the gateway is offline, when its tasks never end).
    """

    try:
        async with asyncio.timeout(TIMEOUT_COMM_TASK):
            while True:
                task = TCC_GET_COMM_TASK(
                    await auth._make_request(M.GET, f"commTasks?commTaskId={task_id}")
                )
                if task["state"] in ("Succeeded", "Failed"):
                    return task["state"]
                await asyncio.sleep(1)
    except TimeoutError:
        pytest.skip(f"Comm task {task_id} did not end in {TIMEOUT_COMM_TASK}s")


@pytest.mark.parametrize(("call", "expect"), CASES_V2)
async def test_replay(
    auth: Auth,
    ids: dict[str, object],
    call: Call,
    expect: Expect,
) -> None:
    """The vendor answers each recorded request as recorded."""

    answer: Answer = await replay(auth, call, ids)

    check(answer, expect)

    if answer.status == S.CREATED and _DBG_WAIT_FOR_COMM_TASKS:
        state = await _wait_for_task(auth, answer.body["id"])
        assert state == expect.task, (call, answer)


async def test_comm_task_id_normalised(
    auth: Auth,
    ids: dict[str, object],
) -> None:
    """A zero-padded comm task id is that of the same task (its id is normalised)."""

    call = Call(
        M.PUT, "temperatureZone/{zon}/heatSetpoint", {"setpointMode": "FollowSchedule"}
    )
    answer = await replay(auth, call, ids)
    check(answer, TASK)

    task_id = answer.body["id"]
    task = TCC_GET_COMM_TASK(
        await auth._make_request(M.GET, f"commTasks?commTaskId=0{task_id}")
    )
    assert task["commtaskId"] == task_id


@pytest.mark.parametrize(
    "path",
    [
        "WebAPI/emea/api/v1/useraccount",
        "WebAPI/emea/api/v1/USERACCOUNT",
        "webapi/EMEA/API/V1/userAccount",
        "WEBAPI/EMEA/API/V1/USERACCOUNT",
    ],
)
async def test_url_case_insensitive(
    auth: Auth,
    path: str,
) -> None:
    """The path of a URL (including its base path) is case-insensitive."""

    url = f"{URL_BASE_V2.split('/WebAPI')[0]}/{path}"
    async with auth.websession.get(url, headers=await auth._headers({})) as rsp:
        assert rsp.status == S.OK, url
        TCC_GET_USR_ACCOUNT(await rsp.json())


@pytest.mark.parametrize(
    ("usr_key", "tcs_key"),
    [
        ("USERID", "INCLUDETEMPERATURECONTROLSYSTEMS"),
        ("userid", "includetemperaturecontrolsystems"),
        ("UserId", "IncludeTemperatureControlSystems"),
    ],
)
async def test_query_case_insensitive(
    auth: Auth,
    ids: dict[str, object],
    usr_key: str,
    tcs_key: str,
) -> None:
    """The query keys of a URL are case-insensitive (but are recognised)."""

    url = f"location/installationInfo?{usr_key}={{usr}}&{tcs_key}=True"
    check(
        await replay(auth, Call(M.GET, url), ids),
        Expect(S.OK, schema=TCC_GET_USR_LOCATIONS),
    )


async def test_bearer_invalid(
    client_session: aiohttp.ClientSession,
) -> None:
    """A bad access token is a 401 (Unauthorized, 'Unauthorized.')."""

    headers = HEADERS_BASE | {"Authorization": "bearer bad access token"}
    async with client_session.get(f"{URL_BASE_V2}/userAccount", headers=headers) as rsp:
        assert rsp.status == S.UNAUTHORIZED
        body = await rsp.json()

    assert body == [{"code": "Unauthorized", "message": "Unauthorized."}]


@pytest.mark.skipif(not _DBG_TEST_CRED_URLS, reason="may invalidate the token cache")
async def test_token(
    client_session: aiohttp.ClientSession,
    credentials: tuple[str, str],
) -> None:
    """The token POST: a password grant, then a refresh grant (each a 200)."""

    data = {
        "grant_type": "password",
        "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
        "Username": credentials[0],
        "Password": credentials[1],
    }
    async with client_session.post(
        URL_CRED_V2, headers=HEADERS_CRED_V2, data=data
    ) as rsp:
        assert rsp.status == S.OK
        token = await rsp.json()

    data = {
        "grant_type": "refresh_token",
        "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
        "refresh_token": token["refresh_token"],
    }
    async with client_session.post(
        URL_CRED_V2, headers=HEADERS_CRED_V2, data=data
    ) as rsp:
        assert rsp.status == S.OK


async def test_refresh_grant_invalid(
    client_session: aiohttp.ClientSession,
) -> None:
    """A bad (or expired) refresh token is a 400 (invalid_grant).

    Unlike a bad password, it does not count towards the vendor's rate limit (a 429):
    only a password grant does.
    """

    data = {
        "grant_type": "refresh_token",
        "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
        "refresh_token": "bad refresh token",
    }
    async with client_session.post(
        URL_CRED_V2, headers=HEADERS_CRED_V2, data=data
    ) as rsp:
        assert rsp.status == S.BAD_REQUEST
        assert await rsp.json() == {"error": "invalid_grant"}


@pytest.mark.skipif(not _DBG_TEST_CRED_URLS, reason="may invalidate the token cache")
async def test_token_invalid(
    client_session: aiohttp.ClientSession,
) -> None:
    """Bad credentials are a 400 (invalid_grant)."""

    data = {
        "grant_type": "password",
        "scope": "EMEA-V1-Basic EMEA-V1-Anonymous",
        "Username": "x",
        "Password": "",
    }
    async with client_session.post(
        URL_CRED_V2, headers=HEADERS_CRED_V2, data=data
    ) as rsp:
        assert rsp.status == S.BAD_REQUEST
        assert await rsp.json() == {"error": "invalid_grant"}
