"""Minimal aioresponses-compatible mocker for aiohttp.ClientSession.

Drop-in replacement for the aioresponses library, limited to the subset of its
API used by this test suite. What is here behaves as it does there (as of 0.7.9), and
nothing is added, so that the suite can be switched to the real package by having this
module import from it instead.

Motivation: aioresponses constructs aiohttp.ClientResponse directly. aiohttp
3.14 made stream_writer a required constructor argument, breaking that approach.
This mocker avoids the problem by returning a duck-typed stub instead.

In particular, as there:
- a request does not yield to the event loop, unless its callback does so
- assert_called_with() is of the last request of that method & URL (not of the last
  request of all), and compares all of its kwargs

Its assert_any_call() is deliberately absent: there, it ignores any kwargs. Instead, use
assert_called_with(), or look in requests.
"""

from __future__ import annotations

import copy
import inspect
import json
from collections import defaultdict
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Any, NamedTuple, Self
from unittest.mock import patch

import aiohttp
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

if TYPE_CHECKING:
    from collections.abc import Callable


class RequestCall(NamedTuple):
    """A request, as it was made (its method & URL are its key in requests)."""

    args: tuple[Any, ...]
    kwargs: dict[str, Any]


def normalize_url(url: str | URL) -> URL:
    """Return the URL with its query sorted (so the order of its params is ignored)."""
    url = URL(url)
    return url.with_query(sorted(url.query.items()))


class _MockResponse:
    """Duck-typed aiohttp.ClientResponse stub."""

    def __init__(
        self,
        method: str,
        url: str,
        status: int,
        payload: Any,
        headers: dict[str, str] | None = None,
        *,
        body: str | bytes = "",
        content_type: str = "application/json",
        exception: BaseException | None = None,
        callback: Callable[..., object] | None = None,
    ) -> None:
        self.method = method
        self.url = URL(url)
        self.status = status
        # the raw body (e.g. HTML, or malformed JSON) is used only if there is no payload
        if payload is not None:
            body = json.dumps(payload)
        self._body = body.encode() if isinstance(body, str) else body
        self._released = False
        self.content_type = content_type
        # if not None, raised by the request (e.g. a TimeoutError), so there is no response
        self.exception = exception
        # if not None, called (as callback(url, **kwargs)) when the request is made
        self.callback = callback
        self.headers: CIMultiDictProxy[str] = CIMultiDictProxy(
            CIMultiDict({"Content-Type": content_type} | (headers or {}))
        )

    async def read(self) -> bytes:
        if self._released:  # as would aiohttp (but not for its json() or text())
            raise aiohttp.ClientConnectionError("Connection closed")
        return self._body

    async def json(self, *, content_type: str | None = "application/json") -> Any:
        if content_type is not None and self.content_type != content_type:
            raise aiohttp.ContentTypeError(  # as would aiohttp
                aiohttp.RequestInfo(
                    url=self.url,
                    method=self.method,
                    headers=CIMultiDictProxy(CIMultiDict()),
                    real_url=self.url,
                ),
                history=(),
                status=self.status,
                message=f"Attempt to decode JSON with mimetype: {self.content_type}",
            )
        if not self._body.strip():  # as would aiohttp
            return None
        return json.loads(self._body.decode())  # may raise (e.g. "{not json")

    async def text(self, errors: str = "strict") -> str:
        return self._body.decode(errors=errors)

    def release(self) -> None:
        self._released = True

    def raise_for_status(self) -> None:
        if self.status >= 400:  # noqa: PLR2004
            self.release()  # as would aiohttp
            raise aiohttp.ClientResponseError(
                aiohttp.RequestInfo(
                    url=self.url,
                    method=self.method,
                    headers=CIMultiDictProxy(CIMultiDict()),
                    real_url=self.url,
                ),
                history=(),
                status=self.status,
                message=HTTPStatus(self.status).phrase,
            )


class AioResponses:
    """Minimal aioresponses-compatible context manager.

    Usage mirrors the real aioresponses library (a non-JSON response, e.g. a 404's
    HTML, is registered with body= and content_type=, a request that fails, e.g. a
    TimeoutError, with exception=, and a function to call when a request is made (e.g.
    to act as another task would, while the request is in flight) with callback=,
    as there):

        with aioresponses() as rsp:
            rsp.post(url, status=200, payload={...})
            ...
            rsp.assert_called_once_with(url, HTTPMethod.POST, headers=..., data=...)

    The requests made are in requests, by method & (normalized) URL, in order.
    """

    def __init__(self) -> None:
        self._registered: dict[tuple[str, URL], list[_MockResponse]] = defaultdict(list)
        self.requests: dict[tuple[str, URL], list[RequestCall]] = {}
        self._patcher: Any = None

    def _key(self, method: str, url: str | URL) -> tuple[str, URL]:
        return (method.upper(), normalize_url(url))

    def _request_call(self, method: str, **kwargs: Any) -> RequestCall:
        """Return a request with its default kwargs, copied (lest they are mutated)."""
        kwargs.setdefault("allow_redirects", True)
        if method == HTTPMethod.POST:
            kwargs.setdefault("data", None)
        return RequestCall((), copy.deepcopy(kwargs))

    def __enter__(self) -> Self:
        self._patcher = patch(
            "aiohttp.client.ClientSession._request",
            side_effect=self._handle_request,
        )
        self._patcher.start()
        return self

    def __exit__(self, *args: object) -> None:
        if self._patcher is not None:
            self._patcher.stop()

    async def _handle_request(
        self,
        method: str,
        str_or_url: str | URL,
        **kwargs: Any,
    ) -> _MockResponse:
        key = self._key(method, str_or_url)
        self.requests.setdefault(key, []).append(self._request_call(method, **kwargs))

        if self._registered[key]:
            rsp = self._registered[key].pop(0)
            if rsp.callback is not None:
                result = rsp.callback(URL(str(str_or_url)), **kwargs)
                if inspect.isawaitable(result):
                    result = await result
                # the real aioresponses' CallbackResult (a response) is not supported
                assert result is None, "a callback must return None"
            if rsp.exception is not None:
                raise rsp.exception
            return rsp

        raise aiohttp.ClientConnectionError(
            f"Connection refused: {method} {str_or_url}"
        )

    def _register(
        self,
        method: str,
        url: str,
        *,
        status: int | HTTPStatus = HTTPStatus.OK,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        body: str | bytes = "",
        content_type: str = "application/json",
        exception: BaseException | None = None,
        callback: Callable[..., object] | None = None,
    ) -> None:
        key = self._key(method, url)
        self._registered[key].append(
            _MockResponse(
                method.upper(),
                url,
                int(status),
                payload,
                headers,
                body=body,
                content_type=content_type,
                exception=exception,
                callback=callback,
            )
        )

    def get(
        self,
        url: str,
        *,
        status: int | HTTPStatus = HTTPStatus.OK,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        body: str | bytes = "",
        content_type: str = "application/json",
        exception: BaseException | None = None,
        callback: Callable[..., object] | None = None,
    ) -> None:
        self._register(
            "GET",
            url,
            status=status,
            payload=payload,
            headers=headers,
            body=body,
            content_type=content_type,
            exception=exception,
            callback=callback,
        )

    def put(
        self,
        url: str,
        *,
        status: int | HTTPStatus = HTTPStatus.OK,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        body: str | bytes = "",
        content_type: str = "application/json",
        exception: BaseException | None = None,
        callback: Callable[..., object] | None = None,
    ) -> None:
        self._register(
            "PUT",
            url,
            status=status,
            payload=payload,
            headers=headers,
            body=body,
            content_type=content_type,
            exception=exception,
            callback=callback,
        )

    def post(
        self,
        url: str,
        *,
        status: int | HTTPStatus = HTTPStatus.OK,
        payload: Any = None,
        headers: dict[str, str] | None = None,
        body: str | bytes = "",
        content_type: str = "application/json",
        exception: BaseException | None = None,
        callback: Callable[..., object] | None = None,
    ) -> None:
        self._register(
            "POST",
            url,
            status=status,
            payload=payload,
            headers=headers,
            body=body,
            content_type=content_type,
            exception=exception,
            callback=callback,
        )

    def assert_called_once_with(self, url: str, method: str, **kwargs: Any) -> None:
        """Assert that there was only one request of all, and it was as specified."""
        total = sum(len(calls) for calls in self.requests.values())
        assert total == 1, f"Expected exactly 1 call, got {total}"
        self.assert_called_with(url, method, **kwargs)

    def assert_called_with(self, url: str, method: str, **kwargs: Any) -> None:
        """Assert that the last request of this method & URL was as specified."""
        calls = self.requests.get(self._key(method, url))
        assert calls, f"No calls made to {method} {url}"
        actual, expected = calls[-1], self._request_call(method, **kwargs)
        assert actual == expected, f"{method} {url}: {actual} != {expected}"


aioresponses = AioResponses
