"""HTTP/session adapter; persistence and domain checks return ordinary data."""
import hashlib
from fastapi import HTTPException, Request
from app.services import accounts


def current_user(request: Request):
    if hasattr(request.state, 'user'):
        return request.state.user
    digest = hashlib.sha256(request.cookies.get('academic_session', '').encode()).hexdigest()
    from app.core.config import get_settings
    settings = get_settings()
    if settings.auth_mode == 'sso':
        from app.services.oidc_repository import OIDCRepository
        if not OIDCRepository(accounts.engine).valid_session(digest, settings.oidc_issuer_uri):
            raise HTTPException(401, '请先通过统一身份登录')
    row = accounts.repository().session_user(digest)
    if not row:
        raise HTTPException(401, '请先登录')
    request.state.user = accounts.public_user(row)
    return request.state.user


def require_owner(user_id, doc_id):
    if accounts.repository().owner(doc_id) != user_id:
        raise HTTPException(404, '文档不存在')


def document_access(request: Request):
    user = current_user(request)
    doc_id = request.path_params.get('doc_id')
    if doc_id:
        require_owner(user['id'], doc_id)
    return user


def require_admin(request: Request):
    user = current_user(request)
    if user.get('role') != 'admin':
        raise HTTPException(403, '需要管理员权限')
    return user
