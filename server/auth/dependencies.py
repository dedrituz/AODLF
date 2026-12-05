"""
FastAPI authentication and hierarchical RBAC dependencies.
"""

from typing import Any, Dict, Optional
from fastapi import Depends, Header, HTTPException, Request, status
import jwt

from server.auth.security import decode_access_token
from server.config.settings import ACCESS_LEVEL_ADMIN, ACCESS_LEVEL_ROOT


def get_db_from_request(request: Request):
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise RuntimeError("Database is not initialized on FastAPI app.state.")
    return db


def _extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header format.",
        )
    return parts[1].strip()


async def get_current_user(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    """Validates Bearer JWT, rejects Level 0 web access, and enforces immediate suspension lockouts."""
    token = _extract_bearer_token(authorization)
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
        )

    db = get_db_from_request(request)
    user = db.get_user_by_id(payload.get("sub", ""))
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account not found.",
        )

    if int(user["access_level"]) == ACCESS_LEVEL_ROOT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ROOT_WEB_DISABLED",
                "detail": "Level 0 Root accounts cannot access the web interface. Use server/root_ctl.py.",
            },
        )

    if user["status"] == "suspended":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ACCOUNT_SUSPENDED",
                "detail": "Your account has been suspended.",
                "reason": user.get("suspended_reason") or "Suspended by an administrator.",
                "suspended_at": user.get("suspended_at"),
            },
        )

    is_token_mismatch = int(user["token_version"]) != int(payload.get("tv", -1))
    if user["status"] in ("suspended", "deleted") or (is_token_mismatch and user["status"] != "pending"):
        raise HTTPException(
            status_code=403 if user["status"] == "suspended" else 401,
            detail={
                "code": "ACCOUNT_SUSPENDED" if user["status"] == "suspended" else "INVALID_SESSION",
                "detail": f"Your account is {user['status'].replace('_', ' ')}.",
                "reason": user.get("suspended_reason") or None,
                "suspended_at": user.get("suspended_at"),
            } if user["status"] != "pending" else {"code": "INVALID_SESSION", "detail": "Token mismatch."},
        )


    return user


async def require_admin(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """Requires Level 1 Admin privileges."""
    if int(user["access_level"]) != ACCESS_LEVEL_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required.",
        )
    return user


def assert_can_manage_target(actor_level: int, target_level: int) -> None:
    """Ensures actor holds strictly higher authority (lower numeric access_level) than target."""
    if int(actor_level) >= int(target_level):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient privileges to modify an account of equal or higher access level.",
        )
