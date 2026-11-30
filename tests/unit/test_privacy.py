"""PII masking and client hashing (app/privacy.py).

All phone numbers here are reserved for fiction (UK 020 7946 0xxx, US 555-01xx,
AU 02 5550 xxxx) or obviously fake (all zeros), per AGENTS.md rule 10.
"""

import pytest

from app.privacy import client_hash, mask

# --- Emails -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "email",
    [
        "hello@yetiridge.example",
        "first.last+treks@mail.example.com",
        "UPPER_case-1@sub.domain.example.org",
    ],
)
def test_masks_email(email: str) -> None:
    assert mask(f"Please email me at {email}, thanks") == "Please email me at [email], thanks"


# --- Phones -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "phone",
    [
        # Nepali mobiles
        "9800000000",
        "980-000-0000",
        "980 000 0000",
        "+977 9800000000",
        "+977-9800000001",
        "+9779700000002",
        "00977 9800000000",
        "977-9800000000",
        # Nepali landlines
        "01-4000000",
        "01 5000000",
        "061-500000",
        "014000000",
        # International
        "+1 (415) 555-0132",
        "+44 20 7946 0958",
        "+91 90000 00000",
        "+61 2 5550 0100",
        "+86 10 0000 0000",
        "(415) 555-0132",
        "415.555.0132",
    ],
)
def test_masks_phone(phone: str) -> None:
    assert mask(f"Call me on {phone} please") == "Call me on [phone] please"


def test_masks_phone_at_start_and_end() -> None:
    assert mask("9800000000") == "[phone]"
    assert mask("whatsapp +977 9800000000") == "whatsapp [phone]"


@pytest.mark.parametrize(
    "text",
    [
        "How much is the ABC trek? Is it USD 950 or $1,450?",
        "Departure on 2027-03-06 or 2027/03/20, maybe 06/03/2027?",
        "Everest Base Camp is 5,364 m (17,598 ft) high",
        "Is 4130m too high for a 65 year old?",
        "The permit costs NPR 3000 or Rs. 3,000",
        "14 days, 10 nights, group of 4, 2 seats left",
        "Office hours 9:00-18:00, Sunday-Friday",
        "Trek in 2027, maybe 2028",
        "Can I pay 50% deposit of 1450 USD?",
        "Room 101, day 7 of 14",
        "Departures 2027-03-06 2027-03-20",
    ],
)
def test_leaves_non_pii_alone(text: str) -> None:
    assert mask(text) == text


def test_masks_several_items() -> None:
    text = "I'm at +977 9800000000 or a@b.example; backup 01-4000000. Price for EBC?"
    assert mask(text) == "I'm at [phone] or [email]; backup [phone]. Price for EBC?"


def test_masking_is_idempotent() -> None:
    once = mask("mail a@b.example or call +44 20 7946 0958")
    assert mask(once) == once


def test_email_digits_not_masked_as_phone() -> None:
    assert mask("user9800000000@mail.example") == "[email]"


# --- Client hash --------------------------------------------------------------------------


def test_client_hash_is_stable_and_short() -> None:
    first = client_hash("203.0.113.7", "secret")
    assert first == client_hash("203.0.113.7", "secret")
    assert len(first) == 16
    assert all(c in "0123456789abcdef" for c in first)


def test_client_hash_hides_ip() -> None:
    assert "203" not in client_hash("203.0.113.7", "secret")


def test_client_hash_depends_on_secret_and_ip() -> None:
    assert client_hash("203.0.113.7", "secret") != client_hash("203.0.113.7", "other")
    assert client_hash("203.0.113.7", "secret") != client_hash("203.0.113.8", "secret")


def test_client_hash_normalises_ip_forms() -> None:
    v4 = client_hash("203.0.113.7", "s")
    assert client_hash("::ffff:203.0.113.7", "s") == v4
    assert client_hash(" 203.0.113.7 ", "s") == v4
    assert client_hash("2001:DB8::1", "s") == client_hash("2001:db8:0:0:0:0:0:1", "s")


def test_client_hash_accepts_non_ip_hosts() -> None:
    assert len(client_hash("testclient", "s")) == 16


def test_client_hash_requires_secret() -> None:
    with pytest.raises(ValueError, match="CLIENT_HASH_SECRET"):
        client_hash("203.0.113.7", "")
