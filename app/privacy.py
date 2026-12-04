"""PII masking and client hashing (AGENTS.md rule 7, docs/answer-pipeline.md sections 3 and 10).

`mask()` runs before a question is embedded, sent to the LLM or stored. It errs towards
leaving numbers alone unless they clearly look like a phone number, because masking a price,
date or altitude would change what the customer asked.
"""

import hashlib
import hmac
import ipaddress
import re
from datetime import datetime, timedelta

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")

# A run of digits with phone-style separators (space, dash, dot, parentheses), optionally
# starting with "+". Commas, slashes and colons end a run, so "1,450", "06/03/2027" and
# "9:00-18:00" never become candidates.
_CANDIDATE = re.compile(r"(?<![\w+])\+?\(?\d[\d ().-]{5,}\d(?!\w)")
_DATE = re.compile(r"(?<!\d)(?:\d{4}[-.]\d{1,2}[-.]\d{1,2}|\d{1,2}[-.]\d{1,2}[-.]\d{4})(?!\d)")

# Digit counts: E.164 allows up to 15. Without a "+", require 9+ digits; that covers Nepali
# mobiles (10 digits, 97/98...), landlines with area code (01-4000000 = 9 digits) and
# 977 / 00977 prefixes, while short numbers (prices, years, altitudes) stay untouched.
_MIN_DIGITS_PLUS = 8
_MIN_DIGITS = 9
_MAX_DIGITS = 15


def _looks_like_phone(candidate: str) -> bool:
    if _DATE.search(candidate):
        return False
    digits = sum(c.isdigit() for c in candidate)
    minimum = _MIN_DIGITS_PLUS if candidate.startswith("+") else _MIN_DIGITS
    return minimum <= digits <= _MAX_DIGITS


def _replace_phone(match: re.Match[str]) -> str:
    return "[phone]" if _looks_like_phone(match.group(0)) else match.group(0)


def mask(text: str) -> str:
    """Replace email addresses with "[email]" and phone numbers with "[phone]"."""
    text = _EMAIL.sub("[email]", text)
    return _CANDIDATE.sub(_replace_phone, text)


def retention_cutoff(now: datetime, retention_days: int) -> datetime:
    """Questions logged before this are deleted (LOG_RETENTION_DAYS, NFR-4)."""
    if retention_days < 1:
        raise ValueError("LOG_RETENTION_DAYS must be at least 1")
    return now - timedelta(days=retention_days)


def client_hash(ip: str, secret: str) -> str:
    """HMAC-SHA256 of the client IP, first 16 hex chars; the raw IP is never stored.

    IPs are canonicalised first (IPv4-mapped IPv6 -> IPv4, IPv6 compressed lowercase) so one
    client gets one hash. Non-IP hosts (e.g. a test client) are hashed as given.
    """
    if not secret:
        raise ValueError("CLIENT_HASH_SECRET is required to hash client IPs")
    value = ip.strip()
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        value = str(address)
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()[:16]
