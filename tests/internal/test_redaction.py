"""Test the redaction of the vendor's JSON, as it is logged."""

from __future__ import annotations

from _evohome.helpers import redact_secrets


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
