"""HTTP/session adapter; persistence and domain checks return ordinary data."""
from fastapi import HTTPException, Request
from app.system.auth.provider import get_auth_provider


def current_user(request: Request):
    if hasattr(request.state, 'user'):
        return request.state.user
    request.state.user = get_auth_provider().resolve_user(request)
    return request.state.user


def require_admin(request: Request):
    user = current_user(request)
    if user.get('role') != 'admin':
        raise HTTPException(403, '需要管理员权限')
    return user
