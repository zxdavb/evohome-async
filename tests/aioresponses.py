"""Minimal aioresponses-compatible mocker for aiohttp.ClientSession.

Drop-in replacement for the aioresponses library, limited to the subset of its
API used by this test suite. The interface is intentionally identical so that
reverting to the real aioresponses package only requires changing the import.

Motivation: aioresponses constructs aiohttp.ClientResponse directly. aiohttp
3.14 made stream_writer a required constructor argument, breaking that approach.
This mocker avoids the problem by returning a duck-typed stub instead.

As a real request (and the real aioresponses), each request yields to the event loop
before it is answered, so concurrent callers interleave (e.g. queue on a lock).
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections import defaultdict
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING, Any, Self
from unittest.mock import patch

import aiohttp
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

if TYPE_CHECKING:
    from collections.abc import Callable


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
        body: str | bytes | None = None,
        content_type: str = "application/json",
        exception: BaseException | None = None,
        callback: Callable[..., object] | None = None,
    ) -> None:
        self.method = method
        self.url = URL(url)
        self.status = status
        self._payload = payload
        # if not None, the raw body (e.g. HTML, or malformed JSON), and not the payload
        self._body = body.encode() if isinstance(body, str) else body
        self.content_type = content_type
        # if not None, raised by the request (e.g. a TimeoutError), so there is no response
        self.exception = exception
        # if not None, called (as callback(url, **kwargs)) when the request is made
        self.callback = callback
        self.headers: CIMultiDictProxy[str] = CIMultiDictProxy(
            CIMultiDict(headers or {})
        )

    async def read(self) -> bytes:
        if self._body is not None:
            return self._body
        return json.dumps(self._payload).encode()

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
        if self._body is not None:  # may raise, as would aiohttp (e.g. "{not json")
            return json.loads(self._body.decode())
        return self._payload

    async def text(self, errors: str = "strict") -> str:
        return (await self.read()).decode(errors=errors)

    def release(self) -> None:
        pass

    def raise_for_status(self) -> None:
        if self.status >= 400:  # noqa: PLR2004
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
    """

    def __init__(self) -> None:
        self._registered: dict[tuple[str, str], list[_MockResponse]] = defaultdict(list)
        self.requests: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self._patcher: Any = None

    def _key(self, method: str | HTTPMethod, url: str | URL) -> tuple[str, str]:
        return (str(method).upper(), str(URL(str(url))))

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
        self.requests[key].append(kwargs)

        await asyncio.sleep(0)  # as a real request would, yield to the event loop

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
        body: str | bytes | None = None,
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
        body: str | bytes | None = None,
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
        body: str | bytes | None = None,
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
        body: str | bytes | None = None,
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

    def _call_matches(self, actual: dict[str, Any], expected: dict[str, Any]) -> bool:
        return all(actual.get(k) == v for k, v in expected.items())

    def assert_called_once_with(
        self, url: str, method: str | HTTPMethod, **kwargs: Any
    ) -> None:
        total = sum(len(calls) for calls in self.requests.values())
        assert total == 1, f"Expected exactly 1 call, got {total}"
        self.assert_any_call(url, method, **kwargs)

    def assert_called_with(
        self, url: str, method: str | HTTPMethod, **kwargs: Any
    ) -> None:
        self.assert_any_call(url, method, **kwargs)

    def assert_any_call(
        self, url: str, method: str | HTTPMethod, **kwargs: Any
    ) -> None:
        key = self._key(method, url)
        calls = self.requests.get(key, [])
        assert calls, f"No calls made to {method} {url}"
        assert any(self._call_matches(c, kwargs) for c in calls), (
            f"No call to {method} {url} matched kwargs {kwargs}.\nActual: {calls}"
        )


aioresponses = AioResponses
