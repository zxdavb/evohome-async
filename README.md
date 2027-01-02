# evohome-async

![ruff](https://github.com/zxdavb/evohome-async/actions/workflows/check-lint.yml/badge.svg)
![mypy](https://github.com/zxdavb/evohome-async/actions/workflows/check-type.yml/badge.svg)
![pytest](https://github.com/zxdavb/evohome-async/actions/workflows/check-tests.yml/badge.svg)
![PyPI](https://img.shields.io/pypi/v/evohome-async?label=pypi%20package)
![Python version](https://img.shields.io/python/required-version-toml?tomlFilePath=https%3A%2F%2Fraw.githubusercontent.com%2Fzxdavb%2Fevohome-async%2Fmain%2Fpyproject.toml)
![PyPI - Downloads](https://img.shields.io/pypi/dm/evohome-async)
![License](https://img.shields.io/pypi/l/evohome-async)

Python client to asynchronously access the [Total Connect Comfort](https://international.mytotalconnectcomfort.com/Account/Login) RESTful API.

It provides support for Resideo TCC-based systems, such as **Evohome**, **Round Thermostat**, **VisionPro** and others:

- it supports _only_ EU/APAC-based systems, please use (e.g.) [somecomfort](https://github.com/mkmer/AIOSomecomfort) for North America-based systems
- it provides Evohome support for [Home Assistant](https://www.home-assistant.io/integrations/evohome) and other automation platforms

> **NOTE:** the vendor API available to this library does not currently support cooling.

This client _requires_ the [aiohttp](https://pypi.org/project/aiohttp/) library. If you prefer a non-async client, [evohome-client](https://github.com/watchforstock/evohome-client) uses [requests](https://pypi.org/project/requests/) instead.

## CLI for schedules (currently WIP)

To install a basic CLI:

```bash
pip install 'evohome-async[cli]'

evo-client --help
```

For example, to backup schedules (including DHW, if any):

```bash
evo-client -u username@gmail.com -p password get-schedules schedules.json --loc-idx 2
```

... and to restore:

```bash
evo-client -u username@gmail.com -p password set-schedules schedules.json --loc-idx 2
```

The `--loc-idx` (from 0) is needed only if you have more than one location: use `get-locations` to list them.

To match the schedules to zones by name, rather than by ID (e.g. if the controller was replaced), add `--match-by-name`. See [below](#backing-up-and-restoring-schedules-currently-wip) for what is restored.

To get the schedule of only one zone, use its ID (or `HW` for the DHW):

```bash
evo-client -u username@gmail.com -p password get-schedule 3432521 --loc-idx 2
```

To avoid exceeding the vendor's API rate limit, it will restore the access token cache, unless you use the `--no-load-tokens` switch.

> **NOTE:** the CLI saves your access tokens to `~/.config/evohome/.evo-cache.tmp~`. Only you can read this file, but anyone who has a copy of it could access your account.

## Example code

The library has no way of storing the access token (see [rate limits](#the-vendors-rate-limits)), so you provide one, by subclassing `AbstractTokenManager`:

```python
import asyncio
import json
from pathlib import Path

import aiohttp

from evohomeasync2 import AbstractTokenManager, EvohomeClient, SystemMode

TOKEN_FILE = Path("tokens.json")  # keep this private: it gives access to your account


class TokenManager(AbstractTokenManager):
    async def save_access_token(self) -> None:  # called whenever there is a new token
        TOKEN_FILE.write_text(json.dumps(self.export_access_token()))

    def load_access_token(self) -> None:
        if TOKEN_FILE.exists():
            self.import_access_token(json.loads(TOKEN_FILE.read_text()))


async def main(username: str, password: str) -> None:
    async with aiohttp.ClientSession() as websession:
        token_manager = TokenManager(username, password, websession)
        token_manager.load_access_token()

        ec2 = EvohomeClient(token_manager)
        await ec2.setup()  # usually only once: gets the config of the user's locations

        loc = ec2.locations[0]
        await loc.get_status()  # e.g. every few minutes: gets its current status

        for zone in loc.gateways[0].systems[0].zones:
            print(zone.name, zone.temperature)

        comm_task = await loc.gateways[0].systems[0].set_mode(SystemMode.AUTO)
        async with asyncio.timeout(30):  # else waits forever, if the gateway is offline
            await comm_task.wait()  # raises CommTaskFailedError if the change fails


asyncio.run(main("username@gmail.com", "password"))
```

## Backing up and restoring schedules (currently WIP)

`ControlSystem.backup_schedules()` returns the schedules of a TCS's zones and its DHW (if any):

```json
{
  "zones": [
    {"zone_id": "3432521", "name": "Lounge", "daily_schedules": [...]},
    {"zone_id": "3432576", "name": "Kitchen", "daily_schedules": [...]}
  ],
  "dhw": {"dhw_id": "3933910", "daily_schedules": [...]}
}
```

A zone/DHW whose schedule can't be retrieved is left out, with a warning. An empty schedule (`[]`) is kept, as a zone may have no schedule. If that leaves none, `InvalidGetScheduleError` is raised.

`ControlSystem.restore_schedules()` restores them:

- by default, a schedule is matched to a zone/DHW by its id, and names are ignored
- with `match_by_name=True`, a schedule is matched to a zone by its name, and ids are ignored (and needn't be present); the DHW needs no matching, as a TCS has at most one

An empty schedule is skipped, as the vendor would reject it. Each of these is also skipped, with a warning, and the others are restored:

- a schedule that has no match
- schedules with the same id (or name, if matching by name), or with a name that zones share, as their match is ambiguous
- a schedule that is invalid for its zone/DHW: it must have every day of the week, and be within the limits of that zone/DHW (e.g. its minimum temperature)

A zone/DHW without a schedule in the backup is left as it is, also with a warning.

There is also a warning for each of these, but the schedule is still restored:

- a zone that is matched by id, but has another name in the backup (e.g. it has since been renamed)
- times that are repeated in a day

Times or temperatures that are not a multiple of the resolution of the zone/DHW (usually 10 minutes, and 0.5 degrees) are also restored, and are logged only at `DEBUG`.

The schedules are restored one at a time, waiting for each to finish. This usually takes up to 20 seconds per zone, so it can take minutes. If one fails, there is a warning, and the others are still restored, but if one has no result after 2 minutes, or there is an error that would affect the others too (e.g. no connection), the rest are not attempted.

The progress of a restore is logged at `INFO` (by the `evohomeasync2` logger), and the CLI shows it.

`restore_schedules()` returns what became of each schedule in the backup, in the same order:

```json
{
  "matched_by": "name",
  "zones": [
    {"source": "Lounge", "target": "3432521", "status": "restored"},
    {"source": "Old Room", "target": null, "status": "unmatched"}
  ],
  "dhw": {"source": null, "target": "3933910", "status": "restored"}
}
```

The `source` is the id (or name, if matching by name) in the backup, and is `null` if it has none, as is always so for the DHW if matching by name. The `target` is the id of the zone/DHW that it matches. There is a `dhw` only if the backup has one. The `status` is a `RestoreStatus`:

| status          | meaning                                                                       |
| --------------- | ----------------------------------------------------------------------------- |
| `restored`      | it appears to have been restored                                              |
| `empty`         | it was not sent, as it has no days                                            |
| `unmatched`     | it was not sent, as it doesn't match exactly one zone/DHW                     |
| `invalid`       | it was not sent, as it is invalid for its zone/DHW                            |
| `rejected`      | the vendor refused it                                                         |
| `failed`        | it couldn't be sent, or the vendor couldn't send it on to the system          |
| `unconfirmed`   | it was (or may have been) sent, but its outcome is not known                  |
| `not_attempted` | it was not sent, as the restore stopped before it                             |

It is worth trying again only for those that are `failed`, `unconfirmed` or `not_attempted`.

`InvalidSetScheduleError` is raised, and nothing is restored, if the format is invalid, if no schedule has a match, or if there are none to restore as they are invalid. Any other error (e.g. no connection) is raised only if no schedules had been sent before it.

> **NOTE:** even `restored` is not proof that the controller has the schedule. If it is off (but its gateway is on), the vendor accepts it, but it is lost, and it may take 15 minutes for the vendor to notice. To be sure, check a schedule on the controller's screen.

> **NOTE:** the library doesn't get a schedule again after it is sent, so if its restore failed, the `schedule` attribute of that zone/DHW is not what the vendor has. If its `schedule_last_submitted` is later than its `schedule_last_fetched`, use `get_schedule()`, but only once the restore has finished.

> **NOTE:** the format changed after v3.6.0: backups made by earlier versions (a list of schedules) can't be restored.

## The vendor's rate limits

The vendor limits only **authentication**: requests made with a valid access token or session ID (e.g. getting a location's status) have not been rate-limited, even at many per second. In particular:

- a few **password** logins in quick succession (a v2 access token via the user's username/password, or a v1 session ID) are refused with a `429 Too Many Requests`: sometimes after as few as one or two, as the allowance takes hours to recover after earlier logins
- **refreshing** a v2 access token (via its refresh token) has not been limited, even while password logins were being refused
- the vendor's 429s have no `Retry-After` header, so `AuthRateLimitExceededError.retry_after` is a default of 15 minutes; a lockout usually lifts within 5 minutes (often within 2½), but one lasted almost 18 minutes while it was retried every 30 seconds, so don't retry before then

So, save the access token (and refresh token) or session ID, and load it when you start, rather than logging in with the password each time (as in the example above, and as the CLI does), and wait `retry_after` seconds after a 429 before logging in again.

## Differences from non-async version

It is loosely based upon <https://github.com/watchforstock/evohome-client>, but async-aware.

The difference between the **evohome-async** and **evohome-client** libraries are significant, but it should be relatively straightforward to port your code over to this async library should you wish.

For example, entity ID attrs are `.id` and no longer `.dhwId`, `zoneId`, etc.

Other differences include (but are not limited to):

- namespace is refactored (simpler), and attrs are `snake_case` rather than `camelCase`
- all datetimes are now TZ-aware internally, and exposed as such
- can import schedule JSON by name as well as by zone/dhw id
- newer API exposes an **AbstractTokenManager** class (for authentication) and an **Auth** class (for authorization)
- older API exposes an **AbstractSessionManager** class (for authentication) and an **Auth** class (for authorization)
- exceptions are parochial (e.g. `AuthenticationFailedError`) rather than generic (`TypeError`)
- improved logging: better error messages when things do go wrong
- additional logging: e.g. logs a warning for any active faults
- is now fully typed, including TypedDicts and py.typed
- uses best of class linting/typing via **ruff**/**mypy**/**ty**
- more extensive testing via **pytest**
- (WIP) extended compatibility beyond pure evohome systems (e.g. VisionPro)

---

## Development

This is how to set up a development environment.

### Prerequisites

- Python 3.14 for local dev (HA stable requires 3.14); CI also tests the version before HA's, and the next one once it is released
- [uv](https://docs.astral.sh/uv/)

### Setup

```bash
git clone https://github.com/zxdavb/evohome-async
cd evohome-async

uv sync --all-extras  # creates .venv/ Python pinned via .python-version

prek install  # install pre-commit git hooks
```

### Running tests and linting

```bash
source .venv/bin/activate

ruff check .
ruff format --check .
mypy
ty check
pytest --cov=src --cov-report=term-missing
prek run --all-files  # all pre-commit hooks
```

Alternatively, prefix each command with `uv run` to skip activation.
