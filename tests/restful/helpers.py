"""Helpers for the tests of the vendor's APIs (they know of neither v1 nor v2)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from tests.aioresponses import normalize_url

if TYPE_CHECKING:
    from yarl import URL


def key(method: str, url: str) -> tuple[str, URL]:
    """Return the key of a request in `mock.requests`."""
    return (method, normalize_url(url))


async def yield_to_others(
    url: URL,
    **kwargs: object,
) -> None:
    """Yield to the event loop, as a real request would (for use as a callback).

    So concurrent callers interleave (e.g. queue on a lock): `mock` does not do so.
    """
    await asyncio.sleep(0)
