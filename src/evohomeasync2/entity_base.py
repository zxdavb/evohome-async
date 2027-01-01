"""The base classes of entities, e.g. zones, TCSs (for the TCC v2 API)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime as dt, timedelta as td
from functools import cached_property
from typing import TYPE_CHECKING, Any, Final, NoReturn

from _evohome.const import _ERR_NO_STATUS
from _evohome.helpers import as_aware_dtm, as_timedelta

from . import exceptions as exc
from .const import (
    SZ_CAN_BE_PERMANENT,
    SZ_CAN_BE_TEMPORARY,
    SZ_DURATION,
    SZ_FAULT_TYPE,
    SZ_MAX_DURATION,
    SZ_PERIOD,
    SZ_SINCE,
    SZ_TIMING_MODE,
    SZ_TIMING_RESOLUTION,
    SZ_UNTIL,
    FaultType,
    SystemMode,
    TimingMode,
    ZoneMode,
)
from .exceptions import ClientStateErrorReason, RequestErrorReason

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import NotRequired, TypedDict

    from . import Location
    from .auth import Auth
    from .schemas.const import TccEntityType
    from .typedefs import EvoActiveFaultT, EvoAllowedSystemModesT

    class _AllowedModesT(TypedDict):  # c.f. EvoAllowedSystemModesT, for zones/DHW
        """Derived from the zone's/DHW's capabilities (is not in the vendor's JSON)."""

        mode: ZoneMode
        can_be_permanent: bool
        can_be_temporary: bool
        max_duration: NotRequired[str]  # TemporaryOverride, VacationHold (if any)
        timing_resolution: NotRequired[str]  # TemporaryOverride, VacationHold (if any)
        timing_mode: NotRequired[TimingMode]  # TemporaryOverride only


_ONE_DAY = td(days=1)

# for values that the schema passes through, as the vendor's enums are incomplete
_PLEASE_REPORT = (
    "is unknown, please report it at https://github.com/zxdavb/evohome-async/issues"
)


class _TccModeMixin:
    """Provide the base for entities with TCC-native (temporary) modes."""

    location: Location  # used to get now(), and the logger

    if TYPE_CHECKING:  # each entity has its own (cached) property, keyed by its modes

        @property
        def _allowed_modes_table(
            self,
        ) -> Mapping[Any, EvoAllowedSystemModesT | _AllowedModesT]: ...

    def _validate_requested_timing(
        self,
        mode: SystemMode | ZoneMode,
        /,
        *,
        until: dt | str | None = None,
        duration: td | None = None,
        period: td | None = None,
    ) -> dt | None:
        """Return when a mode ends (None if indefinitely), if valid for its entry.

        Only one of until, duration or period may be given. An until is checked only
        against whether the mode can be temporary (and that it is in the future), but
        a duration/period is checked against the mode's entry in the entity's table of
        allowed modes (as is having none of the three).
        """

        def raise_timespan_conflicting(given: list[str]) -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: Only one of {', '.join(given[:-1])} or {given[-1]} "
                "may be given",
                reason=RequestErrorReason.TIMESPAN_CONFLICTING,
                mode=mode,
            )

        given = [
            name
            for name, value in (
                (SZ_UNTIL, until),
                (SZ_DURATION, duration),
                (SZ_PERIOD, period),
            )
            if value is not None
        ]
        if len(given) > 1:
            raise_timespan_conflicting(given)

        if until is not None:
            return self._validate_requested_until(mode, until)

        if period is not None:
            return self._validate_requested_timespan(mode, TimingMode.PERIOD, period)

        return self._validate_requested_timespan(mode, TimingMode.DURATION, duration)

    def _validate_requested_until(
        self, mode: SystemMode | ZoneMode, until: dt | str, /
    ) -> dt:
        """Return the until (as an aware datetime), if it is valid for the mode.

        An until is allowed only if the mode can be temporary (see its entry in the
        entity's table of allowed modes), but is not checked against the entry's limits.

        The vendor accepts an until that has passed (and reports the mode as in effect),
        but the controller ignores it, so it is rejected (as for a duration/period).
        A naive until (or a string that is not an ISO 8601 datetime) is rejected.
        """

        def raise_timespan_not_allowed() -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, until must be None, not '{until}'",
                reason=RequestErrorReason.TIMESPAN_NOT_ALLOWED,
                mode=mode,
                timing_mode=SZ_UNTIL,
            )

        def raise_timespan_invalid(err: exc.BadApiRequestError) -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, until must be a TZ-aware datetime, not '{until}'",
                reason=RequestErrorReason.TIMESPAN_INVALID,
                mode=mode,
                timing_mode=SZ_UNTIL,
            ) from err

        def raise_timespan_not_in_future(dtm: dt) -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, until must be in the future, not '{dtm}'",
                reason=RequestErrorReason.TIMESPAN_NOT_IN_FUTURE,
                mode=mode,
                timing_mode=SZ_UNTIL,
            )

        if not self._allowed_modes_table[mode][SZ_CAN_BE_TEMPORARY]:
            raise_timespan_not_allowed()

        try:
            dtm = as_aware_dtm(until)
        except exc.BadApiRequestError as err:
            raise_timespan_invalid(err)

        # compare instants: with a shared tzinfo, Python compares by wall clock, which
        # is wrong in the hour repeated when DST ends (it ignores fold)
        if dtm.astimezone(UTC) <= self.location.now().astimezone(UTC):
            raise_timespan_not_in_future(dtm)

        return dtm

    def _validate_requested_timespan(  # noqa: C901
        self,
        mode: SystemMode | ZoneMode,
        timing_mode: TimingMode,
        timespan: td | None,
        /,
    ) -> dt | None:
        """Return when a mode ends (None if indefinitely), if valid for its entry.

        The entry is the mode's row in the entity's table of allowed modes. The timespan
        is of the timing_mode requested: a duration ends that long from now, and a
        period that long after the start of today (in the location's local time), so a
        period of one day ends at the coming midnight. A timespan that would end now, or in
        the past, is rejected.

        The vendor accepts a duration/period that is not a multiple of the entry's
        timing_resolution, or that exceeds its max_duration, and the controller honours
        it, so it is only logged (as debug). A period of less than one day is logged as
        a warning, as the controller extends it to the coming midnight.
        """

        def raise_timespan_required(required_timing_mode: TimingMode) -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, until or {required_timing_mode} must be given",
                reason=RequestErrorReason.TIMESPAN_REQUIRED,
                mode=mode,
                required_timing_mode=required_timing_mode,
            )

        def raise_timespan_not_allowed() -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, {timing_mode} must be None, not '{timespan}'",
                reason=RequestErrorReason.TIMESPAN_NOT_ALLOWED,
                mode=mode,
                timing_mode=timing_mode,
            )

        def raise_timespan_unsupported(required_timing_mode: TimingMode) -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, {timing_mode} must be None"
                f" (use {required_timing_mode}), not '{timespan}'",
                reason=RequestErrorReason.TIMESPAN_UNSUPPORTED,
                mode=mode,
                timing_mode=timing_mode,
                required_timing_mode=required_timing_mode,
            )

        def raise_timespan_out_of_range(err: OverflowError) -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, {timing_mode} is out of range: '{timespan}'",
                reason=RequestErrorReason.TIMESPAN_OUT_OF_RANGE,
                mode=mode,
                timing_mode=timing_mode,
            ) from err

        def raise_timespan_not_in_future(until: dt) -> NoReturn:
            raise exc.InvalidSetModeError(
                f"{self}: For {mode}, {timing_mode} must end in the future, "
                f"not '{timespan}' (it would end at {until})",
                reason=RequestErrorReason.TIMESPAN_NOT_IN_FUTURE,
                mode=mode,
                timing_mode=timing_mode,
            )

        def log_timespan_too_short() -> None:
            self.location.client.logger.warning(
                f"{self}: For {mode}, {timing_mode} should be at least one day, not "
                f"'{timespan}' (the controller will extend it to the coming midnight)"
            )

        def log_timespan_out_of_spec(max_duration: str, timing_resolution: str) -> None:
            self.location.client.logger.debug(
                f"{self}: For {mode}, {timing_mode} should be a multiple of "
                f"'{timing_resolution}', and at most '{max_duration}', not '{timespan}'"
            )

        mode_entry = self._allowed_modes_table[mode]

        if timespan is None:
            if not mode_entry[SZ_CAN_BE_PERMANENT]:
                raise_timespan_required(mode_entry[SZ_TIMING_MODE])
            return None

        # an entry without a timing_mode takes no duration/period at all (it can only be
        # permanent, or it takes only an until)
        if timing_mode is not (required_timing_mode := mode_entry.get(SZ_TIMING_MODE)):
            if required_timing_mode is None:
                raise_timespan_not_allowed()
            raise_timespan_unsupported(required_timing_mode)

        now = self.location.now()

        if timing_mode is TimingMode.PERIOD:
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        else:  # in UTC, as local arithmetic is wall-clock (wrong if it spans DST)
            start = now.astimezone(UTC)

        try:  # a huge timespan (e.g. td.max) overflows a datetime
            until = start + timespan
            has_ended = until.astimezone(UTC) <= now.astimezone(UTC)
        except OverflowError as err:
            raise_timespan_out_of_range(err)

        # the vendor accepts an until in the past, but the controller ignores it (the
        # instants are compared, as a period's until is in local time: see above)
        if has_ended:
            raise_timespan_not_in_future(until)

        # the controller extends a period of less than one day to the coming midnight
        if timing_mode is TimingMode.PERIOD and timespan < _ONE_DAY:
            log_timespan_too_short()

        # the vendor accepts a timespan that is not a (positive) multiple of the entry's
        # timing_resolution, or that exceeds its max_duration, and the controller honours
        # it (a zero timing_resolution has no multiples, so that check is left to it)
        if self.location.client.logger.isEnabledFor(logging.DEBUG):
            # both are vendor TimeSpans, e.g. "1.00:00:00"
            max_duration = mode_entry[SZ_MAX_DURATION]
            timing_resolution = mode_entry[SZ_TIMING_RESOLUTION]

            maximum = as_timedelta(max_duration)
            resolution = as_timedelta(timing_resolution)

            if not (
                td(0) < timespan <= maximum
                and (not resolution or not timespan % resolution)
            ):
                log_timespan_out_of_spec(max_duration, timing_resolution)

        return until


class EntityBase[StatusT]:
    _TCC_TYPE: TccEntityType  # e.g. "temperatureControlSystem", "domesticHotWater"

    _status: StatusT | None = None
    _status_last_updated: dt | None = None  # when this entity's _status was last set

    def __init__(self, entity_id: str) -> None:
        self._id: Final = entity_id

    def __str__(self) -> str:
        """Return a string representation of the entity."""
        return f"{self.__class__.__name__}(id='{self._id}')"

    @property
    def _auth(self) -> Auth:
        raise NotImplementedError

    @property
    def _logger(self) -> logging.Logger:
        raise NotImplementedError

    # Config attrs...

    @cached_property
    def id(self) -> str:
        return self._id

    # Status (state) attrs & methods...

    @property
    def status(self) -> StatusT:
        """Return the latest status of the entity."""
        if self._status is None:
            raise exc.NotFetchedError(
                _ERR_NO_STATUS.format(self),
                reason=ClientStateErrorReason.STATUS_NOT_FETCHED,
            )
        return self._status

    async def _get_status(self, *, _update: bool = True) -> StatusT:
        """Return the latest state of the entity.

        It is more efficient to call Location.get_status() as all descendants are updated
        with a single GET. Returns the raw JSON of the latest state.
        """

        raise NotImplementedError("Use Location.get_status() to update status")


class ActiveFaultsBase[StatusT](EntityBase[StatusT]):
    """Provide the base for active faults."""

    location: Location  # used to get tzinfo

    def __init__(self, entity_id: str) -> None:
        super().__init__(entity_id)

        self._active_faults: list[EvoActiveFaultT] = []
        self._last_logged: dict[str, dt] = {}  # OK to use a tz=UTC datetimes

    # Status (state) attrs & methods...

    def _update_faults(
        self,
        active_faults: list[EvoActiveFaultT],
    ) -> None:
        """Maintain self._active_faults list and self._last_logged dict."""

        def hash_(fault: EvoActiveFaultT) -> str:
            return f"{fault[SZ_SINCE]}_{fault[SZ_FAULT_TYPE]}"

        def since(fault: EvoActiveFaultT) -> str:
            return fault[SZ_SINCE].isoformat()  # an aware dt; log as ISO 8601

        def log_as_active(fault: EvoActiveFaultT) -> None:
            # Ask for unknown fault types to be reported, so can be added to the enum
            is_known = isinstance(fault[SZ_FAULT_TYPE], FaultType)
            unknown = "" if is_known else f" ({_PLEASE_REPORT})"
            self._logger.warning(
                f"{self}: Active fault: {since(fault)} {fault[SZ_FAULT_TYPE]}{unknown}"
            )
            self._last_logged[hash_(fault)] = dt.now(tz=UTC)  # correct TZ not required

        def log_as_resolved(fault: EvoActiveFaultT) -> None:
            self._logger.info(
                f"{self}: Fault cleared: {since(fault)} {fault[SZ_FAULT_TYPE]}"
            )
            del self._last_logged[hash_(fault)]

        # A safeguard: should the vendor list a fault more than once (not seen), it is
        # one fault (else, when it is cleared, each copy would be, and the second would
        # raise a KeyError); equal faults have the same hash_() (it has both fields)
        faults = list({hash_(f): f for f in active_faults}.values())

        # Remove resolved (non-active) faults
        for fault in [f for f in self._active_faults if f not in faults]:
            log_as_resolved(fault)
            self._active_faults.remove(fault)

        # Add new (active) faults
        for fault in [f for f in faults if f not in self._active_faults]:
            log_as_active(fault)
            self._active_faults.append(fault)

        # Re-log active faults if necessary
        for fault in self._active_faults:
            if dt.now(tz=UTC) - self._last_logged[hash_(fault)] > _ONE_DAY:
                log_as_active(fault)

    @property
    def active_faults(self) -> tuple[EvoActiveFaultT, ...]:
        """
        "activeFaults": [
            {
            "faultType": "GatewayCommunicationLost",
            "since": "2023-05-04T18:47:36.7727046"  # some have no milliseconds!
            }
        ]
        """

        return tuple(self._active_faults)
