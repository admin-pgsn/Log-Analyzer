"""Password hashing (Argon2id, argon2-cffi defaults = RFC 9106 second recommendation) and policy."""
from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_ph = PasswordHasher()
# Verifying against this when the user does not exist keeps response times similar (no user enumeration).
_DUMMY = _ph.hash("timing-equaliser-not-a-real-password")
MIN_LENGTH, MAX_LENGTH = 12, 256


class PasswordPolicyError(ValueError):
    pass


def check_policy(password: str, username: str | None = None) -> None:
    if not isinstance(password, str) or not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise PasswordPolicyError(f"password must be {MIN_LENGTH}-{MAX_LENGTH} characters")
    if password.strip() != password:
        raise PasswordPolicyError("password must not start or end with whitespace")
    classes = sum((any(c.islower() for c in password), any(c.isupper() for c in password),
                   any(c.isdigit() for c in password), any(not c.isalnum() for c in password)))
    if classes < 3:
        raise PasswordPolicyError("password needs at least three of: lower case, upper case, digit, symbol")
    if username and username.lower() in password.lower():
        raise PasswordPolicyError("password must not contain the username")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    try:
        return _ph.verify(stored_hash or _DUMMY, password) and stored_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    return _ph.check_needs_rehash(stored_hash)
