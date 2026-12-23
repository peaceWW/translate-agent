"""Authentication providers selected by AUTH_MODE."""
from __future__ import annotations

import hashlib

from fastapi import HTTPException, Request

from app.system.registry import ProviderRegistry
from app.system.auth import accounts

AUTH_PROVIDERS = ProviderRegistry("认证")


class SessionAuthProvider:
    """Resolve the current user from the local academic_session cookie."""

    mode = "local"
    missing_session_detail = "请先登录"

    def session_digest(self, request: Request) -> str:
        return hashlib.sha256(request.cookies.get("academic_session", "").encode()).hexdigest()

    def resolve_user(self, request: Request):
        row = accounts.repository().session_user(self.session_digest(request))
        if not row:
            raise HTTPException(401, self.missing_session_detail)
        return accounts.public_user(row)


class SsoAuthProvider(SessionAuthProvider):
    """Require a valid Keycloak-backed session before accepting the local cookie."""

    mode = "sso"
    missing_session_detail = "请先通过统一身份登录"

    def resolve_user(self, request: Request):
        from app.system.config import get_settings
        settings = get_settings()
        from app.system.auth.oidc_repository import OIDCRepository

        if not OIDCRepository(accounts.engine).valid_session(
            self.session_digest(request), settings.oidc_issuer_uri
        ):
            raise HTTPException(401, self.missing_session_detail)
        return super().resolve_user(request)


class SingleUserAuthProvider:
    """Single-machine mode: no login, every request is the same local operator.

    Only ``local`` (standalone) profiles may select it; deployed profiles are
    rejected by app.serve.check_deployment. Document ownership is not enforced,
    so files left by earlier account-based runs stay readable.
    """

    mode = "none"
    enforces_ownership = False
    SINGLE_USER = {"id": "local", "username": "local", "display_name": "本机用户", "role": "admin"}

    def resolve_user(self, request: Request):
        return dict(self.SINGLE_USER)


def register_auth_provider(name: str, factory):
    return AUTH_PROVIDERS.register(name, factory)


def get_auth_provider(settings=None):
    if settings is None:
        from app.system.config import get_settings
        settings = get_settings()
    return AUTH_PROVIDERS.create(settings.auth_mode)


def ownership_enforced(settings=None):
    """Single-machine mode has one operator, so per-user document scoping is off."""
    return getattr(get_auth_provider(settings), "enforces_ownership", True)


register_auth_provider("local", SessionAuthProvider)
register_auth_provider("sso", SsoAuthProvider)
register_auth_provider("none", SingleUserAuthProvider)
