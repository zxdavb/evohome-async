"""The vendor's cases: each a request, and the vendor's answer (know neither v1 nor v2).

Each API's cases are listed once, in its vendor.py (as CASES), and are of two kinds:
- recorded: its answer is mocked by a test here (its mocked_by), and replayed live
- probe: it is replayed live only, as it is of the vendor's API, not of the client's
  (e.g. a 405 of a GET of a PUT-only URL, or the casing of a request's keys)

tests/vendor replays every case against the vendor's servers, and each API's
test_cases.py checks that the test named by each recorded case exists. An answer that
the vendor can't be made to give (e.g. a 429, a 503, a malformed body, or a timeout)
is synthetic: it is mocked by a test here, but is not a case, as it can't be replayed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from http import HTTPMethod, HTTPStatus

    from _evohome.helpers import Validator


class Kind(StrEnum):
    """The kind of a case: whether its answer is mocked by a test here, or not."""

    RECORDED = "recorded"  # mocked here (by its mocked_by), and replayed live
    PROBE = "probe"  # replayed live only


@dataclass(frozen=True)
class Call:
    """A request: a method, its URL (relative to the base), and its body (if any).

    The URL and the body are templates: each "{key}" in them is replaced by the value
    of that key of the live ids (see tests/vendor/common.py, fill()).
    """

    method: HTTPMethod
    url: str
    json: object = None


@dataclass(frozen=True)
class Expect:
    """What the vendor answers: its status, and either its code, schema, or HTML.

    - code:   the vendor's error code (of any error, of the list of them)
    - schema: the validator of a success (a 200 or 201)
    - html:   its body is HTML (a 404 of an unknown path), not JSON
    - absent: a key that must not be in its body (e.g. temperatureControlSystems)
    - task:   (a PUT) the state its comm task is expected to end in, if waited for
    """

    status: HTTPStatus
    code: str | None = None
    schema: Validator[object] | None = None
    html: bool = False
    absent: str | None = None
    task: str = "Succeeded"


@dataclass(frozen=True)
class Case:
    """A case: its id, its request, and the vendor's answer (as recorded or probed).

    - mocked_by: the test here that mocks its answer, as "test_file.py::test_name"
      (so it is recorded), or None (so it is a probe)
    - device:    (v1) the id key of the device its PUT changes, if it would be a 201
      (as a PUT to a device that is lost is a 400, whatever its body)
    """

    id: str
    call: Call
    expect: Expect
    mocked_by: str | None = None
    device: str | None = None

    @property
    def kind(self) -> Kind:
        """Return the kind of the case (recorded, if its answer is mocked here)."""
        return Kind.PROBE if self.mocked_by is None else Kind.RECORDED
