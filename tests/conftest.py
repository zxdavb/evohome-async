"""Fixtures shared by the offline tests and the real-API tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import aiohttp
import pytest

from .const import TEST_PASSWORD, TEST_USERNAME, TIMEOUT_REAL_AIOHTTP

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture  # @pytest_asyncio.fixture(scope="session", loop_scope="session")
async def client_session() -> AsyncGenerator[aiohttp.ClientSession]:
    """Yield an aiohttp.ClientSession (for the vendor's servers).

    The offline suites (tests/public, tests/internal, tests/restful) override this.
    """

    client_session = aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=TIMEOUT_REAL_AIOHTTP)
    )

    try:
        yield client_session
    finally:
        await client_session.close()


@pytest.fixture(scope="session")
def credentials() -> tuple[str, str]:
    """Return a username and a password."""

    username: str = TEST_USERNAME
    password: str = TEST_PASSWORD

    return username, password
