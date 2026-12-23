"""Browser OIDC endpoints; existing business APIs keep local ownership checks."""
import base64
import hashlib
import logging
import secrets
import time
from urllib.parse import urlencode
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse, HTMLResponse
from app.system.config import get_settings
from app.system.auth import accounts
from app.system.auth.oidc_repository import OIDCRepository, digest
from app.system.auth.oidc_client import configured, provider, logout_claims

router = APIRouter(prefix='/api/auth', tags=['single sign-on'])
logger = logging.getLogger(__name__)


def audit(operation, outcome, started, error='none', phase='authentication'):
    try:
        logger.info('event=identity schema_version=1 component=oidc operation_id=%s phase=%s outcome=%s error_code=%s duration_ms=%d',
            operation, phase, outcome, error, int((time.monotonic()-started)*1000))
    except Exception:
        pass  # Diagnostic sink failure cannot alter authentication results.


def return_path(value):
    from urllib.parse import urlsplit
    if not value or len(value)>512 or any(ord(c)<32 for c in value) or chr(92) in value or '%' in value:
        return '/translate'
    parsed = urlsplit(value)
    if '..' in parsed.path.split('/') or parsed.scheme or parsed.netloc or not value.startswith('/') or value.startswith('//'):
        return '/translate'
    if parsed.path not in ('/', '/translate','/history','/terms','/models') and not parsed.path.startswith('/translate/'):
        return '/translate'
    return value


def active():
    s = get_settings()
    if s.auth_mode != 'sso':
        raise HTTPException(404)
    try:
        configured(s)
    except ValueError:
        raise HTTPException(503, '统一登录尚未配置，请联系管理员') from None
    return s


def failure():
    return RedirectResponse('/?auth_error=1', status_code=303)


@router.get('/config')
def config():
    """Startup bootstrap for the SPA: login mode and whether OSS upload is offered."""
    s = get_settings()
    oss_enabled = s.storage_backend == 's3' or s.upload_translated_to_oss
    return {'mode': s.auth_mode, 'login_url': '/api/auth/oidc/login', 'oss_enabled': oss_enabled}


@router.get('/oidc/login')
async def login(request: Request, returnTo: str = '/translate'):
    s = active()
    started = time.monotonic()
    operation = secrets.token_hex(12)
    try:
        _, metadata = await provider(s)
        state, browser, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(4))
        OIDCRepository(accounts.engine).transaction(state, browser, nonce, verifier, return_path(returnTo))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        url = metadata['authorization_endpoint']+'?'+urlencode({
            'response_type':'code','client_id':s.oidc_client_id,'redirect_uri':configured(s)+'/api/auth/oidc/callback',
            'scope':'openid profile','state':state,'nonce':nonce,'code_challenge':challenge,
            'code_challenge_method':'S256','ui_locales':'zh-Hans'})
        response = RedirectResponse(url)
        # Separate transaction cookies permit concurrent authentication tabs.
        response.set_cookie('academic_oidc_'+digest(state)[:16], browser, max_age=300,
            httponly=True, secure=True, samesite='lax', path='/api/auth/oidc/callback')
        audit(operation, 'started', started)
        return response
    except Exception:
        audit(operation, 'failure', started, 'provider_unavailable')
        raise HTTPException(503, '统一登录暂时不可用，请稍后重试') from None


@router.get('/oidc/callback')
async def callback(request: Request):
    s = active()
    started = time.monotonic()
    operation = secrets.token_hex(12)
    state = request.query_params.get('state', '')
    cookie = 'academic_oidc_'+digest(state)[:16]
    response = failure()
    try:
        if not 20 <= len(state) <= 128:
            raise ValueError('Invalid state')
        repo = OIDCRepository(accounts.engine)
        txn = repo.consume(state, request.cookies.get(cookie, ''))
        if not txn or request.query_params.get('error') or not request.query_params.get('code'):
            raise ValueError('Invalid transaction')
        client, _ = await provider(s)
        token = await client.fetch_access_token(code=request.query_params['code'],
            redirect_uri=configured(s)+'/api/auth/oidc/callback', code_verifier=txn['verifier'])
        claims = await client.parse_id_token(token, nonce=txn['nonce'],
            claims_options={'iss':{'essential':True,'value':s.oidc_issuer_uri}}, leeway=30)
        if (not claims or claims.get('nonce') != txn['nonce'] or not isinstance(claims.get('sub'),str)
            or not 0 < len(claims['sub']) <= 255 or claims['exp'] <= time.time()
            or (claims.get('sid') and (not isinstance(claims['sid'],str) or len(claims['sid'])>255))):
            raise ValueError('Invalid identity')
        value, _, expires = repo.login(s.oidc_issuer_uri, claims, s.oidc_session_seconds)
        # Rotate, so a prior local/SSO cookie cannot survive account switching.
        repo.remove(digest(request.cookies.get('academic_session','')))
        response = RedirectResponse(configured(s)+return_path(txn['return_to']), status_code=303)
        response.set_cookie('academic_session', value, max_age=max(1,expires-int(time.time())),
            httponly=True, secure=True, samesite='strict', path='/')
        audit(operation, 'success', started)
    except Exception:
        audit(operation, 'failure', started, 'callback_rejected')
    response.delete_cookie(cookie, path='/api/auth/oidc/callback', secure=True, httponly=True, samesite='lax')
    return response


@router.post('/oidc/backchannel-logout')
async def backchannel(request: Request):
    s = active()
    started = time.monotonic()
    operation = secrets.token_hex(12)
    try:
        body = await request.body()
        if len(body) > 20000:
            raise ValueError('Oversized logout')
        from urllib.parse import parse_qs
        encoded = parse_qs(body.decode('ascii')).get('logout_token', [''])[0]
        client, _ = await provider(s)
        claims = await logout_claims(client, s, encoded)
        if not OIDCRepository(accounts.engine).logout(s.oidc_issuer_uri, claims):
            raise ValueError('Replayed logout')
        audit(operation, 'success', started)
        return {}
    except Exception:
        audit(operation, 'failure', started, 'logout_rejected')
        raise HTTPException(400, '无效的注销通知') from None


def logout_cookie(state):
    return 'academic_logout_'+digest(state)[:16]


async def begin_logout(request, response, settings):
    from app.system.config import portal_login_url
    started, operation = time.monotonic(), secrets.token_hex(12)
    repo = OIDCRepository(accounts.engine)
    repo.remove(digest(request.cookies.get('academic_session', '')))
    response.delete_cookie('academic_session', path='/')
    audit(operation, 'success', started, phase='logout.local_revoked')
    try:
        portal_login_url(settings)
        _, metadata = await provider(settings)
        state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        repo.logout_transaction(state, browser, operation)
        response.set_cookie(logout_cookie(state), browser, max_age=300, httponly=True,
            secure=True, samesite='lax', path='/api/auth/oidc/logged-out')
        url = metadata['end_session_endpoint']+'?'+urlencode({
            'client_id':settings.oidc_client_id, 'state':state,
            'post_logout_redirect_uri':configured(settings)+'/api/auth/oidc/logged-out'})
        audit(operation, 'started', started, phase='logout.provider')
        return {'ok':True, 'logout_url':url}
    except Exception:
        audit(operation, 'failure', started, 'provider_or_logout_unavailable', phase='logout.provider')
        return {'ok':True, 'logout_url':'/api/auth/oidc/logged-out'}


@router.post('/oidc/logout/retry')
async def retry_logout(request: Request, response: Response):
    s = active()
    result = await begin_logout(request, response, s)
    response.status_code = 303
    response.headers['location'] = result['logout_url']
    return response


@router.get('/oidc/logged-out')
def logged_out(request: Request):
    from app.system.config import portal_login_url
    started, operation = time.monotonic(), secrets.token_hex(12)
    state = request.query_params.get('state', '')
    response = None
    try:
        s = active()
        target = portal_login_url(s)
        if not 20 <= len(state) <= 128:
            raise ValueError('Missing state')
        txn = OIDCRepository(accounts.engine).consume_logout(state, request.cookies.get(logout_cookie(state), ''))
        if not txn:
            raise ValueError('Invalid logout transaction')
        operation = txn['operation_id']
        if request.query_params.get('error'):
            raise ValueError('Provider rejected logout')
        response = RedirectResponse(target, status_code=303)
        audit(operation, 'success', started, phase='logout.callback')
    except Exception:
        audit(operation, 'failure', started, 'logout_callback_rejected', phase='logout.callback')
        from app.system.auth.logout_page import logout_page
        response = HTMLResponse(logout_page(get_settings()), status_code=400)
    if 20 <= len(state) <= 128:
        response.delete_cookie(logout_cookie(state), path='/api/auth/oidc/logged-out',
            secure=True, httponly=True, samesite='lax')
    response.headers['Cache-Control'] = 'no-store, private'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response
