"""HTTP/session adapter; persistence and domain checks return ordinary data."""
import hashlib
from fastapi import HTTPException, Request
from app.services import accounts


def current_user(request: Request):
    if hasattr(request.state, 'user'):
        return request.state.user
    digest = hashlib.sha256(request.cookies.get('academic_session', '').encode()).hexdigest()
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
