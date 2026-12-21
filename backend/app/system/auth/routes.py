import hashlib
import hmac
import re
import secrets
import time
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from app.system.auth.accounts import password_hash, public_user
from app.system.db.database import engine
from app.system.auth.repository import AccountRepository
from app.system.auth.dependencies import current_user

router = APIRouter(prefix='/api/auth', tags=['accounts'])

class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(default='', max_length=80)

class Profile(BaseModel):
    display_name: str = Field(min_length=1, max_length=80)

def session_response(response, user, secure):
    token = secrets.token_urlsafe(32)
    AccountRepository(engine).create_session(hashlib.sha256(token.encode()).hexdigest(), user['id'])
    response.set_cookie('academic_session', token, httponly=True, secure=secure,
                        samesite='strict', max_age=43200, path='/')
    return public_user(user)

@router.post('/register')
def register(body: Credentials, response: Response, request: Request):
    from app.system.config import get_settings
    if get_settings().auth_mode != 'local':
        raise HTTPException(403, '请使用统一身份登录，本地账号通道已关闭')
    name = body.username.strip().lower()
    if not re.fullmatch(r'[a-z0-9_.-]{3,64}', name):
        raise HTTPException(400, '用户名需为 3–64 位英文、数字或 _.-')
    row = dict(id=secrets.token_hex(16), username=name,
               display_name=body.display_name.strip() or name, password=password_hash(body.password))
    try:
        AccountRepository(engine).create_user(row)
    except IntegrityError:
        raise HTTPException(409, '用户名已存在')
    return session_response(response, row, request.url.scheme == 'https')

@router.post('/login')
def login(body: Credentials, response: Response, request: Request):
    from app.system.config import get_settings
    if get_settings().auth_mode != 'local':
        raise HTTPException(403, '请使用统一身份登录，本地账号通道已关闭')
    name = body.username.strip().lower()
    key = hashlib.sha256(((request.client.host if request.client else '')+':'+name).encode()).hexdigest()
    now = int(time.time())
    repo = AccountRepository(engine)
    row, attempt = repo.login_candidate(name, key)
    if attempt and attempt['until'] > now and attempt['count'] >= 10:
        raise HTTPException(429, '登录尝试过多，请 15 分钟后重试')
    encoded = row['password'] if row else '0'*32+':'+'0'*64
    valid = hmac.compare_digest(password_hash(body.password, encoded.split(':')[0]), encoded)
    count = (attempt['count']+1 if attempt and attempt['until'] > now else 1) if not row or not valid else None
    repo.record_login(key, count)
    if not row or not valid:
        raise HTTPException(401, '用户名或密码错误')
    return session_response(response, row, request.url.scheme == 'https')

@router.get('/me')
def me(user=Depends(current_user)):
    return user

@router.patch('/me')
def profile(body: Profile, user=Depends(current_user)):
    AccountRepository(engine).profile(user['id'], body.display_name.strip())
    return {**user, 'display_name': body.display_name.strip()}

@router.post('/logout')
async def logout(request: Request, response: Response):
    digest = hashlib.sha256(request.cookies.get('academic_session','').encode()).hexdigest()
    AccountRepository(engine).delete_session(digest)
    response.delete_cookie('academic_session', path='/')
    from app.system.config import get_settings
    settings = get_settings()
    if settings.auth_mode == 'sso':
        from app.system.auth.oidc_routes import begin_logout
        return await begin_logout(request, response, settings)
    return {'ok': True}
