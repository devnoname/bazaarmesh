"""Cryptographic helpers for room keys, participant tokens, and browser sessions."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from .config import get_settings


def new_secret(length: int = 32) -> str:
    return secrets.token_urlsafe(length)


def hash_secret(secret: str) -> str:
    pepper = get_settings().secret_pepper.encode("utf-8")
    return hmac.new(pepper, secret.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_secret(secret: str, expected_hash: str | None) -> bool:
    if not expected_hash:
        return False
    return hmac.compare_digest(hash_secret(secret), expected_hash)


def bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()
