"""Fixtures for the tests of the library's internals, and of their own logic.

These tests may use private names (unlike those of tests/public). The vendor is faked
(see tests/fakes.py), or not needed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime as dt, timedelta as td
from typing import TYPE_CHECKING

import pytest

from tests.fakes import (
    auth,
    client_session,
    dhw,
    ec1,
    ec2,
    fail_on_unmocked_request,
    loc,
    put_requests,
    session_manager,
    tcs,
    token_manager,
    use_real_aiohttp,
    zone,
)

__all__ = [  # the fixtures (pytest finds them here)
    "auth",
    "client_session",
    "dhw",
    "ec1",
    "ec2",
    "fail_on_unmocked_request",
    "loc",
    "put_requests",
    "session_manager",
    "tcs",
    "token_manager",
    "use_real_aiohttp",
    "zone",
]

if TYPE_CHECKING:
    from pathlib import Path

    from evohome_cli.auth import CacheDataT


# The CLI's token cache, for the tests of its TokenCacheManager (test_v*_auth.py)


@pytest.fixture(scope="session")
def cache_data_valid(credentials: tuple[str, str]) -> CacheDataT:
    """Return the data of a token cache (its tokens are valid, but one session id)."""

    return {
        credentials[0]: {
            "access_token": {
                "access_token": "ncw...",
                "access_token_expires": (dt.now(tz=UTC) + td(minutes=15)).isoformat(),
                "refresh_token": "ryx...",
            },
            "session_id": {
                "session_id": "123...",
                "session_id_expires": (dt.now(tz=UTC) + td(minutes=15)).isoformat(),
            },
        },
        "username@gmail.com.xx": {
            "access_token": {
                "access_token": "ncw...",
                "access_token_expires": (dt.now(tz=UTC) + td(hours=1)).isoformat(),
                "refresh_token": "ryx...",
            },
            "session_id": {
                "session_id": "123...",
                "session_id_expires": (dt.now(tz=UTC) - td(hours=1)).isoformat(),
            },
        },
    }


@pytest.fixture(scope="session")
def cache_data_expired(credentials: tuple[str, str]) -> CacheDataT:
    """Return the data of a token cache (its tokens have expired)."""

    return {
        credentials[0]: {
            "access_token": {
                "access_token": "ncw...",
                "access_token_expires": (dt.now(tz=UTC) - td(hours=1)).isoformat(),
                "refresh_token": "ryx...",
            },
            "session_id": {
                "session_id": "123...",
                "session_id_expires": (dt.now(tz=UTC) - td(hours=1)).isoformat(),
            },
        },
    }


@pytest.fixture(scope="session")
def cache_path(
    cache_data_valid: CacheDataT,
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    """Return the path to a token cache (of cache_data_valid)."""

    cache_dir = tmp_path_factory.getbasetemp() / "evohome"
    cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    cache_path = cache_dir / ".evo-cache.tst~"

    with cache_path.open("w") as f:
        f.write(json.dumps(cache_data_valid, indent=4))

    return cache_path
