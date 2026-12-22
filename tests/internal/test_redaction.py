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
