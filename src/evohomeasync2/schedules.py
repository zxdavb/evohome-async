"""The format of a backup of a TCS's schedules (for the TCC v2 API).

This format is the library's own, not the vendor's (so it isn't in the schemas folder),
but each schedule within it is as per the vendor's (see: schemas/schedule.py).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import probatio as vol

from _evohome.helpers import Case

from .const import SZ_DAILY_SCHEDULES, SZ_DHW, SZ_DHW_ID, SZ_NAME, SZ_ZONE_ID, SZ_ZONES
from .schemas.schedule import (
    _NUM_DAYS,
    _factory_dhw_day_of_week,
    _factory_zon_day_of_week,
)

if TYPE_CHECKING:
    from _evohome.helpers import Validator

    from .typedefs import EvoTcsSchedulesT


def factory_tcs_schedules() -> Validator[EvoTcsSchedulesT]:
    """Factory for the schema of a backup of a TCS's schedules.

    Has only the pythonic casing, as it is not a schema of the vendor's. A zone must
    have an id or a name, but which of them is needed depends upon how the backup is to
    be matched, so that is not checked here. Nor is the lack of a DHW's id, as it is
    needed only if matching by id (a TCS has 0-1 DHW).
    """

    SCH_ZONE: Final = vol.Schema(
        {
            # at least one of these is required, see SCH_ZONE_ID_OR_NAME
            vol.Optional(SZ_ZONE_ID): str,
            vol.Optional(SZ_NAME): str,
            vol.Required(SZ_DAILY_SCHEDULES): vol.All(
                [_factory_zon_day_of_week(Case.PYTHONIC)], _NUM_DAYS
            ),
        },
        extra=vol.PREVENT_EXTRA,
    )

    SCH_ZONE_ID_OR_NAME: Final = vol.All(SCH_ZONE, vol.AtLeastOne(SZ_ZONE_ID, SZ_NAME))

    SCH_DHW: Final = vol.Schema(
        {
            vol.Optional(SZ_DHW_ID): str,
            vol.Required(SZ_DAILY_SCHEDULES): vol.All(
                [_factory_dhw_day_of_week(Case.PYTHONIC)], _NUM_DAYS
            ),
        },
        extra=vol.PREVENT_EXTRA,
    )

    return vol.Schema(
        {
            vol.Required(SZ_ZONES): [SCH_ZONE_ID_OR_NAME],
            vol.Optional(SZ_DHW): SCH_DHW,
        },
        extra=vol.PREVENT_EXTRA,
    )
