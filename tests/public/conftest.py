"""Fixtures for the tests of the library's public API, i.e. as a consumer uses it.

These tests use only public names: tests/internal is for those that need others (as
tests/internal/test_public_names.py checks). The vendor is faked (see tests/fakes.py).
"""

from __future__ import annotations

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
