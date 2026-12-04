"""Admin tokens, password check and login throttle (app/auth.py)."""

import base64
import json
from datetime import timedelta

import pytest

from app.auth import LoginThrottle, issue_token, password_matches, verify_token
from tests.fakes import FixedClock

SECRET = "test-token-secret"
NOW = FixedClock().now()


def test_token_valid_until_it_expires() -> None:
    issued = issue_token(SECRET, NOW, hours=12)
    assert issued.expires_at == NOW + timedelta(hours=12)
    assert verify_token(issued.token, SECRET, NOW)
    assert verify_token(issued.token, SECRET, NOW + timedelta(hours=11, minutes=59))
    assert not verify_token(issued.token, SECRET, NOW + timedelta(hours=12))


def test_token_from_another_secret_is_rejected() -> None:
    issued = issue_token("other-secret", NOW, hours=12)
    assert not verify_token(issued.token, SECRET, NOW)
    assert not verify_token(issue_token(SECRET, NOW, 1).token, "", NOW)


def test_tampered_payload_is_rejected() -> None:
    payload, signature = issue_token(SECRET, NOW, hours=1).token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    claims["exp"] += 10 * 365 * 24 * 3600
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    assert not verify_token(f"{forged}.{signature}", SECRET, NOW)


@pytest.mark.parametrize(
    "token", ["", "abc", "a.b.c", ".", "not-base64!.sig", "e30.", "eyJ2IjoxfQ.x"]
)
def test_garbage_tokens_never_raise(token: str) -> None:
    assert not verify_token(token, SECRET, NOW)


def test_signed_payload_without_valid_claims_is_rejected() -> None:
    from app.auth import _b64encode, _sign

    for claims in ({"v": 1}, {"v": 2, "exp": 2**40}, {"v": 1, "exp": True}, [1]):
        payload = _b64encode(json.dumps(claims).encode())
        assert not verify_token(f"{payload}.{_sign(payload, SECRET)}", SECRET, NOW)
    payload = _b64encode(b"not json")
    assert not verify_token(f"{payload}.{_sign(payload, SECRET)}", SECRET, NOW)


def test_naive_time_and_empty_secret_are_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        issue_token(SECRET, NOW.replace(tzinfo=None), 1)
    with pytest.raises(ValueError, match="secret"):
        issue_token("", NOW, 1)


def test_password_matches() -> None:
    assert password_matches("correct horse", "correct horse")
    assert not password_matches("correct hors", "correct horse")
    assert not password_matches("", "correct horse")


# --- Throttle -------------------------------------------------------------------------------

WINDOW = timedelta(minutes=15)


def test_sixth_attempt_is_refused_with_retry_after() -> None:
    throttle = LoginThrottle(5, WINDOW)
    for i in range(5):
        assert throttle.retry_after("c1", NOW) is None
        throttle.record_failure("c1", NOW + timedelta(minutes=i))
    # Unlocks when the oldest of the five expires: 15 min after NOW, asked at NOW + 4 min.
    assert throttle.retry_after("c1", NOW + timedelta(minutes=4)) == 11 * 60
    assert throttle.retry_after("c2", NOW) is None  # other clients unaffected


def test_window_slides() -> None:
    throttle = LoginThrottle(2, WINDOW)
    throttle.record_failure("c1", NOW)
    throttle.record_failure("c1", NOW + timedelta(minutes=10))
    assert throttle.retry_after("c1", NOW + timedelta(minutes=14, seconds=59)) == 1
    assert throttle.retry_after("c1", NOW + WINDOW) is None  # the first one expired
    throttle.record_failure("c1", NOW + WINDOW)
    assert throttle.retry_after("c1", NOW + WINDOW) == 10 * 60


def test_success_clears_failures() -> None:
    throttle = LoginThrottle(2, WINDOW)
    throttle.record_failure("c1", NOW)
    throttle.reset("c1")
    throttle.record_failure("c1", NOW)
    assert throttle.retry_after("c1", NOW) is None


def test_memory_is_released() -> None:
    throttle = LoginThrottle(3, WINDOW)
    for i in range(100):
        throttle.record_failure(f"client-{i}", NOW)
    for _ in range(10):
        throttle.record_failure("busy", NOW + WINDOW)
    assert throttle.clients() == 1  # expired clients dropped
    assert throttle.retry_after("busy", NOW + WINDOW) is not None


def test_needs_at_least_one_attempt() -> None:
    with pytest.raises(ValueError):
        LoginThrottle(0, WINDOW)
