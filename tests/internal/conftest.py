"""Fixtures for the tests of the library's internals, and of their own logic.

These tests may use private names (unlike those of tests/public). The vendor is faked
(see tests/fakes.py), or not needed.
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
    "zone",
]
