"""The format of a backup of a TCS's schedules (for the TCC v2 API).

This format is the library's own, not the vendor's (so it isn't in the schemas folder),
but each schedule within it is as per the vendor's (see: schemas/schedule.py), and is
validated only by its zone/DHW (see: its SCH_SCHEDULE_PUT), not here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import probatio as vol

from .const import SZ_DAILY_SCHEDULES, SZ_DHW, SZ_DHW_ID, SZ_NAME, SZ_ZONE_ID, SZ_ZONES

if TYPE_CHECKING:
    from _evohome.helpers import Validator

    from .typedefs import EvoTcsSchedulesT


# These validate only the wrapper of each schedule, not the schedule itself

# As returned by get_schedules(): each zone has its id and name, and a DHW has its id

_SCH_GET_ZONE: Final = vol.Schema(
    {
        vol.Required(SZ_ZONE_ID): str,
        vol.Required(SZ_NAME): str,
        vol.Required(SZ_DAILY_SCHEDULES): [dict],
    },
    extra=vol.PREVENT_EXTRA,
)

_SCH_GET_DHW: Final = vol.Schema(
    {
        vol.Required(SZ_DHW_ID): str,
        vol.Required(SZ_DAILY_SCHEDULES): [dict],
    },
    extra=vol.PREVENT_EXTRA,
)

SCH_GET_SCHEDULES: Final[Validator[EvoTcsSchedulesT]] = vol.Schema(
    {
        vol.Required(SZ_ZONES): [_SCH_GET_ZONE],
        vol.Optional(SZ_DHW): _SCH_GET_DHW,
    },
    extra=vol.PREVENT_EXTRA,
)

# As accepted by set_schedules(), which is more relaxed: a zone must have an id or a
# name, but which of them is needed depends upon how the backup is to be matched, so
# that is not checked here. Nor is the lack of a DHW's id, as it is needed only if
# matching by id (a TCS has 0-1 DHW).

_SCH_SET_ZONE: Final = vol.All(
    vol.Schema(
        {
            vol.Optional(SZ_ZONE_ID): str,
            vol.Optional(SZ_NAME): str,
            vol.Required(SZ_DAILY_SCHEDULES): [dict],
        },
        extra=vol.PREVENT_EXTRA,
    ),
    vol.AtLeastOne(SZ_ZONE_ID, SZ_NAME),
)

_SCH_SET_DHW: Final = vol.Schema(
    {
        vol.Optional(SZ_DHW_ID): str,
        vol.Required(SZ_DAILY_SCHEDULES): [dict],
    },
    extra=vol.PREVENT_EXTRA,
)

SCH_SET_SCHEDULES: Final[Validator[EvoTcsSchedulesT]] = vol.Schema(
    {
        vol.Required(SZ_ZONES): [_SCH_SET_ZONE],
        vol.Optional(SZ_DHW): _SCH_SET_DHW,
    },
    extra=vol.PREVENT_EXTRA,
)
