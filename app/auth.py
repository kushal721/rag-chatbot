"""Admin authentication (FR-24): password check, signed expiring tokens, login throttle.

Tokens are `<payload>.<signature>`, both base64url: the payload is JSON with the issue and
expiry times (Unix seconds), the signature HMAC-SHA256 over the payload with
ADMIN_TOKEN_SECRET. Only the standard library; no JWT dependency. Rotating the secret signs
every admin out.

Failed logins are counted per client in memory (docs/answer-pipeline.md section 10): there is
one Render instance, so a restart resets the counts.

Everything here is pure or takes the clock as an argument, so it is tested without waiting.
"""

import base64
import binascii
import hashlib
import hmac
import json
import math
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

TOKEN_VERSION = 1


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: str, secret: str) -> str:
    digest = hmac.new(secret.encode(), payload.encode("ascii"), hashlib.sha256).digest()
    return _b64encode(digest)


def _timestamp(moment: datetime) -> int:
    if moment.tzinfo is None:
        raise ValueError("naive datetime; use timezone-aware times (AGENTS.md rule 11)")
    return int(moment.timestamp())


def password_matches(given: str, expected: str) -> bool:
    """Constant-time comparison (of digests, so the length doesn't leak either)."""
    a = hashlib.sha256(given.encode()).digest()
    b = hashlib.sha256(expected.encode()).digest()
    return hmac.compare_digest(a, b)


@dataclass(frozen=True)
class IssuedToken:
    token: str
    expires_at: datetime


def issue_token(secret: str, now: datetime, hours: int) -> IssuedToken:
    if not secret:
        raise ValueError("empty token secret")
    expires = now + timedelta(hours=hours)
    claims = {
        "v": TOKEN_VERSION,
        "sub": "admin",
        "iat": _timestamp(now),
        "exp": _timestamp(expires),
    }
    payload = _b64encode(json.dumps(claims, separators=(",", ":")).encode())
    return IssuedToken(f"{payload}.{_sign(payload, secret)}", expires)


def verify_token(token: str, secret: str, now: datetime) -> bool:
    """True for a token signed with `secret` that hasn't expired. Never raises."""
    if not secret or token.count(".") != 1:
        return False
    payload, signature = token.split(".")
    if not hmac.compare_digest(signature.encode(), _sign(payload, secret).encode()):
        return False
    try:
        claims = json.loads(_b64decode(payload))
    except (binascii.Error, ValueError):
        return False
    if not isinstance(claims, dict) or claims.get("v") != TOKEN_VERSION:
        return False
    expires = claims.get("exp")
    if not isinstance(expires, int) or isinstance(expires, bool):
        return False
    return _timestamp(now) < expires


class LoginThrottle:
    """At most `max_attempts` failed logins per client in a sliding `window`.

    `retry_after` is checked before the password, so the (max+1)th attempt is refused even
    with the right password. A successful login clears the client's failures.
    """

    def __init__(self, max_attempts: int, window: timedelta) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.max_attempts = max_attempts
        self.window = window
        self._failures: dict[str, deque[datetime]] = {}

    def _recent(self, key: str, now: datetime) -> deque[datetime]:
        failures = self._failures.get(key)
        if failures is None:
            return deque()
        while failures and failures[0] <= now - self.window:
            failures.popleft()
        if not failures:
            del self._failures[key]
        return failures

    def retry_after(self, key: str, now: datetime) -> int | None:
        """Seconds until the client may try again, or None if it may try now."""
        failures = self._recent(key, now)
        if len(failures) < self.max_attempts:
            return None
        # The oldest failure that keeps the count at the limit has to expire first.
        unlock = failures[-self.max_attempts] + self.window
        return max(1, math.ceil((unlock - now).total_seconds()))

    def record_failure(self, key: str, now: datetime) -> None:
        # Forget clients whose failures have all expired, so memory stays bounded.
        for other in [k for k, f in self._failures.items() if f[-1] <= now - self.window]:
            del self._failures[other]
        # Only the newest `max_attempts` failures matter.
        self._failures.setdefault(key, deque(maxlen=self.max_attempts)).append(now)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)

    def clients(self) -> int:
        """Clients with failures on record (for tests: memory is released)."""
        return len(self._failures)
