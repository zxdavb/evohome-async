"""The format of a backup of a TCS's schedules (for the TCC v2 API).

This format is the library's own, not the vendor's (so it isn't in the schemas folder),
but each schedule within it is as per the vendor's (see: schemas/schedule.py).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import probatio as vol

from _evohome.helpers import Case, camel_to_snake

from .const import SZ_DAILY_SCHEDULES, SZ_DHW, SZ_DHW_ID, SZ_NAME, SZ_ZONE_ID, SZ_ZONES
from .schemas.schedule import (
    _days_of_week_checker,
    _factory_dhw_day_of_week,
    _factory_zon_day_of_week,
)

if TYPE_CHECKING:
    from _evohome.helpers import Validator

    from .typedefs import EvoTcsSchedulesT


# a zone may have no schedule, and so an empty one in a backup
_NO_DAYS_OR_ALL: Final = vol.Any(
    vol.Length(max=0),
    _days_of_week_checker(camel_to_snake),
    msg="expected no days, or each day of the week exactly once",
)

# A zone must have an id or a name, but which of them is needed depends upon how the
# backup is to be matched, so that is not checked here. Nor is the lack of a DHW's id,
# as it is needed only if matching by id (a TCS has 0-1 DHW).

_SCH_ZONE: Final = vol.All(
    vol.Schema(
        {
            vol.Optional(SZ_ZONE_ID): str,
            vol.Optional(SZ_NAME): str,
            vol.Required(SZ_DAILY_SCHEDULES): vol.All(
                [_factory_zon_day_of_week(Case.PYTHONIC)], _NO_DAYS_OR_ALL
            ),
        },
        extra=vol.PREVENT_EXTRA,
    ),
    vol.AtLeastOne(SZ_ZONE_ID, SZ_NAME),
)

_SCH_DHW: Final = vol.Schema(
    {
        vol.Optional(SZ_DHW_ID): str,
        vol.Required(SZ_DAILY_SCHEDULES): vol.All(
            [_factory_dhw_day_of_week(Case.PYTHONIC)], _NO_DAYS_OR_ALL
        ),
    },
    extra=vol.PREVENT_EXTRA,
)

SCH_SCHEDULES_WRAPPER: Final[Validator[EvoTcsSchedulesT]] = vol.Schema(
    {
        vol.Required(SZ_ZONES): [_SCH_ZONE],
        vol.Optional(SZ_DHW): _SCH_DHW,
    },
    extra=vol.PREVENT_EXTRA,
)
