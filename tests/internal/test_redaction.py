"""Test the redaction of the vendor's JSON, as it is logged."""

from __future__ import annotations

import pytest

from _evohome.helpers import camel_to_snake, describe_secrets, redact_secrets
from evohomeasync import schemas as v1
from evohomeasync.auth import SZ_SESSION_ID_EXPIRES
from evohomeasync2.schemas import const as v2


def test_redact_secrets() -> None:
    """Test only the values of the sensitive keys are redacted, at any depth.

    What is left is of use in a bug report: the ids, the type of a value, the length of
    a string (and its spaces), and the first two characters of a name.
    """

    data = {
        "locationId": "2738909",
        "name": "My Home",
        "streetAddress": "1 Main Street",
        "city": "London",
        "username": "user@example.com",
        "postcode": 12345,
        "telephone": True,
        "gateways": [{"mac": "00D02DEE4E56", "crc": "1234", "isWiFi": False}],
        "zones": ({"zoneId": "3432521", "name": "Hall"}, "Heating"),
    }

    assert redact_secrets(data) == {
        "locationId": "2738909",
        "name": "My*****",  # incl. any spaces
        "streetAddress": "* **** ******",
        "city": "******",
        "username": "no-reply@redacted.xxx",
        "postcode": 0,
        "telephone": None,
        "gateways": [{"mac": "************", "crc": "****", "isWiFi": False}],
        "zones": ({"zoneId": "3432521", "name": "Ha**"}, "Heating"),
    }

    assert data["name"] == "My Home"  # a copy was redacted


def test_redact_secrets_credentials() -> None:
    """Test the credentials are redacted, but not the details of a vendor's error."""

    data = [
        {"access_token": "abc", "refresh_token": "def", "expires_in": 1799},
        {"sessionId": "ghi", "password": "jkl"},
        {"session_id": "ghi", "street_address": "1 Main"},  # as converted
        {"code": "ParameterIsMissing", "parameterName": "SystemMode"},
    ]

    assert redact_secrets(data) == [
        {"access_token": "***", "refresh_token": "***", "expires_in": 1799},
        {"sessionId": "***", "password": "***"},
        {"session_id": "***", "street_address": "* ****"},
        {"code": "ParameterIsMissing", "parameterName": "SystemMode"},
    ]


def test_redact_secrets_unexpected_types() -> None:
    """Test a sensitive key with a value of an unexpected type does not raise."""

    data: dict[str, object] = {
        "name": None,
        "city": {"a": "secret"},
        "mac": ["secret"],
        "crc": 1.5,
    }

    assert redact_secrets(data) == {
        "name": None,
        "city": "********",
        "mac": "********",
        "crc": "********",
    }


@pytest.mark.parametrize(
    "key",
    sorted(
        {
            v1.S1_CITY,
            v1.S1_FIRSTNAME,
            v1.S1_LASTNAME,
            v1.S1_LOCATION_OWNER_NAME,
            v1.S1_LOCATION_OWNER_USER_NAME,
            v1.S1_MAC_ID,
            v1.S1_NAME,
            v1.S1_PASSWORD,
            v1.S1_SECURITY_QUESTION_1,
            v1.S1_SECURITY_QUESTION_2,
            v1.S1_SECURITY_QUESTION_3,
            v1.S1_SESSION_ID,
            v1.S1_STREET_ADDRESS,
            v1.S1_TASK_MAC_ID,
            v1.S1_TELEPHONE,
            v1.S1_USERNAME,
            v1.S1_ZIPCODE,
            v2.OAUTH_ACCESS_TOKEN,
            v2.OAUTH_PASSWORD,
            v2.OAUTH_REFRESH_TOKEN,
            v2.OAUTH_USERNAME,
            v2.S2_CITY,
            v2.S2_CRC,
            v2.S2_FIRSTNAME,
            v2.S2_LASTNAME,
            v2.S2_MAC,
            v2.S2_NAME,
            v2.S2_POSTCODE,
            v2.S2_STREET_ADDRESS,
            v2.S2_USERNAME,
        }
    ),
)
def test_redact_secrets_vendor_keys(key: str) -> None:
    """Test the vendor's sensitive keys are redacted, in either case."""

    for key_ in (key, camel_to_snake(key)):
        assert redact_secrets({key_: "secret"})[key_] != "secret"


@pytest.mark.parametrize(
    "key", ["emailAddress", "mobilePhone", "id_token", "securityCode"]
)
def test_redact_secrets_unknown_keys(key: str) -> None:
    """Test a key that is not known, but is likely to be sensitive, is redacted."""

    assert redact_secrets({key: "secret"}) == {key: "******"}


@pytest.mark.parametrize(
    "key",
    [
        SZ_SESSION_ID_EXPIRES,  # in the allowlist
        v2.OAUTH_TOKEN_TYPE,  # in the allowlist
        v2.S2_CODE,
        v2.S2_DISPLAY_NAME,  # in the allowlist
        v2.S2_LOCATION_ID,
        v2.S2_PARAMETER_NAME,  # in the allowlist
        v2.S2_USER_ID,
    ],
)
def test_redact_secrets_other_keys(key: str) -> None:
    """Test a key that is not sensitive is not redacted, in either case."""

    for key_ in (key, camel_to_snake(key)):
        assert redact_secrets({key_: "value"}) == {key_: "value"}


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (
            {
                "access_token": "secret",
                "token_type": "bearer",
                "expires_in": "1799",
                "refresh_token": None,
            },
            (
                "{'access_token': <str>, 'token_type': 'bearer', 'expires_in': '1799', "
                "'refresh_token': None}"
            ),
        ),
        (
            {"access_token": "", "refresh_token": 123, "password": {"a": "secret"}},
            "{'access_token': <str: empty>, 'refresh_token': <int>, 'password': <dict>}",
        ),
        (
            {"userInfo": {"userID": 1, "username": "secret"}, "ids": [1, {"mac": "x"}]},
            "{'userInfo': {'userID': 1, 'username': <str>}, 'ids': [1, {'mac': <str>}]}",
        ),
        ("secret", "<str>"),
        ([], "[]"),
    ],
    ids=["token", "types", "nested", "str", "list"],
)
def test_describe_secrets(data: object, expected: str) -> None:
    """Test only the types of any secrets are shown, and the other values as is."""

    assert describe_secrets(data) == expected
