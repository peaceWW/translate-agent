from fastapi import HTTPException, Request

from app.system.auth.dependencies import current_user
from app.system.auth.provider import ownership_enforced
from app.system.db.database import engine
from app.translation.services.user_documents import UserDocumentsRepository


def require_owner(user_id, doc_id):
    if UserDocumentsRepository(engine).owner(doc_id) != user_id:
        raise HTTPException(404, '文档不存在')


def document_access(request: Request):
    user = current_user(request)
    if not ownership_enforced():
        return user
    doc_id = request.path_params.get('doc_id')
    if doc_id:
        require_owner(user['id'], doc_id)
    return user
