from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, Header, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.orchestrator import MultiAgentCoordinator
from app.config import get_settings
from app.db import get_db
from app.models import AuthSession, Incident
from app.services.google_services import GoogleSemanticMatcher, GoogleTranslationService

coordinator = MultiAgentCoordinator()
translation_service = GoogleTranslationService(gemini_gateway=coordinator.gateway)
semantic_matcher = GoogleSemanticMatcher()


def _extract_bearer(authorization: str) -> str:
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _utc_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def verify_password(plain: str, configured_plain: str, configured_hash: str) -> bool:
    """Verify plaintext password against constant-time plaintext env or PBKDF2-SHA256 hash."""
    candidate = plain or ""
    if configured_hash and configured_hash.strip():
        parts = configured_hash.strip().split("$")
        if len(parts) == 4 and parts[0] == "pbkdf2_sha256":
            try:
                iterations = int(parts[1])
                salt = parts[2].encode("utf-8")
                expected_hex = parts[3]
                derived = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt, iterations).hex()
                if hmac.compare_digest(derived, expected_hex):
                    return True
            except ValueError:
                pass
    if configured_plain and configured_plain.strip():
        return hmac.compare_digest(candidate, configured_plain.strip())
    return False


def sign_session_id(session_id: str, secret: str) -> str:
    sig = hmac.new(secret.encode("utf-8"), session_id.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"{session_id}.{sig}"


def verify_signed_session_cookie(cookie_value: str | None, secret: str) -> str | None:
    if not cookie_value or not secret or "." not in cookie_value:
        return None
    session_id, sig = cookie_value.rsplit(".", 1)
    if not session_id or not sig:
        return None
    expected_sig = hmac.new(secret.encode("utf-8"), session_id.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected_sig):
        return None
    return session_id


def resolve_cookie_session(request: Request, db: Session) -> AuthSession | None:
    settings = get_settings()
    if len(settings.session_secret.strip()) < 16:
        return None
    raw_cookie = request.cookies.get(settings.auth_cookie_name)
    session_id = verify_signed_session_cookie(raw_cookie, settings.session_secret.strip())
    if not session_id:
        return None
    sess = db.scalar(select(AuthSession).where(AuthSession.session_id == session_id))
    if not sess or sess.revoked_at is not None:
        return None
    if _utc_aware(sess.expires_at) <= datetime.now(timezone.utc):
        return None
    return sess


def _origin_matches_allowlist(origin_or_referer: str, allowed_origins: list[str]) -> bool:
    parsed = urlparse(origin_or_referer)
    if not parsed.scheme or not parsed.netloc:
        return False
    origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    allowed = {o.rstrip("/") for o in allowed_origins}
    return origin in allowed


def _verify_csrf_for_cookie_mutation(request: Request, sess: AuthSession, x_csrf_token: str) -> None:
    settings = get_settings()
    origin_hdr = request.headers.get("origin") or request.headers.get("referer")
    if origin_hdr and not _origin_matches_allowlist(origin_hdr, settings.cors_origins):
        raise HTTPException(status_code=403, detail="Cross-origin request rejected by CSRF origin policy.")
    if not x_csrf_token or not hmac.compare_digest(x_csrf_token.strip(), sess.csrf_token):
        raise HTTPException(status_code=403, detail="Missing or invalid CSRF token for cookie-authenticated request.")


def require_operator(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    authorization: Annotated[str, Header()] = "",
    x_operator_token: Annotated[str, Header(alias="X-Operator-Token")] = "",
    x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token")] = "",
) -> str:
    """Enforce role-based operator/admin auth and fail-closed production read-only mode."""
    settings = get_settings()
    if settings.read_only_mode:
        raise HTTPException(
            status_code=503,
            detail="Deployment is operating in safe read-only mode (authentication disabled or unconfigured).",
        )

    supplied = _extract_bearer(authorization) or x_operator_token.strip()
    if not settings.auth_enforced:
        if not supplied:
            sess = resolve_cookie_session(request, db)
            if sess is not None:
                return f"{sess.role}:{sess.username}"
        return "eoc_operator"

    # 1. Explicit non-cookie bearer / API token credentials
    if supplied:
        admin_tokens = [tok.strip() for tok in (settings.admin_api_token, settings.demo_reset_token) if tok and tok.strip()]
        op_tokens = [tok.strip() for tok in (settings.operator_api_token,) if tok and tok.strip()]
        if any(hmac.compare_digest(supplied, tok) for tok in admin_tokens):
            return "authenticated_admin"
        if any(hmac.compare_digest(supplied, tok) for tok in op_tokens):
            return "authenticated_operator"
        raise HTTPException(status_code=403, detail="Invalid operator credentials.")

    # 2. Signed HttpOnly session cookie + CSRF validation
    sess = resolve_cookie_session(request, db)
    if sess is not None:
        _verify_csrf_for_cookie_mutation(request, sess, x_csrf_token)
        if sess.role not in {"operator", "admin"}:
            raise HTTPException(status_code=403, detail="Insufficient role privileges.")
        return f"{sess.role}:{sess.username}"

    raise HTTPException(
        status_code=401,
        detail="Operator authentication required (sign in or provide Bearer/X-Operator-Token).",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_admin(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    x_demo_reset_token: Annotated[str, Header(alias="X-Demo-Reset-Token")] = "",
    authorization: Annotated[str, Header()] = "",
    x_operator_token: Annotated[str, Header(alias="X-Operator-Token")] = "",
    x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token")] = "",
) -> str:
    """Protect destructive administrative endpoints (/demo/reset) with admin-only authorization."""
    settings = get_settings()
    if settings.read_only_mode:
        raise HTTPException(
            status_code=503,
            detail="Deployment is operating in safe read-only mode; administrative mutations are disabled.",
        )

    supplied_admin = x_demo_reset_token.strip() or _extract_bearer(authorization) or x_operator_token.strip()

    if not settings.auth_enforced:
        sess = resolve_cookie_session(request, db)
        if sess is not None and sess.role == "admin":
            return f"admin:{sess.username}"
        return "eoc_admin"

    # 1. Explicit header token check
    if supplied_admin:
        valid_admin = [tok.strip() for tok in (settings.admin_api_token, settings.demo_reset_token) if tok and tok.strip()]
        if valid_admin and any(hmac.compare_digest(supplied_admin, tok) for tok in valid_admin):
            return "production_admin" if settings.is_production else "authenticated_admin"
        if settings.operator_api_token and hmac.compare_digest(supplied_admin, settings.operator_api_token.strip()):
            raise HTTPException(status_code=403, detail="Administrator role required for this operation.")
        raise HTTPException(status_code=403, detail="Invalid administrator credentials or X-Demo-Reset-Token.")

    # 2. Signed HttpOnly session cookie + admin role + CSRF validation
    sess = resolve_cookie_session(request, db)
    if sess is not None:
        _verify_csrf_for_cookie_mutation(request, sess, x_csrf_token)
        if sess.role != "admin":
            raise HTTPException(status_code=403, detail="Administrator role required for this operation.")
        return f"admin:{sess.username}"

    raise HTTPException(
        status_code=401,
        detail="Administrator authentication required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_incident_or_default(db: Session, incident_id: int | None = None) -> Incident:
    if incident_id is not None:
        inc = db.get(Incident, incident_id)
        if not inc:
            raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
        return inc
    inc = db.scalar(select(Incident).order_by(Incident.id.asc()))
    if not inc:
        raise HTTPException(status_code=404, detail="No incident exists; reset or create an incident first.")
    return inc


DbSession = Annotated[Session, Depends(get_db)]
OperatorIdentity = Annotated[str, Depends(require_operator)]
AdminIdentity = Annotated[str, Depends(require_admin)]
IncidentIdQuery = Annotated[int | None, Query()]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
