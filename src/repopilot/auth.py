"""Password hashing, input validation and signed bearer tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from typing import Any

PBKDF2_ITERATIONS = 210_000
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


class TokenError(ValueError):
    """Raised when a bearer token is malformed, forged or expired."""


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def validate_email(email: str) -> str:
    normalized = normalize_email(email)
    if len(normalized) > 254 or not _EMAIL_RE.match(normalized):
        raise ValueError("Enter a valid email address")
    return normalized


def validate_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long")
    if len(password) > 256:
        raise ValueError("Password must be at most 256 characters long")
    if not password.strip():
        raise ValueError("Password cannot be blank")
    return password


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        expected = bytes.fromhex(digest_hex)
        salt = bytes.fromhex(salt_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_access_token(user_id: int, email: str, *, secret: str, ttl_seconds: int) -> str:
    now = int(time.time())
    payload = {"sub": int(user_id), "email": email, "iat": now, "exp": now + int(ttl_seconds)}
    encoded = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_b64encode(signature)}"


def decode_access_token(token: str, *, secret: str) -> dict[str, Any]:
    try:
        encoded, signature_b64 = token.split(".", 1)
        expected = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        actual = _b64decode(signature_b64)
        if not hmac.compare_digest(expected, actual):
            raise TokenError("Invalid token signature")
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
    except TokenError:
        raise
    except Exception as exc:  # malformed base64 / JSON
        raise TokenError("Malformed bearer token") from exc
    if not isinstance(payload, dict):
        raise TokenError("Malformed bearer token")
    exp = payload.get("exp")
    sub = payload.get("sub")
    if not isinstance(exp, (int, float)) or int(exp) < int(time.time()):
        raise TokenError("Token has expired")
    if not isinstance(sub, int) or isinstance(sub, bool):
        raise TokenError("Malformed bearer token")
    return payload
