"""Authentication, JWT security, RBAC, and notification utilities for AODLF Server."""

from server.auth.dependencies import (
    assert_can_manage_target,
    get_current_user,
    require_admin,
)
from server.auth.notifier import Notifier
from server.auth.security import (
    create_access_token,
    decode_access_token,
    dummy_verify,
    get_jwt_secret,
    hash_password,
    sanitize_user,
    verify_password,
)

__all__ = [
    "Notifier",
    "assert_can_manage_target",
    "create_access_token",
    "decode_access_token",
    "dummy_verify",
    "get_current_user",
    "get_jwt_secret",
    "hash_password",
    "require_admin",
    "sanitize_user",
    "verify_password",
]
