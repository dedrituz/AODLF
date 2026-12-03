"""
Password hashing (scrypt), JWT token creation/verification, and user sanitization.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
from pathlib import Path
import secrets
from typing import Any, Dict, Optional

import jwt

from server.config.settings import JWT_EXPIRE_HOURS, JWT_SECRET_PATH


_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password: str) -> str:
    """Hashes a plaintext password with a random 16-byte salt using scrypt."""
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters long.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifies a plaintext password against a stored scrypt hash in constant time."""
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    candidate = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=len(expected),
    )
    return hmac.compare_digest(candidate, expected)


def dummy_verify(password: str) -> None:
    """Performs a dummy scrypt computation to mitigate timing-based user enumeration."""
    hashlib.scrypt(
        (password or "dummy").encode("utf-8"),
        salt=b"aodlf_dummy_salt",
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )


def get_jwt_secret(secret_path: Optional[Path] = None) -> str:
    """Loads JWT signing secret from environment or persists a generated secret locally."""
    env_secret = os.getenv("AODLF_JWT_SECRET", "").strip()
    if env_secret:
        return env_secret

    path = secret_path or JWT_SECRET_PATH
    if path.exists():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text

    path.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_urlsafe(48)
    path.write_text(generated, encoding="utf-8")
    return generated


def create_access_token(
    user: Dict[str, Any],
    expires_hours: int = JWT_EXPIRE_HOURS,
    secret: Optional[str] = None,
) -> str:
    """Creates a signed HS256 JWT containing user identity, level, and token_version."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user["id"],
        "email": user["email"],
        "level": int(user["access_level"]),
        "tv": int(user["token_version"]),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=expires_hours)).timestamp()),
    }
    signing_key = secret or get_jwt_secret()
    return jwt.encode(payload, signing_key, algorithm="HS256")


def decode_access_token(token: str, secret: Optional[str] = None) -> Dict[str, Any]:
    """Decodes and validates an HS256 JWT."""
    signing_key = secret or get_jwt_secret()
    return jwt.decode(token, signing_key, algorithms=["HS256"])


def sanitize_user(
    user: Dict[str, Any],
    role_labels: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Removes sensitive credential fields from a user record for API responses."""
    cleaned = {k: v for k, v in user.items() if k != "password_hash"}
    if role_labels is not None:
        cleaned["role_label"] = role_labels.get(
            str(cleaned.get("access_level")),
            f"Level {cleaned.get('access_level')}",
        )
    return cleaned
