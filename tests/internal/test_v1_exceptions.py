"""Test the exceptions raised by the v1 client (that need its private names)."""

from __future__ import annotations

from _evohome import exceptions as _exc
from evohomeasync import exceptions as exc
from tests.common import exceptions_constructed


def test_exceptions_are_exported() -> None:
    """Test every exception the client can raise is exported by its exceptions module.

    That is, any that its code (or the shared code) constructs, as the very same class,
    so a consumer can catch it as evohomeasync.exceptions.<name>.
    """

    constructed = exceptions_constructed("_evohome", "evohomeasync")
    assert "BadUserCredentialsError" in constructed  # i.e. the scan finds them

    assert not (missing := constructed - set(exc.__all__)), f"not exported: {missing}"
    for name in constructed:
        assert getattr(exc, name) is getattr(_exc, name)
