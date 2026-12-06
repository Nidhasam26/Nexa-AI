"""JWT access token signing/verification and opaque refresh-token hashing."""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import jwt
from jwt import InvalidTokenError

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import AuthenticationError, ConfigurationError
from nexa_ai.security.models import USER_ROLE_VALUES, UserRole

JWT_ALGORITHM = "HS256"


@dataclass(frozen=True, slots=True)
class AccessTokenClaims:
    """Verified claims extracted from a signed JWT access token."""

    user_id: uuid.UUID
    role: UserRole
    jti: str
    issued_at: datetime
    expires_at: datetime


def generate_opaque_token(num_bytes: int = 32) -> str:
    """Generate a cryptographically random URL-safe opaque token (default 256 bits)."""
    return secrets.token_urlsafe(num_bytes)


def hash_opaque_token(raw_token: str, *, signing_key: str) -> str:
    """Derive a deterministic 64-char hex HMAC-SHA256 digest for safe DB storage."""
    return hmac.new(
        signing_key.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class TokenService:
    """Instance-scoped JWT access-token signer/verifier and refresh-token hasher."""

    def __init__(
        self,
        *,
        signing_key: str,
        issuer: str = "nexa-ai",
        audience: str = "nexa-ai-api",
        access_token_ttl_seconds: int = 900,
        refresh_token_ttl_seconds: int = 604_800,
    ) -> None:
        if not signing_key or not signing_key.strip():
            raise ConfigurationError("TokenService requires a non-empty signing key.")
        self._signing_key = signing_key
        self._issuer = issuer
        self._audience = audience
        self._access_token_ttl_seconds = access_token_ttl_seconds
        self._refresh_token_ttl_seconds = refresh_token_ttl_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> "TokenService":
        """Build a ``TokenService`` from runtime settings without hardcoded defaults.

        In ``production`` and ``staging``, ``NEXA_SECRET_KEY`` is strictly required.
        In ``development`` and ``testing``, if ``NEXA_SECRET_KEY`` is omitted, a fresh
        cryptographically random per-instance key is generated in memory.
        """
        raw_secret = (
            settings.secret_key.get_secret_value().strip()
            if settings.secret_key is not None
            else ""
        )
        if not raw_secret:
            if settings.env in {"production", "staging"}:
                raise ConfigurationError(
                    f"NEXA_SECRET_KEY is required for token signing in '{settings.env}'."
                )
            raw_secret = secrets.token_urlsafe(48)

        return cls(
            signing_key=raw_secret,
            issuer=settings.auth_jwt_issuer,
            audience=settings.auth_jwt_audience,
            access_token_ttl_seconds=settings.auth_access_token_ttl_seconds,
            refresh_token_ttl_seconds=settings.auth_refresh_token_ttl_seconds,
        )

    @property
    def access_token_ttl_seconds(self) -> int:
        """Return configured JWT access-token TTL in seconds."""
        return self._access_token_ttl_seconds

    @property
    def refresh_token_ttl_seconds(self) -> int:
        """Return configured refresh-session TTL in seconds."""
        return self._refresh_token_ttl_seconds

    def create_access_token(
        self,
        *,
        user_id: uuid.UUID,
        role: UserRole,
        now: datetime | None = None,
        ttl_seconds: int | None = None,
    ) -> tuple[str, AccessTokenClaims]:
        """Sign and return a short-lived HS256 JWT access token with standard claims."""
        issued_at = now or datetime.now(tz=UTC)
        lifetime = self._access_token_ttl_seconds if ttl_seconds is None else ttl_seconds
        expires_at = issued_at + timedelta(seconds=lifetime)
        jti = str(uuid.uuid4())

        payload: dict[str, Any] = {
            "sub": str(user_id),
            "role": role,
            "type": "access",
            "jti": jti,
            "iss": self._issuer,
            "aud": self._audience,
            "iat": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
        }
        token = jwt.encode(payload, self._signing_key, algorithm=JWT_ALGORITHM)
        claims = AccessTokenClaims(
            user_id=user_id,
            role=role,
            jti=jti,
            issued_at=issued_at,
            expires_at=expires_at,
        )
        return token, claims

    def verify_access_token(self, raw_token: str) -> AccessTokenClaims:
        """Strictly validate signature, algorithm, iss, aud, exp, iat, and claims."""
        if not raw_token or not raw_token.strip():
            raise AuthenticationError("Invalid or expired access token.")

        try:
            decoded = jwt.decode(
                raw_token.strip(),
                self._signing_key,
                algorithms=[JWT_ALGORITHM],
                issuer=self._issuer,
                audience=self._audience,
                options={
                    "require": ["sub", "exp", "iat", "iss", "aud", "jti", "role", "type"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except InvalidTokenError as exc:
            raise AuthenticationError("Invalid or expired access token.") from exc

        if decoded.get("type") != "access":
            raise AuthenticationError("Invalid or expired access token.")

        raw_role = decoded.get("role")
        if raw_role not in USER_ROLE_VALUES:
            raise AuthenticationError("Invalid or expired access token.")

        raw_jti = decoded.get("jti")
        if not isinstance(raw_jti, str) or not raw_jti.strip():
            raise AuthenticationError("Invalid or expired access token.")

        try:
            user_id = uuid.UUID(str(decoded["sub"]))
            issued_at = datetime.fromtimestamp(int(decoded["iat"]), tz=UTC)
            expires_at = datetime.fromtimestamp(int(decoded["exp"]), tz=UTC)
        except (ValueError, TypeError, KeyError) as exc:
            raise AuthenticationError("Invalid or expired access token.") from exc

        return AccessTokenClaims(
            user_id=user_id,
            role=cast(UserRole, raw_role),
            jti=raw_jti,
            issued_at=issued_at,
            expires_at=expires_at,
        )

    def issue_refresh_token(self) -> tuple[str, str]:
        """Generate an opaque refresh token and its HMAC-SHA256 storage hash."""
        raw_token = generate_opaque_token(32)
        return raw_token, self.hash_refresh_token(raw_token)

    def hash_refresh_token(self, raw_token: str) -> str:
        """Hash a raw opaque refresh token for database lookup/storage."""
        return hash_opaque_token(raw_token, signing_key=self._signing_key)


__all__ = [
    "JWT_ALGORITHM",
    "AccessTokenClaims",
    "TokenService",
    "generate_opaque_token",
    "hash_opaque_token",
]
