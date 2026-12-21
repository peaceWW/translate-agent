import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.system.auth.dependencies import current_user
from app.system.db.database import engine
from app.translation.services.user_documents import UserDocumentsRepository

router = APIRouter(prefix='/api/terminology', tags=['personal terminology'], dependencies=[Depends(current_user)])


class Term(BaseModel):
    term: str = Field(min_length=1, max_length=200)


@router.get('')
def list_terms(user=Depends(current_user)):
    return UserDocumentsRepository(engine).list_terms(user['id'])


def save_term(body, user, term_id, create=False):
    text = body.term.strip()
    if not text or '[[' in text or any(ord(c)<32 for c in text):
        raise HTTPException(400, '术语不能含占位符或控制字符')
    try:
        UserDocumentsRepository(engine).save_term(user['id'], term_id, text, create=create)
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {'id': term_id, 'term': text}


@router.post('')
def add_term(body: Term, user=Depends(current_user)):
    return save_term(body, user, secrets.token_hex(16), create=True)


@router.delete('/{term_id}')
def remove_term(term_id: str, user=Depends(current_user)):
    if not UserDocumentsRepository(engine).delete_term(user['id'], term_id):
        raise HTTPException(404, '术语不存在')
    return {'ok': True}


@router.put('/{term_id}')
def edit_term(term_id: str, body: Term, user=Depends(current_user)):
    return save_term(body, user, term_id)
