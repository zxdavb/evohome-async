"""Test the CLI's token cache file: that it can be invalid, and that it is private."""

from __future__ import annotations

import json
import logging
import os
import stat
from datetime import UTC, datetime as dt, timedelta as td
from typing import TYPE_CHECKING, Any

import pytest

from evohome_cli.auth import TokenCacheManager

if TYPE_CHECKING:
    from pathlib import Path

    import aiohttp

    from evohomeasync.auth import SessionIdEntryT
    from evohomeasync2.auth import EvoAccessTokenEntryT

_EXPIRES = (dt.now(tz=UTC) + td(days=1)).isoformat()

_ACCESS_TOKEN: EvoAccessTokenEntryT = {
    "access_token": "-- access token --",
    "access_token_expires": _EXPIRES,
    "refresh_token": "-- refresh token --",
}
_SESSION_ID: SessionIdEntryT = {
    "session_id": "-- session id --",
    "session_id_expires": _EXPIRES,
}
_OTHER_USER = "other_user@email.com"

_PRIVATE = 0o600  # only the user can read (or write) the file


@pytest.fixture
def cache_path(tmp_path: Path) -> Path:
    """Return the path of a token cache that doesn't exist yet."""
    return tmp_path / "evohome" / ".evo-cache.tst"


@pytest.fixture
def cache_manager(
    cache_path: Path,
    client_session: aiohttp.ClientSession,
    credentials: tuple[str, str],
) -> TokenCacheManager:
    """Return a token manager that uses the token cache."""
    return TokenCacheManager(*credentials, client_session, cache_path=cache_path)


def _write(cache_path: Path, content: bytes, *, mode: int = _PRIVATE) -> None:
    cache_path.parent.mkdir()
    cache_path.write_bytes(content)
    cache_path.chmod(mode)


def _read(cache_path: Path) -> Any:
    return json.loads(cache_path.read_bytes())


def _mode(cache_path: Path) -> int:
    return stat.S_IMODE(cache_path.stat().st_mode)


def _assert_warned_once(caplog: pytest.LogCaptureFixture, cache_path: Path) -> None:
    """Check there was only one warning, and that it has none of the secrets."""

    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]

    assert [r.getMessage() for r in warnings] == [
        f"Ignoring the invalid data in the token cache: {cache_path}"
    ]
    assert warnings[0].exc_info is None


@pytest.mark.parametrize(
    "content",
    [
        b'{"username@email.com": {"access_to',  # e.g. was only partly written
        b"\xff\xfe\xfa",
        b"[]",
        b"null",
    ],
    ids=["truncated", "not_text", "list", "null"],
)
async def test_invalid_file(
    cache_manager: TokenCacheManager,
    cache_path: Path,
    caplog: pytest.LogCaptureFixture,
    content: bytes,
) -> None:
    """An invalid file is ignored, with a warning, and is replaced when next saved."""

    _write(cache_path, content)

    await cache_manager.load_from_cache()

    assert not cache_manager.is_token_valid()
    assert not cache_manager.is_session_valid()

    cache_manager.import_access_token(_ACCESS_TOKEN)  # i.e. has logged in again
    await cache_manager.save_access_token()

    _assert_warned_once(caplog, cache_path)
    assert _read(cache_path) == {
        cache_manager.client_id: {"access_token": _ACCESS_TOKEN}
    }


@pytest.mark.parametrize(
    "access_token",
    [
        "-- access token --",
        {k: v for k, v in _ACCESS_TOKEN.items() if k != "access_token"},
        {k: v for k, v in _ACCESS_TOKEN.items() if k != "access_token_expires"},
        {k: v for k, v in _ACCESS_TOKEN.items() if k != "refresh_token"},
        _ACCESS_TOKEN | {"access_token_expires": 9999999999},
        _ACCESS_TOKEN | {"access_token_expires": "tomorrow"},
        _ACCESS_TOKEN | {"access_token_expires": "2099-12-31T00:00:00"},  # is naive
    ],
    ids=[
        "not_a_dict",
        "no_token",
        "no_expires",
        "no_refresh_token",
        "expires_not_a_str",
        "expires_not_a_datetime",
        "expires_naive",
    ],
)
async def test_invalid_access_token(
    cache_manager: TokenCacheManager,
    cache_path: Path,
    caplog: pytest.LogCaptureFixture,
    access_token: Any,
) -> None:
    """An invalid access token is ignored, but not the rest of the file."""

    other_user = {"access_token": _ACCESS_TOKEN, "session_id": _SESSION_ID}
    user = {"access_token": access_token, "session_id": _SESSION_ID}
    _write(
        cache_path,
        json.dumps({cache_manager.client_id: user, _OTHER_USER: other_user}).encode(),
    )

    await cache_manager.load_from_cache()

    assert not cache_manager.is_token_valid()
    assert cache_manager.session_id == _SESSION_ID["session_id"]

    cache_manager.import_access_token(_ACCESS_TOKEN)  # i.e. has logged in again
    await cache_manager.save_access_token()

    _assert_warned_once(caplog, cache_path)
    assert _read(cache_path) == {
        cache_manager.client_id: other_user,  # i.e. the same, valid entries
        _OTHER_USER: other_user,
    }


@pytest.mark.parametrize(
    "session_id",
    [
        "-- session id --",
        {"session_id": "-- session id --"},
        {"session_id_expires": _EXPIRES},
        _SESSION_ID | {"session_id_expires": "tomorrow"},
    ],
    ids=["not_a_dict", "no_expires", "no_session_id", "expires_not_a_datetime"],
)
async def test_invalid_session_id(
    cache_manager: TokenCacheManager,
    cache_path: Path,
    caplog: pytest.LogCaptureFixture,
    session_id: Any,
) -> None:
    """An invalid session ID is ignored, but not the user's access token."""

    user = {"access_token": _ACCESS_TOKEN, "session_id": session_id}
    _write(cache_path, json.dumps({cache_manager.client_id: user}).encode())

    await cache_manager.load_from_cache()

    assert cache_manager.access_token == _ACCESS_TOKEN["access_token"]
    assert not cache_manager.is_session_valid()

    _assert_warned_once(caplog, cache_path)


@pytest.mark.parametrize(
    "other_user",
    [
        None,
        {"access_token": {}, "session_id": "-- session id --"},
        {"access_token": {"access_token": "--"}},
    ],
    ids=["null", "session_id_not_a_dict", "no_expires"],
)
async def test_invalid_other_user(
    cache_manager: TokenCacheManager,
    cache_path: Path,
    other_user: Any,
) -> None:
    """An invalid entry for another user doesn't affect this one, and isn't kept."""

    user = {"access_token": _ACCESS_TOKEN}
    _write(
        cache_path,
        json.dumps({_OTHER_USER: other_user, cache_manager.client_id: user}).encode(),
    )

    await cache_manager.load_from_cache()

    assert cache_manager.access_token == _ACCESS_TOKEN["access_token"]

    await cache_manager.save_access_token()

    assert _read(cache_path) == {cache_manager.client_id: user}


@pytest.mark.parametrize("content", [None, b"", b"{}"], ids=["none", "empty", "{}"])
async def test_no_entries(
    cache_manager: TokenCacheManager,
    cache_path: Path,
    caplog: pytest.LogCaptureFixture,
    content: bytes | None,
) -> None:
    """A file that doesn't exist, or has no entries, is not invalid (no warning)."""

    if content is not None:
        _write(cache_path, content)

    await cache_manager.load_from_cache()

    assert not cache_manager.is_token_valid()
    assert not caplog.records


@pytest.mark.skipif(os.name != "posix", reason="Needs POSIX file permissions")
@pytest.mark.parametrize("mode", [None, 0o644, 0o666], ids=["new", "0644", "0666"])
async def test_file_is_private(
    cache_manager: TokenCacheManager, cache_path: Path, mode: int | None
) -> None:
    """Once saved, only the user can read the file, even if others could before."""

    if mode is not None:
        _write(cache_path, b"{}", mode=mode)

    cache_manager.import_access_token(_ACCESS_TOKEN)
    await cache_manager.save_access_token()

    assert _mode(cache_path) == _PRIVATE
