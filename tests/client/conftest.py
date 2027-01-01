"""Fixtures for the tests of the CLI's commands.

The vendor is faked (see tests/fakes.py), and a command is given the client that the CLI
would have created: so these tests use neither the user's token cache nor their keyring.
"""

from __future__ import annotations

from tests.fakes import (
    client_session,
    dhw,
    ec2,
    fail_on_unmocked_request,
    loc,
    put_requests,
    tcs,
    token_manager,
    zone,
)

__all__ = [  # the fixtures (pytest finds them here)
    "client_session",
    "dhw",
    "ec2",
    "fail_on_unmocked_request",
    "loc",
    "put_requests",
    "tcs",
    "token_manager",
    "zone",
]
