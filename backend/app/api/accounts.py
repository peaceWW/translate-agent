import hashlib
import hmac
import re
import secrets
import time
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, delete, update
from sqlalchemy.exc import IntegrityError
from app.services.accounts import (engine, users, sessions, terms, attempts, current_user,
                                   password_hash, public_user)

router = APIRouter(prefix='/api/auth', tags=['accounts'])
glossary = APIRouter(prefix='/api/terminology', tags=['personal terminology'], dependencies=[Depends(current_user)])

class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(default='', max_length=80)

class Profile(BaseModel):
    display_name: str = Field(min_length=1, max_length=80)

class Term(BaseModel):
    term: str = Field(min_length=1, max_length=200)


def session_response(response, user, secure):
    token = secrets.token_urlsafe(32)
    with engine().begin() as db:
        db.execute(delete(sessions).where(sessions.c.expires < int(time.time())))
        db.execute(sessions.insert().values(token=hashlib.sha256(token.encode()).hexdigest(),
                   user_id=user['id'], expires=int(time.time())+43200))
    response.set_cookie('academic_session', token, httponly=True, secure=secure,
                        samesite='strict', max_age=43200, path='/')
    return public_user(user)

@router.post('/register')
def register(body: Credentials, response: Response, request: Request):
    name = body.username.strip().lower()
    if not re.fullmatch(r'[a-z0-9_.-]{3,64}', name):
        raise HTTPException(400, '用户名需为 3–64 位英文、数字或 _.-')
    row = dict(id=secrets.token_hex(16), username=name,
               display_name=body.display_name.strip() or name, password=password_hash(body.password))
    try:
        with engine().begin() as db:
            db.execute(users.insert().values(**row))
    except IntegrityError:
        raise HTTPException(409, '用户名已存在')
    return session_response(response, row, request.url.scheme == 'https')

@router.post('/login')
def login(body: Credentials, response: Response, request: Request):
    name = body.username.strip().lower()
    key = hashlib.sha256(((request.client.host if request.client else '')+':'+name).encode()).hexdigest()
    now = int(time.time())
    with engine().begin() as db:
        attempt = db.execute(select(attempts).where(attempts.c.key == key)).mappings().first()
        if attempt and attempt['until'] > now and attempt['count'] >= 10:
            raise HTTPException(429, '登录尝试过多，请 15 分钟后重试')
        row = db.execute(select(users).where(users.c.username == name)).mappings().first()
        encoded = row['password'] if row else '0'*32+':'+'0'*64
        valid = hmac.compare_digest(password_hash(body.password, encoded.split(':')[0]), encoded)
        if not row or not valid:
            count = attempt['count']+1 if attempt and attempt['until'] > now else 1
            db.execute(delete(attempts).where(attempts.c.key == key))
            db.execute(attempts.insert().values(key=key, count=count, until=now+900))
        else:
            db.execute(delete(attempts).where(attempts.c.key == key))
    if not row or not valid:
        raise HTTPException(401, '用户名或密码错误')
    return session_response(response, row, request.url.scheme == 'https')

@router.get('/me')
def me(user=Depends(current_user)):
    return user

@router.patch('/me')
def profile(body: Profile, user=Depends(current_user)):
    with engine().begin() as db:
        db.execute(update(users).where(users.c.id == user['id']).values(display_name=body.display_name.strip()))
    return {**user, 'display_name': body.display_name.strip()}

@router.post('/logout')
def logout(request: Request, response: Response):
    digest = hashlib.sha256(request.cookies.get('academic_session','').encode()).hexdigest()
    with engine().begin() as db:
        db.execute(delete(sessions).where(sessions.c.token == digest))
    response.delete_cookie('academic_session', path='/')
    return {'ok': True}

@glossary.get('')
def list_terms(user=Depends(current_user)):
    with engine().connect() as db:
        return [dict(r) for r in db.execute(select(terms.c.id,terms.c.term).where(terms.c.user_id==user['id'])).mappings()]

@glossary.post('')
def add_term(body: Term, user=Depends(current_user)):
    text = body.term.strip()
    if not text or '[[' in text or any(ord(c)<32 for c in text):
        raise HTTPException(400, '术语不能含占位符或控制字符')
    with engine().begin() as db:
        rows = list(db.execute(select(terms).where(terms.c.user_id==user['id'])).mappings())
        if len(rows)>=500: raise HTTPException(400, '最多保存 500 个术语')
        if any(r['term']==text for r in rows): raise HTTPException(409, '术语已存在')
        value = dict(id=secrets.token_hex(16), user_id=user['id'], term=text)
        db.execute(terms.insert().values(**value))
    return {'id':value['id'], 'term':text}

@glossary.delete('/{term_id}')
def remove_term(term_id: str, user=Depends(current_user)):
    with engine().begin() as db:
        count = db.execute(delete(terms).where(terms.c.id==term_id,terms.c.user_id==user['id'])).rowcount
    if not count: raise HTTPException(404, '术语不存在')
    return {'ok':True}

@glossary.put('/{term_id}')
def edit_term(term_id: str, body: Term, user=Depends(current_user)):
    text = body.term.strip()
    if not text or '[[' in text or any(ord(c)<32 for c in text):
        raise HTTPException(400, '术语不能含占位符或控制字符')
    with engine().begin() as db:
        row = db.execute(select(terms).where(terms.c.id==term_id,terms.c.user_id==user['id'])).first()
        if not row: raise HTTPException(404, '术语不存在')
        existing = db.execute(select(terms.c.term).where(terms.c.user_id==user['id'],terms.c.id!=term_id)).scalars()
        if text in existing: raise HTTPException(409, '术语已存在')
        db.execute(update(terms).where(terms.c.id==term_id,terms.c.user_id==user['id']).values(term=text))
    return {'id':term_id,'term':text}
