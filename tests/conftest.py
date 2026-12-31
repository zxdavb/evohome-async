"""Fixtures shared by the offline tests and the real-API tests."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import aiohttp
import pytest

from .const import TEST_PASSWORD, TEST_USERNAME, TIMEOUT_REAL_AIOHTTP

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


_VENDOR_TESTS: Final = Path(__file__).parent / "vendor"


def pytest_xdist_make_scheduler(config: pytest.Config, log: Any) -> object:
    """Run tests in parallel (e.g. -n 4), but all of tests/vendor in the same worker.

    So the tests of tests/vendor never run in parallel, whatever --dist is.
    """

    def split_scope(nodeid: str) -> str:
        """Return the scope of a test: those with the same scope share a worker."""

        path = config.rootpath / nodeid.partition("::")[0]
        return "vendor" if path.is_relative_to(_VENDOR_TESTS) else nodeid

    # is not imported as usual, as pytest-xdist is untyped
    scheduler = import_module("xdist.scheduler").LoadScopeScheduling(config, log)
    scheduler._split_scope = split_scope

    return scheduler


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
