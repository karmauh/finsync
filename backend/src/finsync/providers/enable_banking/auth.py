from datetime import datetime, timedelta

import jwt

from finsync.clock import NaiveMomentError

JWT_ISSUER = "enablebanking.com"
JWT_AUDIENCE = "api.enablebanking.com"
JWT_ALGORITHM = "RS256"
DEFAULT_JWT_LIFETIME = timedelta(hours=1)
MIN_JWT_LIFETIME = timedelta(seconds=1)
MAX_JWT_LIFETIME = timedelta(hours=24)


class InvalidJwtLifetimeError(ValueError):
    def __init__(self, lifetime: timedelta) -> None:
        super().__init__(
            f"JWT lifetime must be between 1 and 86400 seconds, got {lifetime.total_seconds():g}."
        )


def make_jwt(
    app_id: str,
    private_key_pem: bytes,
    now: datetime,
    lifetime: timedelta = DEFAULT_JWT_LIFETIME,
) -> str:
    if not MIN_JWT_LIFETIME <= lifetime <= MAX_JWT_LIFETIME:
        raise InvalidJwtLifetimeError(lifetime)
    if now.tzinfo is None:
        raise NaiveMomentError
    issued_at = int(now.timestamp())
    claims = {
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": issued_at,
        "exp": issued_at + int(lifetime.total_seconds()),
    }
    return jwt.encode(
        claims,
        private_key_pem,
        algorithm=JWT_ALGORITHM,
        headers={"kid": app_id, "typ": "JWT"},
    )
