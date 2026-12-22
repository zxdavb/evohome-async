"""Fixtures for the tests of the vendor's APIs (they know of neither v1 nor v2).

Every request is answered by `mock` (an AioResponses), which is active for every test:
so no request can reach the vendor, and one that has not been registered fails (as a
ClientConnectionError, i.e. an ApiCallFailedError of CONNECTION_FAILED). Conversely, a
response that has been registered, but is not requested, is an error of the test.

The client fixtures (ec1, ec2) register the GETs of their setup on `mock`, set up the
client, and then clear its record of requests: so a test sees only its own requests.
Their credentials managers (session_manager, token_manager) are in-memory, one per API,
as a consumer's are (see tests/managers.py): so each test starts with a valid session
id / access token of its own, and no test depends on another.

The conventions of these tests:
- a request is asserted via `mock.assert_called_once_with(url, method, headers=...,
  json=...)`, or, if there are others, via `mock.assert_called_with()` (which is of the
  last request of that method & URL): all of its kwargs are compared, so each must be
  given (an absent body is `json=None`)
- the requests made are in `mock.requests`, by `key(method, url)` (see helpers.py)
- an error is asserted by its exception class, and its `status`, `reason` and
  `details["code"]`
- a recorded response is literal JSON, typed as its `Final[Tcc*T]` (see the vendor.py
  of v1/ and v2/), with its ids, names and addresses redacted
- a test with more than 5 parameters makes them keyword-only (for PLR0917)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import aiohttp
import pytest

from tests.aioresponses import AioResponses

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator


@pytest.fixture
async def client_session() -> AsyncGenerator[aiohttp.ClientSession]:
    """Yield a (real) aiohttp.ClientSession, whose requests `mock` answers."""

    client_session = aiohttp.ClientSession()

    try:
        yield client_session
    finally:
        await client_session.close()


@pytest.fixture(autouse=True)
def mock() -> Generator[AioResponses]:
    """Yield the mock of the vendor's server, for the test to register responses on."""

    with AioResponses() as mock:
        yield mock

        unused = [key for key, responses in mock._registered.items() if responses]
        assert not unused, f"Responses registered, but not requested: {unused}"
