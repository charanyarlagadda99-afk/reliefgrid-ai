from __future__ import annotations

import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.dependencies import (
    DbSession,
    _origin_matches_allowlist,
    resolve_cookie_session,
    sign_session_id,
    verify_password,
)
from app.config import get_settings
from app.models import AuditRecord, AuthSession

router = APIRouter(prefix="/auth", tags=["authentication"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=256)


def _cookie_security_flags(request: Request) -> tuple[bool, str]:
    settings = get_settings()
    proto = request.headers.get("x-forwarded-proto", "").lower()
    host = (request.url.hostname or "").lower()
    is_https = request.url.scheme == "https" or proto == "https" or (
        settings.is_production and host not in {"127.0.0.1", "localhost"}
    )
    if is_https:
        return True, "none"
    return False, "lax"


@router.get("/session")
def get_auth_session(request: Request, db: DbSession) -> dict[str, Any]:
    settings = get_settings()
    sess = resolve_cookie_session(request, db)
    if sess is not None:
        return {
            "auth_required": settings.auth_enforced,
            "read_only_mode": settings.read_only_mode,
            "session_login_enabled": settings.has_session_auth,
            "authenticated": True,
            "username": sess.username,
            "role": sess.role,
            "csrf_token": sess.csrf_token,
            "expires_at": sess.expires_at.isoformat(),
        }
    return {
        "auth_required": settings.auth_enforced,
        "read_only_mode": settings.read_only_mode,
        "session_login_enabled": settings.has_session_auth,
        "authenticated": False,
        "username": None,
        "role": "viewer" if settings.auth_enforced else "eoc_operator",
        "csrf_token": None,
        "expires_at": None,
    }


@router.post("/login")
def login_operator_session(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: DbSession,
) -> dict[str, Any]:
    settings = get_settings()
    if settings.public_read_only:
        raise HTTPException(
            status_code=503,
            detail="Deployment is configured as public read-only; sign-in is disabled.",
        )
    if not settings.has_session_auth:
        raise HTTPException(
            status_code=503,
            detail="Browser session authentication is not configured (SESSION_SECRET or account credentials missing).",
        )

    origin_hdr = request.headers.get("origin") or request.headers.get("referer")
    if origin_hdr and not _origin_matches_allowlist(origin_hdr, settings.cors_origins):
        raise HTTPException(status_code=403, detail="Cross-origin login attempt rejected.")

    uname = body.username.strip().lower()
    matched_role: str | None = None
    canonical_username = uname

    if hmac.compare_digest(uname, settings.admin_username.strip().lower()) and verify_password(
        body.password, settings.admin_password, settings.admin_password_hash
    ):
        matched_role = "admin"
        canonical_username = settings.admin_username.strip()
    elif hmac.compare_digest(uname, settings.operator_username.strip().lower()) and verify_password(
        body.password, settings.operator_password, settings.operator_password_hash
    ):
        matched_role = "operator"
        canonical_username = settings.operator_username.strip()

    if matched_role is None:
        raise HTTPException(status_code=401, detail="Invalid username or passphrase.")

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=settings.session_ttl_seconds)
    session_id = secrets.token_urlsafe(24)
    csrf_token = secrets.token_urlsafe(24)

    sess = AuthSession(
        session_id=session_id,
        username=canonical_username,
        role=matched_role,
        csrf_token=csrf_token,
        created_at=now,
        expires_at=expires_at,
    )
    db.add(sess)
    db.add(
        AuditRecord(
            actor_type="user",
            actor_id=f"{matched_role}:{canonical_username}",
            action="auth_login",
            entity_type="auth_session",
            entity_id=None,
            previous_state={},
            new_state={"role": matched_role, "username": canonical_username},
            reason="Operator/Admin interactive session login",
        )
    )
    db.commit()

    secure_cookie, samesite_mode = _cookie_security_flags(request)
    signed_val = sign_session_id(session_id, settings.session_secret.strip())
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=signed_val,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=secure_cookie,
        samesite=samesite_mode,
        path="/",
    )
    return {
        "authenticated": True,
        "username": canonical_username,
        "role": matched_role,
        "csrf_token": csrf_token,
        "expires_at": expires_at.isoformat(),
    }


@router.post("/logout")
def logout_operator_session(
    request: Request,
    response: Response,
    db: DbSession,
) -> dict[str, Any]:
    settings = get_settings()
    sess = resolve_cookie_session(request, db)
    if sess is not None:
        x_csrf = request.headers.get("x-csrf-token", "")
        if not x_csrf or not hmac.compare_digest(x_csrf.strip(), sess.csrf_token):
            raise HTTPException(status_code=403, detail="Missing or invalid CSRF token on logout.")
        sess.revoked_at = datetime.now(timezone.utc)
        db.commit()

    secure_cookie, samesite_mode = _cookie_security_flags(request)
    response.delete_cookie(
        key=settings.auth_cookie_name,
        path="/",
        secure=secure_cookie,
        samesite=samesite_mode,
        httponly=True,
    )
    return {"authenticated": False, "status": "logged_out"}
