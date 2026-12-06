"""Argon2id password policy validation, hashing, and constant-time verification."""

from argon2 import PasswordHasher as Argon2Hasher
from argon2 import Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from nexa_ai.core.exceptions import ValidationError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128


def validate_password_policy(raw_password: str) -> None:
    """Validate minimum and maximum password bounds without echoing the password."""
    if not raw_password or not raw_password.strip():
        raise ValidationError(
            "Password must not be empty.",
            details={"field": "password"},
        )
    if len(raw_password) < MIN_PASSWORD_LENGTH:
        raise ValidationError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.",
            details={"field": "password", "min_length": MIN_PASSWORD_LENGTH},
        )
    if len(raw_password) > MAX_PASSWORD_LENGTH:
        raise ValidationError(
            f"Password must not exceed {MAX_PASSWORD_LENGTH} characters.",
            details={"field": "password", "max_length": MAX_PASSWORD_LENGTH},
        )


class PasswordService:
    """Argon2id password hasher and verifier with dummy-hash timing mitigation."""

    def __init__(
        self,
        *,
        time_cost: int = 2,
        memory_cost: int = 65_536,
        parallelism: int = 2,
    ) -> None:
        self._hasher = Argon2Hasher(
            time_cost=time_cost,
            memory_cost=memory_cost,
            parallelism=parallelism,
            hash_len=32,
            salt_len=16,
            type=Type.ID,
        )
        # Precompute one dummy Argon2id hash per instance so unknown-email logins
        # still execute Argon2id verification work (reducing timing side channels).
        self._dummy_hash = self._hasher.hash("nexa-dummy-timing-mitigation-secret")

    def hash_password(self, raw_password: str) -> str:
        """Validate policy and return an Argon2id PHC hash string."""
        validate_password_policy(raw_password)
        return self._hasher.hash(raw_password)

    def verify_password(self, raw_password: str, password_hash: str) -> bool:
        """Verify ``raw_password`` against an Argon2id PHC ``password_hash``."""
        if not raw_password or not password_hash:
            return False
        try:
            return self._hasher.verify(password_hash, raw_password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def verify_dummy(self, raw_password: str) -> None:
        """Run Argon2id verification against a dummy hash to equalize login timing."""
        try:
            self._hasher.verify(self._dummy_hash, raw_password or "x")
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return

    def needs_rehash(self, password_hash: str) -> bool:
        """Return True if ``password_hash`` uses outdated Argon2 parameters."""
        return self._hasher.check_needs_rehash(password_hash)


__all__ = [
    "MAX_PASSWORD_LENGTH",
    "MIN_PASSWORD_LENGTH",
    "PasswordService",
    "validate_password_policy",
]
