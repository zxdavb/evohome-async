#!/usr/bin/env python3
"""The commands of the evohome CLI."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from contextlib import contextmanager
from datetime import datetime as dt
from typing import TYPE_CHECKING, Final, TypedDict

import aiohttp
import asyncclick as click

from _evohome.helpers import redact_secrets
from evohomeasync2 import ControlSystem, EvohomeClient, EvohomeError, HotWater, Zone
from evohomeasync2.const import (
    SZ_DHW,
    SZ_LOCATION_ID,
    SZ_LOCATION_INFO,
    SZ_MATCHED_BY,
    SZ_NAME,
    SZ_SCHEDULE,
    SZ_SOURCE,
    SZ_STATUS,
    SZ_USERNAME,
    SZ_ZONES,
    URL_USR_LOCATIONS,
    RestoreStatus,
)
from evohomeasync2.main import SCH_USR_LOCATIONS

from .auth import (
    TokenCacheManager,
    delete_password_from_keyring,
    delete_username_from_keyring,
    get_password_from_keyring,
    get_username_from_keyring,
    is_keyring_available,
    save_password_to_keyring,
    save_username_to_keyring,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from io import TextIOWrapper

    from evohomeasync2 import Location
    from evohomeasync2.typedefs import EvoLocConfigResponseT, EvoTcsRestoreResultT

# all _DBG_* flags are only for dev/test and should be False for published code
_DBG_DEBUG_CLI = False  # for debugging of click

DEBUG_ADDR: Final = "127.0.0.1"
DEBUG_PORT: Final = 5679

_EC2: Final = "ec2"

_DHW: Final = "HW"  # in lieu of the ID of the DHW, as a TCS has at most one

_LOGGER: Final = logging.getLogger(__name__)


class _ApiCtxObjT(TypedDict):
    """The ctx.obj of a command that uses the vendor's API."""

    ec2: EvohomeClient


class _NoApiCtxObjT(TypedDict):
    """The ctx.obj of a command that does not use the vendor's API."""

    username: str | None


# User-facing messages go to stderr via click.echo(err=True), keeping stdout
# clean for data output (JSON) that can be piped/redirected.
# The logging framework also writes to stderr, so warning/debug diagnostics from
# the library and from keyring helpers never corrupt piped data either.


def _start_debugging(*, wait_for_client: bool | None = None) -> None:
    import debugpy  # noqa: PLC0415

    try:
        debugpy.listen((DEBUG_ADDR, DEBUG_PORT))
    except RuntimeError:
        click.echo(
            f"Debugging is already enabled on: {DEBUG_ADDR}:{DEBUG_PORT}", err=True
        )
        raise
    else:
        click.echo(
            f"Debugging is enabled, listening on: {DEBUG_ADDR}:{DEBUG_PORT}", err=True
        )

    if wait_for_client and not debugpy.is_client_connected():
        click.echo(" - execution paused, waiting for debugger to attach...", err=True)
        debugpy.wait_for_client()
        click.echo(" - debugger is now attached, continuing execution.", err=True)


if _DBG_DEBUG_CLI:
    _start_debugging(wait_for_client=True)


def _check_zone_id(ctx: click.Context, param: click.Option, value: str) -> str:
    """Validate the zone_id argument (the vendor's ID of a zone, or 'HW' for DHW)."""

    if value.upper() == _DHW:
        return _DHW

    if not value.isdecimal():
        raise click.BadParameter("must be the ID of a zone (e.g. 3432521), or 'HW'")

    return value


def _check_positive_int(
    ctx: click.Context, param: click.Option, value: int | None
) -> int | None:
    """Validate the parameter is a positive int (if it was given)."""

    if value is not None and value < 0:
        raise click.BadParameter("must >= 0")

    return value


def _list_locations(ec2: EvohomeClient) -> str:
    """Return a list of the locations, each with its idx (as used by --loc-idx)."""
    return "\n".join(
        f"{i}: {loc.name} ({loc.id})" for i, loc in enumerate(ec2.locations)
    )


def _get_location(ec2: EvohomeClient, loc_idx: int | None) -> Location:
    """Get the Location object for the specified location idx.

    It must be specified if there is more than one location, so that the user isn't
    given (or doesn't change) the wrong one.
    """

    if loc_idx is None:
        if len(ec2.locations) > 1:
            raise click.ClickException(
                "There is more than one location, so use --loc-idx:\n"
                + _list_locations(ec2)
            )
        loc_idx = 0

    try:
        return ec2.locations[loc_idx]
    except IndexError:
        raise click.ClickException(
            f"loc-idx {loc_idx} is out of range (max idx: {len(ec2.locations) - 1})"
        ) from None


def _get_tcs(ec2: EvohomeClient, loc_idx: int | None) -> ControlSystem:
    """Get the ControlSystem object for the specified location idx."""

    loc = _get_location(ec2, loc_idx)

    if loc.tcs is None:
        raise click.ClickException(f"There is no system at {loc.name} ({loc.id})")
    return loc.tcs


async def _get_full_config(ec2: EvohomeClient, loc: Location) -> EvoLocConfigResponseT:
    """Get the full config of a location (i.e. incl. its gateways, TCSs, zones & DHW).

    It is as given by the vendor, so includes any zones that the client ignores (e.g.
    ghost zones), which those of its entities would not.
    """

    configs = await ec2.auth.get(
        URL_USR_LOCATIONS.format(user_id=ec2.user_id), schema=SCH_USR_LOCATIONS
    )

    for config in configs:
        if config[SZ_LOCATION_INFO][SZ_LOCATION_ID] == loc.id:
            return config

    raise click.ClickException(f"{loc} is no longer one of the user's locations")


@contextmanager
def _show_progress(logger: logging.Logger) -> Generator[None]:
    """Show the progress of a command that may take minutes (the library logs it)."""

    old_level = logger.level

    if not logger.isEnabledFor(logging.INFO):  # it is, if --debug
        logger.setLevel(logging.INFO)

    try:
        yield
    finally:
        logger.setLevel(old_level)


def _write_json(output_file: TextIOWrapper, data: object, description: str) -> None:
    """Write the data as JSON (any datetimes, e.g. of a status, are as ISO 8601).

    Then, tell the user what was retrieved, and the file it was saved to (if any).
    """

    output_file.write(json.dumps(data, indent=4, default=dt.isoformat) + "\n")

    is_stdout = output_file.name == "<stdout>"
    saved_to = "" if is_stdout else f", saved to {output_file.name}"
    click.echo(f"Retrieved {description}{saved_to}.", err=True)


def _require_keyring() -> None:
    """Raise a ClickException if no working keyring backend is available."""

    if not is_keyring_available():
        raise click.ClickException(
            "No keyring backend available; install a supported backend"
            " (e.g. 'pip install keyrings.alt' or 'pip install secretstorage')."
        )


def _loc_idx_option[FC: Callable[..., object]](f: FC) -> FC:
    """Add a --loc-idx / -l option to a command."""
    return click.option(
        "--loc-idx",
        "-l",
        callback=_check_positive_int,
        default=None,
        type=int,
        help="The location idx (from 0), required if there is more than one.",
    )(f)


def _output_file_argument[FC: Callable[..., object]](f: FC) -> FC:
    """Add an optional FILE argument, to write to, to a command."""
    return click.argument(
        "output_file", metavar="[FILE]", type=click.File("w"), default="-"
    )(f)


def _input_file_argument[FC: Callable[..., object]](f: FC) -> FC:
    """Add a (required) FILE argument, to read from, to a command."""
    return click.argument("input_file", metavar="FILE", type=click.File())(f)


async def _setup(ec2: EvohomeClient) -> None:
    """Get the config of the user's locations, and then the status of each."""

    await ec2.setup()

    if (num := len(ec2.locations)) > 1:  # as EvohomeClient.update() warns
        ec2.logger.warning(
            f"There are {num} locations. Reduce the risk of exceeding API rate "
            "limits by individually updating only necessary locations."
        )

    for loc in ec2.locations:
        await loc.get_status()


class _Group(click.Group):
    """A group that shows the help of a command without first authenticating."""

    async def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        """Find the command (this is before the group itself is invoked)."""

        name, cmd, cmd_args = await super().resolve_command(ctx, args)

        if cmd and "--help" in cmd_args:
            await cmd.make_context(name, cmd_args, parent=ctx)  # shows help, and exits

        return name, cmd, cmd_args


@click.group(cls=_Group)
@click.option("--username", "-u", default=None, help="The TCC account username.")
@click.option("--password", "-p", default=None, help="The TCC account password.")
@click.option(
    "--save-credentials",
    is_flag=True,
    help="Save the username and password to the system keyring.",
)
@click.option("--no-load-tokens", is_flag=True, help="Don't load the token cache.")
@click.option("--debug", "-d", is_flag=True, help="Enable debug logging.")
@click.pass_context
async def cli(
    ctx: click.Context,
    username: str | None,
    password: str | None,
    *,
    save_credentials: bool | None = None,
    no_load_tokens: bool | None = None,
    debug: bool | None = None,
) -> None:
    """A demonstration CLI for the evohomeasync2 client library."""

    if debug:  # Do first
        _start_debugging(wait_for_client=True)

    logging.basicConfig(
        level=logging.DEBUG if debug else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
    )

    # Commands that don't need an API connection skip the auth flow entirely.
    if ctx.invoked_subcommand == "clear-credentials":
        _require_keyring()

        no_api_obj: _NoApiCtxObjT = {
            SZ_USERNAME: username,  # may be None; command will handle it
        }
        ctx.obj.update(no_api_obj)
        return

    if username is None:
        username = get_username_from_keyring() or await click.prompt("Username")
    assert isinstance(username, str)  # resolved via CLI arg, keyring, or prompt

    if password is None:
        password = get_password_from_keyring(username) or await click.prompt(
            "Password", hide_input=True
        )
    assert isinstance(password, str)  # resolved via CLI arg, keyring, or prompt

    # closed when the context is, even if the subcommand fails (e.g. a usage error)
    websession = await ctx.with_async_resource(
        aiohttp.ClientSession()  # timeout=aiohttp.ClientTimeout(total=30))
    )
    token_manager = TokenCacheManager(username, password, websession)

    if not no_load_tokens:  # then restore cached tokens, if any
        await token_manager.load_from_cache()

    ec2 = EvohomeClient(token_manager, debug=bool(debug))

    click.echo("Authenticating and retrieving installation...", err=True)

    await _setup(ec2)

    click.echo(f"Retrieved {len(ec2.locations)} location(s).", err=True)

    # save the (now valid) tokens when the context is closed, before the websession
    # is closed (callbacks are called in reverse order of registration)
    ctx.call_on_close(token_manager.save_access_token)

    if save_credentials:
        _require_keyring()
        save_username_to_keyring(username)
        save_password_to_keyring(username, password)

    api_obj: _ApiCtxObjT = {_EC2: ec2}
    ctx.obj.update(api_obj)


@cli.command()
@click.pass_context
async def get_locations(ctx: click.Context) -> None:
    """List the locations, each with its index (as used by --loc-idx)."""

    obj: _ApiCtxObjT = ctx.obj

    click.echo(_list_locations(obj[_EC2]))


@cli.command()
@_loc_idx_option
@_output_file_argument
@click.pass_context
async def get_system_mode(
    ctx: click.Context, loc_idx: int | None, output_file: TextIOWrapper
) -> None:
    """Retrieve the system mode.

    It is written to FILE, or to the screen if there is none.
    """

    obj: _ApiCtxObjT = ctx.obj
    ec2 = obj[_EC2]

    tcs = _get_tcs(ec2, loc_idx)

    click.echo(f"Retrieving the system mode of {tcs.location.name}...", err=True)

    result = tcs.system_mode_status
    _write_json(output_file, result, "the system mode")


@cli.command()
@_loc_idx_option
@_output_file_argument
@click.option(
    "--no-redact",
    is_flag=True,
    help="Don't redact names (of the user, location & zones) and MAC addresses.",
)
@click.pass_context
async def dump_location(
    ctx: click.Context,
    loc_idx: int | None,
    output_file: TextIOWrapper,
    *,
    no_redact: bool,
) -> None:
    """Download the full config and the status of a location (e.g. for a bug report).

    Personal details are redacted, but the vendor's IDs (e.g. of the zones) are not. Some
    (the user's surname, email & street address) are redacted even if --no-redact.

    It is written to FILE, or to the screen if there is none.
    """

    obj: _ApiCtxObjT = ctx.obj
    ec2 = obj[_EC2]

    loc = _get_location(ec2, loc_idx)

    click.echo(f"Retrieving the config and status of {loc.name}...", err=True)

    result = {
        "config": await _get_full_config(ec2, loc),
        "status": await loc.get_status(),
    }

    _write_json(
        output_file,
        result if no_redact else redact_secrets(result),
        "the config and status",
    )


@cli.command()
@click.argument(  # zone-id
    "zone-id",
    callback=_check_zone_id,
    type=str,
)
@_loc_idx_option
@_output_file_argument
@click.pass_context
async def get_schedule(
    ctx: click.Context, zone_id: str, loc_idx: int | None, output_file: TextIOWrapper
) -> None:
    """Download the schedule of a zone of a system, or of its DHW (WIP).

    ZONE_ID is the vendor's ID of the zone (e.g. 3432521), or HW for the DHW. If there
    is no such zone, those of the system are listed.

    The schedule is written to FILE, or to the screen if there is none.
    """

    obj: _ApiCtxObjT = ctx.obj
    ec2 = obj[_EC2]

    tcs = _get_tcs(ec2, loc_idx)

    zon: HotWater | Zone
    if zone_id == _DHW:
        if tcs.hotwater is None:
            raise click.ClickException("This system has no DHW")
        zon = tcs.hotwater
    elif zone_id not in tcs.zone_by_id:
        available = [f"{z.id} ({z.name})" for z in tcs.zones]
        if tcs.hotwater:
            available.append(_DHW)
        raise click.ClickException(
            f"Zone '{zone_id}' not found (available: {', '.join(available)})"
        )
    else:
        zon = tcs.zone_by_id[zone_id]

    click.echo(f"Retrieving the schedule of {zon.name}...", err=True)

    schedule = {zon.id: {SZ_NAME: zon.name, SZ_SCHEDULE: await zon.get_schedule()}}

    _write_json(output_file, schedule, "1 schedule")


@cli.command()
@_loc_idx_option
@_output_file_argument
@click.pass_context
async def get_schedules(
    ctx: click.Context, loc_idx: int | None, output_file: TextIOWrapper
) -> None:
    """Download all the schedules of a system.

    They are written to FILE, or to the screen if there is none.
    """

    obj: _ApiCtxObjT = ctx.obj
    ec2 = obj[_EC2]

    tcs = _get_tcs(ec2, loc_idx)

    click.echo(f"Retrieving the schedules of {tcs.location.name}...", err=True)

    schedules = await tcs.backup_schedules()

    num_schedules = len(schedules[SZ_ZONES]) + (SZ_DHW in schedules)

    _write_json(output_file, schedules, f"{num_schedules} schedule(s)")


def _not_restored(result: EvoTcsRestoreResultT) -> list[str]:
    """Return the schedules that may not have been restored, with the status of each."""

    no_source = f"(no {result[SZ_MATCHED_BY]})"

    by_label = [(r[SZ_SOURCE] or no_source, r[SZ_STATUS]) for r in result[SZ_ZONES]]
    if SZ_DHW in result:
        by_label.append(("DHW", result[SZ_DHW][SZ_STATUS]))

    return [
        f"{label}: {status.replace('_', ' ')}"
        for label, status in by_label
        if status not in (RestoreStatus.RESTORED, RestoreStatus.EMPTY)
    ]


@cli.command()
@_loc_idx_option
@_input_file_argument
@click.option(
    "--match-by-name",
    is_flag=True,
    help="Match schedules to zones by name, rather than by ID.",
)
@click.pass_context
async def set_schedules(
    ctx: click.Context,
    loc_idx: int | None,
    input_file: TextIOWrapper,
    *,
    match_by_name: bool,
) -> None:
    """Upload schedules to a system.

    They are read from FILE (- for stdin), as written by get-schedules.
    """

    obj: _ApiCtxObjT = ctx.obj
    ec2 = obj[_EC2]

    tcs = _get_tcs(ec2, loc_idx)

    try:
        schedules = json.loads(input_file.read())
    except ValueError as err:  # incl. JSONDecodeError, UnicodeDecodeError
        raise click.ClickException(f"The input file is not valid JSON: {err}") from err

    click.echo(
        f"Restoring the schedules of {tcs.location.name}"
        " (this may take several minutes)...",
        err=True,
    )

    with _show_progress(ec2.logger):
        result = await tcs.restore_schedules(schedules, match_by_name=match_by_name)

    if not_restored := _not_restored(result):
        raise click.ClickException(
            "Some schedules may not have been restored (see the warnings, above):\n"
            + "\n".join(f"- {line}" for line in not_restored)
        )

    click.echo("The schedules appear to have been restored.", err=True)


@cli.command()
@click.pass_context
async def clear_credentials(ctx: click.Context) -> None:
    """Remove all stored credentials from the system keyring."""

    cleared = False

    # delete password for the keyring-stored username
    stored_username: str | None = get_username_from_keyring()
    if stored_username:
        delete_password_from_keyring(stored_username)
        cleared = True

    # also delete password for the CLI-supplied username, if different
    obj: _NoApiCtxObjT = ctx.obj

    cli_username = obj[SZ_USERNAME]
    if cli_username and cli_username != stored_username:
        delete_password_from_keyring(cli_username)
        cleared = True

    cleared |= delete_username_from_keyring()

    click.echo(
        "Cleared stored credentials." if cleared else "No stored credentials found.",
        err=True,
    )


def main() -> None:
    """Run the CLI."""

    try:
        asyncio.run(cli(obj={}))  # default for ctx.obj is None

    except click.ClickException as err:
        click.echo(f"Error: {err}", err=True)
        sys.exit(-1)

    except (
        EvohomeError
    ) as err:  # e.g. bad credentials, no connection, invalid schedules
        _LOGGER.debug("The command has failed", exc_info=True)  # if --debug
        click.echo(f"Error: {err}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
