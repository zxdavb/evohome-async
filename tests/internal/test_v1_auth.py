"""Test the v1 session manager."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime as dt, timedelta as td
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

from tests.managers import SessionManager

if TYPE_CHECKING:
    import aiohttp
    from freezegun.api import FrozenDateTimeFactory

    from evohomeasync.auth import SessionIdEntryT


async def test_session_manager(
    session_manager: SessionManager,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a new session id is fetched (and saved) only once it has expired."""

    session_id = await session_manager.get_session_id()

    #
    # TEST 1: some time has passed, but token is not expired
    freezer.tick(600)  # advance time by 10 minutes
    assert session_manager.is_session_valid() is True

    assert await session_manager.get_session_id() == session_id

    #
    # TEST 2: the session id has expired
    freezer.tick(1800)  # advance time by 30 minutes, 40 mins total
    assert session_manager.is_session_valid() is False

    with (
        patch(
            "evohomeasync.auth.AbstractSessionManager._post_session_id_request",
            new_callable=AsyncMock,
        ) as req,
        patch.object(session_manager, "save_session_id", new_callable=AsyncMock) as wrt,
    ):
        req.return_value = {
            "sessionId": "new_session_id...",
            "userInfo": {},  # "payload may be invalid: expected..."
        }

        assert await session_manager.get_session_id() == "new_session_id..."

        req.assert_called_once()
        wrt.assert_called_once()

    assert session_manager.is_session_valid() is True


async def test_concurrent_get_session_id_fetches_once(
    client_session: aiohttp.ClientSession,
    credentials: tuple[str, str],
) -> None:
    """Test that concurrent callers of .get_session_id() share a single fetch."""

    session_manager = SessionManager(*credentials, client_session)
    assert session_manager.is_session_valid() is False

    async def fetch_session_id() -> None:
        for _ in range(3):  # yield, so that the other callers queue behind this one
            await asyncio.sleep(0)
        session_manager._session_id = str(uuid.uuid4())
        session_manager._session_id_expires = dt.now(tz=UTC) + td(minutes=15)

    with (
        patch.object(
            session_manager, "fetch_session_id", side_effect=fetch_session_id
        ) as fetch,
        patch.object(
            session_manager, "save_session_id", new_callable=AsyncMock
        ) as save,
    ):
        results = await asyncio.gather(
            *(session_manager.get_session_id() for _ in range(5))
        )

    assert len(set(results)) == 1
    assert results[0] == session_manager.session_id
    assert fetch.call_count == 1
    save.assert_awaited_once()


def test_session_id_round_trip(
    client_session: aiohttp.ClientSession,
    credentials: tuple[str, str],
) -> None:
    """Test an exported session ID can be imported by another session manager."""

    expires = dt.now(tz=UTC) + td(minutes=10)
    session: SessionIdEntryT = {
        "session_id": "session_id",
        "session_id_expires": expires.isoformat(),
    }

    manager = SessionManager(*credentials, client_session)
    manager.import_session_id(session)

    assert manager.session_id == "session_id"
    assert manager.session_id_expires == expires
    assert manager.is_session_valid() is True

    assert manager.export_session_id() == session
