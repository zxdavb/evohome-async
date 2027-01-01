# Contributing to evohome-async

Thank you for your interest in contributing. This library is consumed by
[Home Assistant](https://www.home-assistant.io/integrations/evohome), so
contributions must meet production-quality standards.

In particular, the `>=` lower bounds in this project _must_ be compatible with Home Assistant:

- `pyproject.toml` — lower bounds must satisfy the latest HA release
- `requirements_dev.txt` — lower bounds must satisfy the latest HEAD of HA's dev branch

These versions are mirrored in the GitHub workflows and the pre-commit configuration; keep all three consistent.

**Please read this file in full before starting work.** AI-assisted PRs that
ignore these guidelines will be closed.

---

## Quick-start checklist

Before opening a PR, **every one** of these commands must pass cleanly:

```bash
ruff check .               # linting — zero warnings
ruff format --check .      # formatting
mypy --strict              # strict type checking
ty check                   # type checking (as well as mypy)
pytest                     # full test suite
```

You should also install the pre-commit checks - or run them manually - via prek:

```bash
prek run --all             # run pre-commit tests
```

If your change introduces a new warning or error, fix your code — do **not** add
suppression comments, per-file ignores, or mypy overrides. If you find a
pre-existing issue in the codebase, please raise it separately (or better yet,
submit a focused PR to fix it).

---

## Golden rules

### 1. The linting / typing config is not negotiable

`pyproject.toml` defines strict ruff and near-strict mypy settings on purpose.
PRs that weaken the configuration to make new code pass **will be rejected**.

Specifically:

- Do **not** add `# noqa`, `# type: ignore`, `per-file-ignores`, or new
  `[[tool.mypy.overrides]]` sections.
- Do **not** add new entries to `[tool.ruff.lint.ignore]`.
- The single existing mypy override is for vendored third-party code and is not
  a precedent for application code.

There are two type checkers, mypy and [ty](https://docs.astral.sh/ty/), and both must
pass (`mypy` and `ty check`, as in CI). Fix the code so that both are satisfied; do
**not** add `[tool.ty.rules]` overrides.

In the rare case that a suppression can't be avoided, it must target only the checker
that reports the problem: `# type: ignore[code]` for mypy, or `# ty: ignore[rule]` for
ty (which does not honour `# type: ignore[code]`). Never put both on the same line:
change the code instead. The one routine exception is a deliberate call of a
deprecated API, in a test of that API, which is marked `# ty: ignore[deprecated]`.

If you believe a rule is genuinely wrong for a specific case, raise it in the PR
description for discussion — do not silently suppress it.

### 2. All datetimes must be timezone-aware

This is enforced by both ruff (`DTZ` rules) and mypy.

```python
# ✅ Correct
from datetime import UTC, datetime as dt
now = dt.now(tz=UTC)

# ❌ Wrong — will be caught by DTZ005
from datetime import datetime
now = datetime.now()
```

The project convention is to alias:

- `from datetime import datetime as dt`, and
- `from datetime import timedelta as td`.

### 3. All I/O must be async

| Need          | Use              | Not                             |
|---------------|------------------|---------------------------------|
| HTTP requests | `aiohttp`        | `requests`, `urllib`            |
| File I/O      | `aiofiles`       | `open()`, `pathlib.read_text()` |
| CLI framework | `asyncclick`     | `click` (sync)                  |
| Sleep         | `asyncio.sleep()`| `time.sleep()`                  |

Never call blocking I/O in an async code path. The `ASYNC` ruff rules enforce
this.

This rule is for the library (`src/_evohome`, `src/evohomeasync`,
`src/evohomeasync2`), which shares its event loop with its host (e.g. HA). The CLI
(`src/evohome_cli`) runs one command at a time, with nothing else on its event loop,
so it may use click's own (sync) file handling, such as `click.File` for
`--input-file`/`--output-file`: do not make its I/O async just to follow this rule.

### 4. Use the project's exception hierarchy

See `src/_evohome/exceptions.py`. The exceptions are grouped by what the caller can do
about them:

```text
EvohomeError
│
├── ApiCallFailedError                # No usable reply: fix issue/try again later
│   ├── ApiConnectionFailedError      # No reply at all (e.g. DNS, timeout)
│   │   ├── AuthConnectionFailedError     # - is also an AuthenticationFailedError
│   ├── ApiRateLimitExceededError     # HTTP 429: try again later
│   │   ├── AuthRateLimitExceededError    # - is also an AuthenticationFailedError; retry_after defaults to 15 min
│   ├── AuthenticationFailedError
│   │   └── BadUserCredentialsError   # correct credentials before trying again
│   ├── ApiCallRejectedError          # A 4xx (not a 401/429): trying again will not help
│   └── CommTaskFailedError           # A PUT was accepted, but its comm task failed
│
├── BadApiRequestError                # The arguments are unusable (no API call attempted)
│   ├── InvalidSetModeError
│   └── InvalidSetScheduleError
│
├── BadApiResponseError               # The reply is not as expected: report it
│   ├── InvalidGetConfigError
│   │   └── GhostZoneError            # a corrupt zone (delete it?)
│   ├── InvalidGetStatusError
│   └── InvalidGetScheduleError
│
└── ClientStateError                  # The client lacks the data: fetch it first
    ├── NotFetchedError               # - config, status or schedule data absent
    └── StaleConfigError
```

`ApiRequestFailedError` and `InvalidSystemModeError` are deprecated aliases (used by
the HA integration), for `ApiCallFailedError` and `InvalidSetModeError`. Accessing
either emits a `DeprecationWarning` (they are served by a module `__getattr__()`, from
`deprecated_getattr()` in `_evohome/exceptions.py`).

The request/response subclasses are named after the method that raises them (`set_*`,
`get_*`). Their previous names (`InvalidConfigError`, `InvalidModeRequestError`,
`InvalidScheduleError`, `InvalidScheduleRequestError`, `InvalidStatusError`) are still
aliases, which do not (yet) warn, as they are used by the HA integration: they are to be
deprecated in v4.0. Do not use them in this library. `GhostZoneError` is also to be
deprecated, in favour of the reason of an `InvalidGetConfigError`.

Every error that the library raises (each `ApiCallFailedError`, `BadApiRequestError`,
`BadApiResponseError` and `ClientStateError`, and each of their subclasses) has a
`reason` (an `ApiCallErrorReason`, `RequestErrorReason`, `ResponseErrorReason` or
`ClientStateErrorReason`), so that callers (e.g. HA) need not parse its message. Reasons
are named `PARAM_PROBLEM` (e.g. `MODE_UNKNOWN`), and their values are prefixed `api_`
(the call itself), `set_` (a request) or `get_` (a response), as are the errors' names,
or `cfg_` (e.g. `api_rate_limited`, `set_mode_unknown`, `get_schedule_missing`,
`cfg_location_no_tcs`): so every value is unique.
An `ApiCallErrorReason` is the cause, and the class is its context: e.g. an
`AuthenticationFailedError` may be `CONNECTION_FAILED`, as may any other call.
`reason` and `details` are declared on `EvohomeError`, so a caller that catches only it
can still use them; a bare `EvohomeError` (never raised by the library) has the reason
`EvohomeErrorReason.ERROR_UNSPECIFIED` (`evo_error_unspecified`).
Each also has `details`: only the structured values that its message may use as
placeholders, or, for an `ApiCallFailedError`, the vendor's error code (`code`, e.g.
`DeviceIsLost`), if its response has one. For an `InvalidSetModeError`, `details` has
only categorical values (a quantity, such as a temperature, an until or a timespan, is in
the message only): always the `mode` requested (as given, if it is unknown), and the
categorical argument that the reason is about (`state`, or the `timing_mode`: `until`,
`duration` or `period`), and from the config only the constraint that was broken
(`required_timing_mode`). Nothing is calculated. The `reason` is optional only so that the error can still be raised
with a bare message (e.g. by HA's tests): it is then the class's default (e.g.
`STATUS_INVALID` for an `InvalidGetStatusError`, or a catch-all such as `MODE_INVALID`
for an `InvalidSetModeError`), so is never `None`. So the library raises an error with
a `reason` only if it is not the class's default (e.g. not `RATE_LIMITED`, for an
`ApiRateLimitExceededError`, nor `STATUS_INVALID`, for an `InvalidGetStatusError`).

The reasons' values are public API: renaming or removing one is a breaking change, but
adding one is not. So are each reason's `details` keys: a reason has the same keys
wherever it is raised (e.g. `TIMESPAN_NOT_ALLOWED` always has `mode` and `timing_mode`), so
that a caller can use them (e.g. as the placeholders of a translated message); a reason
whose keys would differ is two reasons. The one exception is the vendor's `code`, which
an `ApiCallFailedError` has only if the vendor's response had one. `tests/internal/test_error_reasons.py` checks that
no error is created with its class's default reason, that each reason's `details` keys
are fixed, that every reason is used, and that every value is unique (and prefixed). Add any new raise site of an `InvalidSetModeError` to
`tests/public/test_v2_mode_request_reasons.py`.

- Do **not** raise generic `Exception`, `RuntimeError`, or `ValueError` in library
  code - instead, raise exceptions based upon `EvohomeError`.
- An `AuthenticationFailedError` is an `ApiCallFailedError`, and has a `status` too. A
  handler that acts upon the `status` of an `ApiCallFailedError` (e.g. a 400, or a 401)
  must first let any `AuthenticationFailedError` pass.
- A `BadApiRequestError` means a request was never sent, as the arguments failed this
  library's checks. An `ApiCallRejectedError` means a request (a GET or a PUT) was
  sent, but the vendor refused it (a 4xx, other than a 401 or a 429).
- Do **not** use bare `except Exception:` — catch the specific type you expect.
- Never silently swallow errors with `pass`. At minimum, log a warning.

### 5. No `sys.exit()` in library code

Only the CLI entry-point (`main()` in `client.py`) may call `sys.exit()`.
Library code must raise exceptions and let callers decide.

### 6. Dependencies require discussion

Do not add, remove, or change entries in `[project.dependencies]` without prior
agreement. This library is a transitive dependency of Home Assistant — every new
dependency has significant downstream impact.

Optional dev/CLI dependencies in `requirements_*.txt` are less sensitive but
still warrant justification.

---

## Code conventions

| Topic             | Convention                                                    |
| ----------------- | ------------------------------------------------------------- |
| Attribute names   | `snake_case` (not `camelCase`)                                |
| Entity IDs        | `.id` (not `.zoneId`, `.dhwId`)                               |
| Constants         | `UPPER_SNAKE_CASE`                                            |
| Private members   | `_prefixed`                                                   |
| Datetime import   | `from datetime import datetime as dt`                         |
| Timedelta import  | `from datetime import timedelta as td`                        |
| UTC import        | `from datetime import UTC`                                    |
| Logging           | `_LOGGER = logging.getLogger(__name__)`                       |
| Type annotations  | Required on every function/method                             |
| Structured dicts  | `TypedDict`, not `dict[str, Any]`                             |
| Schema validation | `import probatio as vol` (not pydantic, not dataclasses)      |
| Exception binding | `except SomeError as err:`                                    |
| Build backend     | Hatchling — version lives in `src/_evohome/__init__.py`       |

### Naming the clients

| Name                                  | For                                                    |
| ------------------------------------- | ------------------------------------------------------ |
| `import evohomeasync as evo1`         | the v1 package                                         |
| `import evohomeasync2 as evo2`        | the v2 package                                         |
| `EvohomeClientV1` / `EvohomeClientV2` | the client classes, as aliases (not `EvohomeClient1`)  |
| `ec1` / `ec2`                         | a client instance (or a fixture that yields one)       |
| `ec`                                  | a client instance, only where noted below              |

Use a bare `ec` only:

- in a function that takes either version (e.g. `get_loc(ec: evo1.EvohomeClient | evo2.EvohomeClient)`), or
- within `src/evohomeasync` or `src/evohomeasync2`, which never refer to the other version.

Elsewhere, i.e. in `src/_evohome`, `src/evohome_cli` and `tests/`, use `ec1` or `ec2`.
Do not use `evo` for a client. In the CLI, the click context key is `_EC2` (`"ec2"`).

### Naming values taken from JSON

A name taken from a JSON key (an attribute, variable or parameter) holds that key's value,
never the dict that contains it. If the containing dict is kept, it has its own name:

```python
# bare_schedule is {"daily_schedules": [...]}

# ✅ Correct
self._daily_schedules = bare_schedule[SZ_DAILY_SCHEDULES]

# ❌ Wrong — would need self._daily_schedules[SZ_DAILY_SCHEDULES]
self._daily_schedules = bare_schedule
```

A shorter name than the key's is fine if there is little risk of confusion, otherwise use
the key's name in full:

```python
mode = setpoint_status[SZ_SETPOINT_MODE]  # OK, if there is no other mode nearby
setpoint_mode = setpoint_status[SZ_SETPOINT_MODE]  # if there is, e.g. a system mode
```

### Deprecations

Deprecate a method with `@warnings.deprecated(...)`, and a module-level name with
`deprecated_getattr()`; the message names the replacement. Tests use the replacement,
except those that test the deprecated name itself, which do so under
`pytest.warns(DeprecationWarning)` (so the test suite passes with
`-W error::DeprecationWarning`).

### Function signatures

Put each parameter on its own line, with a trailing comma (which stops `ruff format`
from joining them back onto one line):

```python
async def test_dhw_set_off(
    dhw: HotWater,
) -> None:
```

- **Tests** (`tests/`): obligatory for any new or changed test, even if it has only one
  parameter (e.g. a fixture). Existing tests will be converted in due course.
- **Library code** (`src/`): recommended, except for a method whose only parameter is
  `self` (e.g. `def id(self) -> str:`), which stays on one line. Existing code will not
  be converted.

`ruff` accepts either layout, so this is not enforced by the linter.

### Logging vs printing

- **Library code** (`_evohome`, `evohomeasync`, `evohomeasync2`): use `_LOGGER`,
  never `print()`. The `T201` ruff rule enforces this.
- **CLI code** (`cli/evohome_cli/client.py`): `print()` is permitted (suppressed
  via `per-file-ignores`). Do not extend this suppression to other files without
  good reason.

---

## Project structure

```text
src/
  _evohome/           # Shared internals (auth, comm tasks, exceptions, helpers, timezone)
  evohome_cli/        # CLI tool (excluded from coverage)
  evohomeasync/       # Legacy v1 API client (backward compat)
  evohomeasync2/      # Primary v2 API client — most work happens here
tests/
  public/             # The library's public API, as a consumer uses it (public names only)
  internal/           # The library's internals, and their own logic (any names)
  restful/            # The vendor's RESTful APIs: each URL, request & response, mocked on the wire
    v1/, v2/          # ...each with vendor.py: its endpoints, conventions & recordings
  client/             # The commands of the CLI (with the same fake vendor as public & internal)
  vendor/             # Replays the restful requests against the vendor's servers
  fixtures_v1/, fixtures_v2/  # The vendor's JSON of many systems, for public & internal
```

`public` and `internal` share a fake vendor (`tests/fakes.py`), which answers the
library's GETs from a folder of fixtures; `restful` mocks the socket instead. Place a
test by what it touches:

- if the code under test runs inside `Auth.request` or below (i.e. it is on the wire),
  the test belongs in `restful`
- else, if the test uses any private name (e.g. `_evohome`, `_get_status`), it belongs
  in `internal` (`tests/public/test_public_names.py` checks that `public` uses none)
- else, in `public`: a change to it is a change to the public API

`vendor` is skipped unless `_DBG_USE_REAL_AIOHTTP` (in `tests/const.py`) is set and
the credentials are in `TEST_USERNAME` / `TEST_PASSWORD`; its PUTs change the system
under test (see `tests/vendor/conftest.py`).

Tests run sequentially, unless you ask for them to be run in parallel, e.g.
`pytest -n 4`. If so, one worker runs all of `vendor` (see `tests/conftest.py`), as
those tests must never run in parallel: they change a real system.

The **library** (`_evohome`, `evohomeasync`, `evohomeasync2`) is the published
deliverable. The CLI is a developer convenience and is explicitly excluded from
code coverage.

### The shared `_evohome` layer

`_evohome` is private: it holds the code that `evohomeasync` and `evohomeasync2`
share, and each package re-exports the public parts (e.g.
`evohomeasync2.AuthenticationFailedError` _is_ `_evohome.exceptions.AuthenticationFailedError`).

- **What both packages share can't belong to either.** A class defined in `_evohome`
  reports `_evohome` as its `__module__` (e.g. on the last line of a traceback),
  whichever package used it. That is expected — do not duplicate or subclass shared
  classes per package just to change it.
- **If `_evohome` needs package-specific behaviour, have the package pass it in**, as is
  already done for loggers (the `logger=` argument of the `_evohome` base classes),
  rather than subclassing in each package and translating what `_evohome` produces.
- **For exceptions, the contract is what callers can catch:** `except evohomeasync2.X`
  must work — and re-exporting the shared class already guarantees that.

---

## Branch model

```text
feat/my-change  →  dev  →  main  →  tag  →  PyPI
```

- **Branch off `dev`, and target `dev`** with your PR. Do not target `main`: it is the release
  boundary, and only the maintainer merges `dev` → `main`.
- Both branches are protected. All changes arrive via PR — nobody pushes directly — and
  `lint-ok`, `test-ok` and `type-ok` must be green before a PR can merge. These are stable
  sentinel checks; the per-version matrix jobs (`test (3.13.x)` &c.) are not required individually.
- Feature PRs are **squash-merged**, so a messy branch history is fine — write the PR title as you
  want it to read in the release notes.
- Keep your branch up to date with `dev`; a rebase may be needed before merging.
- Home Assistant integration tests do **not** run on `dev` PRs (they are path-filtered and only
  run against `main`), so a green `dev` PR does not by itself prove HA compatibility.

The release procedure, PR labels and the merge strategy for `dev` → `main` are documented
separately in [`.github/RELEASING.md`](.github/RELEASING.md).

---

## Commit and PR hygiene

- Keep PRs focused — one logical change per PR.
- Use [conventional commits](https://www.conventionalcommits.org/) if possible.
- Include or update tests for any behavioural change.
- Do not commit generated files, IDE configuration, or `__pycache__/`.
- Do not add top-level documentation dumps (e.g., 500-line `AGENTS.md`,
  `Architecture.md`). Keep docs proportional to the change.

---

## For AI coding agents

If you are an AI tool generating code for this project, pay particular attention
to the following — these are the most common mistakes:

1. **Do not disable lint/type rules.** Fix the code instead.
2. **Use `dt.now(tz=UTC)`**, never bare `datetime.now()`.
3. **Use `aiofiles.open()`** in async functions, not `open()`.
4. **Catch specific exceptions**, not `Exception`.
5. **Do not add `sys.exit()`** outside of `cli/client.py:main()`.
6. **Do not create sprawling documentation files.** A clear docstring and a
   concise PR description are preferred.
7. **Run the full check suite** (`ruff check .`, `mypy`, `ty check`, `pytest`)
   and verify it passes with zero new warnings before declaring the work complete.
8. **Do not modify `pyproject.toml`** unless the change is to project metadata
   (description, URLs, classifiers). Lint/type/test config changes require
   explicit maintainer approval.
9. **Put each parameter of a new test on its own line** (see
   [Function signatures](#function-signatures)); `ruff` does not enforce this.
