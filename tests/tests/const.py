"""Constants for the offline tests."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Final

from _evohome.const import HINT_BAD_CREDS, HINT_CHECK_NETWORK

TEST_DIR = Path(__file__).resolve().parent
FIXTURES_DIR = TEST_DIR / "fixtures"


# the vendor's response to a successful PUT: the id of its comm task
PUT_RESPONSE_V2: Final = {"id": "1234567890"}


LOG_90 = ("evohome_cli.auth", logging.DEBUG, HINT_BAD_CREDS)
LOG_99 = ("evohome_cli.auth", logging.DEBUG, HINT_CHECK_NETWORK)
