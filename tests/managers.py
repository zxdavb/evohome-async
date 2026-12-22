"""In-memory credentials managers for the offline tests: one per API, as a consumer has.

A consumer (e.g. Home Assistant) subclasses the library's abstract managers. Unlike the
CLI's TokenCacheManager (which serves both APIs, so overrides _is_bad_credentials for
both), each of these is of one API only, so its tests run the library's own checks.

They save nothing (their tokens are lost with them), so no test depends on another.
"""

from __future__ import annotations

from datetime import UTC, datetime as dt, timedelta as td
from typing import TYPE_CHECKING, Final

from evohomeasync.auth import (
    SZ_SESSION_ID,
    SZ_SESSION_ID_EXPIRES,
    AbstractSessionManager,
)
from evohomeasync2.auth import (
    SZ_ACCESS_TOKEN,
    SZ_ACCESS_TOKEN_EXPIRES,
    SZ_REFRESH_TOKEN,
    AbstractTokenManager,
)
from tests.const import HEADERS_BASE

if TYPE_CHECKING:
    import aiohttp

# fake values, of the vendor's format (truncated)
FAKE_BEARER: Final = "ncw..."
FAKE_REFRESH: Final = "ryx..."
FAKE_SESSION: Final = "123..."

# the headers of a GET or PUT, when sent with the above
HEADERS_AUTH_V1: Final = HEADERS_BASE | {"sessionId": FAKE_SESSION}
HEADERS_AUTH_V2: Final = HEADERS_BASE | {"Authorization": f"bearer {FAKE_BEARER}"}

_VALIDITY: Final = td(minutes=15)  # as the vendor's (for its access token)


class SessionManager(AbstractSessionManager):
    """An in-memory session manager (of the v1 API)."""

    async def save_session_id(self) -> None:
        """Save nothing: the session id is kept in memory only."""


class TokenManager(AbstractTokenManager):
    """An in-memory token manager (of the v2 API)."""

    async def save_access_token(self) -> None:
        """Save nothing: the tokens are kept in memory only."""


def session_manager_with_valid_session(
    credentials: tuple[str, str],
    client_session: aiohttp.ClientSession,
) -> SessionManager:
    """Return a session manager with an unexpired session id (so none is requested)."""

    manager = SessionManager(*credentials, client_session)
    manager.import_session_id(
        {
            SZ_SESSION_ID: FAKE_SESSION,
            SZ_SESSION_ID_EXPIRES: (dt.now(tz=UTC) + _VALIDITY).isoformat(),
        }
    )
    return manager


def token_manager_with_valid_token(
    credentials: tuple[str, str],
    client_session: aiohttp.ClientSession,
) -> TokenManager:
    """Return a token manager with an unexpired access token (so none is requested)."""

    manager = TokenManager(*credentials, client_session)
    manager.import_access_token(
        {
            SZ_ACCESS_TOKEN: FAKE_BEARER,
            SZ_ACCESS_TOKEN_EXPIRES: (dt.now(tz=UTC) + _VALIDITY).isoformat(),
            SZ_REFRESH_TOKEN: FAKE_REFRESH,
        }
    )
    return manager
