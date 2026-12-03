from datetime import UTC, datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from finsync.clock import NaiveMomentError
from finsync.providers.enable_banking.auth import InvalidJwtLifetimeError, make_jwt

APP_ID = "a1b2c3d4-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
NOW_EPOCH = 1796119200


@pytest.fixture(scope="module")
def private_key() -> RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def private_key_pem(private_key: RSAPrivateKey) -> bytes:
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def decode_claims(token: str, private_key: RSAPrivateKey) -> dict[str, object]:
    claims: dict[str, object] = jwt.decode(
        token,
        private_key.public_key(),
        algorithms=["RS256"],
        audience="api.enablebanking.com",
        options={"verify_exp": False, "verify_iat": False},
    )
    return claims


def test_jwt_header_uses_rs256_and_application_id_as_key_id(private_key_pem: bytes) -> None:
    token = make_jwt(APP_ID, private_key_pem, NOW)

    assert jwt.get_unverified_header(token) == {"alg": "RS256", "typ": "JWT", "kid": APP_ID}


def test_jwt_claims_have_fixed_issuer_audience_and_one_hour_lifetime(
    private_key: RSAPrivateKey, private_key_pem: bytes
) -> None:
    token = make_jwt(APP_ID, private_key_pem, NOW)

    assert decode_claims(token, private_key) == {
        "iss": "enablebanking.com",
        "aud": "api.enablebanking.com",
        "iat": NOW_EPOCH,
        "exp": NOW_EPOCH + 3600,
    }


def test_jwt_signed_with_other_key_is_rejected_by_verification(private_key_pem: bytes) -> None:
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = make_jwt(APP_ID, private_key_pem, NOW)

    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(
            token,
            other_key.public_key(),
            algorithms=["RS256"],
            audience="api.enablebanking.com",
            options={"verify_exp": False, "verify_iat": False},
        )


@pytest.mark.parametrize(
    ("lifetime", "expected_exp"),
    [
        (timedelta(seconds=1), NOW_EPOCH + 1),
        (timedelta(hours=24), NOW_EPOCH + 86400),
    ],
    ids=["shortest", "longest"],
)
def test_jwt_expiry_follows_requested_lifetime(
    private_key: RSAPrivateKey, private_key_pem: bytes, lifetime: timedelta, expected_exp: int
) -> None:
    token = make_jwt(APP_ID, private_key_pem, NOW, lifetime)

    assert decode_claims(token, private_key)["exp"] == expected_exp


@pytest.mark.parametrize(
    ("lifetime", "message"),
    [
        (timedelta(0), r"^JWT lifetime must be between 1 and 86400 seconds, got 0\.$"),
        (timedelta(seconds=-1), r"^JWT lifetime must be between 1 and 86400 seconds, got -1\.$"),
        (
            timedelta(hours=24, seconds=1),
            r"^JWT lifetime must be between 1 and 86400 seconds, got 86401\.$",
        ),
    ],
    ids=["zero", "negative", "above-24h"],
)
def test_jwt_lifetime_outside_allowed_range_is_rejected(
    private_key_pem: bytes, lifetime: timedelta, message: str
) -> None:
    with pytest.raises(InvalidJwtLifetimeError, match=message):
        make_jwt(APP_ID, private_key_pem, NOW, lifetime)


def test_jwt_issue_time_is_independent_of_input_offset(
    private_key: RSAPrivateKey, private_key_pem: bytes
) -> None:
    moment = datetime(2026, 12, 1, 11, 0, 0, tzinfo=timezone(timedelta(hours=1)))

    token = make_jwt(APP_ID, private_key_pem, moment)

    assert decode_claims(token, private_key)["iat"] == NOW_EPOCH


def test_jwt_issue_time_drops_fractions_of_a_second(
    private_key: RSAPrivateKey, private_key_pem: bytes
) -> None:
    moment = datetime(2026, 12, 1, 10, 0, 0, 900000, tzinfo=UTC)

    token = make_jwt(APP_ID, private_key_pem, moment)

    assert decode_claims(token, private_key)["iat"] == NOW_EPOCH


def test_jwt_rejects_naive_issue_time(private_key_pem: bytes) -> None:
    with pytest.raises(NaiveMomentError, match=r"^Moment must be timezone-aware\.$"):
        make_jwt(APP_ID, private_key_pem, datetime(2026, 12, 1, 10, 0, 0))
