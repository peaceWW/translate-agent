import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from urllib.parse import urlsplit, parse_qs
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from app.main import app
from app.core.config import Settings
from app.services.database import metadata, users, owned, sessions
from app.services.schema_migrations import upgrade, versions
from app.services.oidc_repository import OIDCRepository, digest
from app.api.oidc import return_path, audit
from app.services.oidc_client import remote, logout_claims
from joserfc import jwt
from joserfc.jwk import RSAKey

class OIDCTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = create_engine('sqlite:///'+str(Path(self.tmp.name)/'auth.db'))
        upgrade(self.db, metadata)
        self.repo = OIDCRepository(lambda:self.db)
        self.settings = Settings(auth_mode='sso', oidc_issuer_uri='https://id.example/realms/company',
            oidc_client_id='translate',oidc_client_secret='test-secret',app_public_url='https://translate.example',
            portal_allowed_origin='https://portal.example',portal_login_url='https://portal.example/signin?reauth=1')
        self.patchers = [patch('app.services.accounts.engine', return_value=self.db),
            patch('app.api.accounts.engine',return_value=self.db),
            patch('app.core.config.get_settings',return_value=self.settings),
            patch('app.api.oidc.get_settings',return_value=self.settings)]
        for p in self.patchers:p.start()
        self.client = TestClient(app, base_url='https://translate.example')
        self.key = RSAKey.generate_key(2048, parameters={'kid':'test-key'})
        self.remote = remote(self.settings.oidc_issuer_uri,'translate','test-secret')
        self.metadata = {'issuer':self.settings.oidc_issuer_uri,'authorization_endpoint':'https://id.example/auth',
            'token_endpoint':'https://id.example/token','jwks_uri':'https://id.example/certs',
            'end_session_endpoint':'https://id.example/logout','id_token_signing_alg_values_supported':['RS256']}
        self.provider = patch('app.api.oidc.provider',AsyncMock(return_value=(self.remote,self.metadata)))
        self.provider.start()
        self.addCleanup(self.provider.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.db.dispose)
        for p in self.patchers:self.addCleanup(p.stop)

    def claims(self, **updates):
        value={'iss':self.settings.oidc_issuer_uri,'sub':'alice','aud':'translate','exp':int(time.time())+300,
            'iat':int(time.time()),'nonce':'nonce','sid':'session-a'}
        value.update(updates)
        return value

    def sign(self, claims):
        return jwt.encode({'alg':'RS256','kid':'test-key'},claims,self.key)

    def protocol(self):
        return (patch.object(self.remote,'load_server_metadata',AsyncMock(return_value=self.metadata)),
            patch.object(self.remote,'fetch_jwk_set',AsyncMock(return_value={'keys':[self.key.as_dict(private=False)]})))

    def test_sso_rejects_password_registration_and_legacy_cookie(self):
        for route in ('login','register'):
            self.assertEqual(self.client.post('/api/auth/'+route,json={'username':'alice','password':'long-password-123'}).status_code,403)
        self.assertEqual(self.client.get('/api/auth/me').status_code,401)
        self.assertEqual(self.client.get('/api/auth/config').json()['mode'],'sso')

    def test_callback_real_signature_nonce_pkce_and_ownership_identity(self):
        response=self.client.get('/api/auth/oidc/login?returnTo=/history',follow_redirects=False)
        query=parse_qs(urlsplit(response.headers['location']).query)
        state,nonce=query['state'][0],query['nonce'][0]
        self.assertEqual(query['code_challenge_method'],['S256'])
        self.assertNotIn('test-secret', response.headers['location'])
        cookie=response.headers['set-cookie']
        self.assertIn('Secure',cookie);self.assertIn('HttpOnly',cookie);self.assertIn('SameSite=lax',cookie)
        first,second=self.protocol()
        with first,second,patch.object(self.remote,'fetch_access_token',AsyncMock(return_value={'id_token':self.sign(self.claims(nonce=nonce))})) as fetch:
            result=self.client.get('/api/auth/oidc/callback',params={'state':state,'code':'single-use'},follow_redirects=False)
        self.assertEqual(result.headers['location'],'https://translate.example/history')
        self.assertEqual(len(fetch.call_args.kwargs['code_verifier']),43)
        user=self.client.get('/api/auth/me')
        self.assertEqual(user.status_code,200,user.text)
        local_id=user.json()['id']
        self.assertNotEqual(local_id,'alice')
        result=self.client.get('/api/auth/oidc/callback',params={'state':state,'code':'single-use'},follow_redirects=False)
        self.assertIn('auth_error',result.headers['location'])
        with self.db.connect() as db:self.assertEqual(len(db.execute(select(users)).all()),1)
        self.repo.logout(self.settings.oidc_issuer_uri,{'jti':'one','sid':'session-a'})
        self.assertEqual(self.client.get('/api/auth/me').status_code,401)

    def test_wrong_browser_and_single_use_transactions(self):
        self.repo.transaction('s','browser','n','v','/history')
        self.assertIsNone(self.repo.consume('s','attacker'))
        self.assertEqual(self.repo.consume('s','browser')['nonce'],'n')
        self.assertIsNone(self.repo.consume('s','browser'))

    def test_same_display_name_never_merges_users(self):
        a,ua,_=self.repo.login(self.settings.oidc_issuer_uri,self.claims(name='same'),300)
        b,ub,_=self.repo.login(self.settings.oidc_issuer_uri,self.claims(sub='bob',name='same'),300)
        self.assertNotEqual(ua['id'],ub['id'])
        with self.db.begin() as db:db.execute(owned.insert().values(doc_id='paper',user_id=ua['id']))
        from app.api.auth import require_owner
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):require_owner(ub['id'],'paper')
        self.assertTrue(self.repo.valid_session(digest(a),self.settings.oidc_issuer_uri))
        self.assertFalse(self.repo.valid_session(digest(b),'https://other.example'))

    def test_legacy_session_cannot_authenticate_sso(self):
        with self.db.begin() as db:
            db.execute(users.insert().values(id='legacy',username='legacy',display_name='old',password='old'))
            db.execute(sessions.insert().values(token=digest('old-cookie'),user_id='legacy',expires=int(time.time())+300))
        self.client.cookies.set('academic_session','old-cookie')
        self.assertEqual(self.client.get('/api/auth/me').status_code,401)

    def test_unconfigured_sso_fails_closed_and_no_password_fallback(self):
        with patch('app.api.oidc.get_settings',return_value=Settings(auth_mode='sso')):
            self.assertEqual(self.client.get('/api/auth/oidc/login').status_code,503)

    def test_return_path_rejects_redirect_and_controls(self):
        for path in ('//evil.example','https://evil.example','/api/auth/logout','/%2f%2fevil','/translate/../api'):
            self.assertEqual(return_path(path),'/translate')
        self.assertEqual(return_path('/history'),'/history')

    def test_migration_idempotent_and_refuses_future(self):
        upgrade(self.db,metadata)
        with self.db.begin() as db:
            self.assertEqual(list(db.execute(select(versions.c.version)).scalars()),[1,2,3,4])
            db.execute(versions.insert().values(version=999,description='future'))
        with self.assertRaises(RuntimeError):upgrade(self.db,metadata)

    def test_logging_failure_does_not_fail_login(self):
        with patch('app.api.oidc.logger.info',side_effect=OSError('disk full')):
            audit('test','failure',time.monotonic(),'rejected')

    def test_global_logout_and_csrf(self):
        self.assertEqual(self.client.post('/api/auth/logout',headers={'origin':'https://evil.example'}).status_code,403)
        with patch('app.services.oidc_client.provider',AsyncMock(return_value=(self.remote,self.metadata))):
            result=self.client.post('/api/auth/logout')
        self.assertIn('https://id.example/logout?',result.json()['logout_url'])
        self.assertEqual(self.client.get('/api/auth/oidc/logged-out').status_code,400)

    def start_logout(self):
        with patch('app.api.oidc.provider', AsyncMock(return_value=(self.remote, self.metadata))):
            result = self.client.post('/api/auth/logout')
        return parse_qs(urlsplit(result.json()['logout_url']).query)['state'][0]

    def test_logout_redirects_to_fixed_portal_once_and_revokes_local_session(self):
        token, _, _ = self.repo.login(self.settings.oidc_issuer_uri, self.claims(), 300)
        self.client.cookies.set('academic_session', token)
        state = self.start_logout()
        self.assertFalse(self.repo.valid_session(digest(token), self.settings.oidc_issuer_uri))
        result = self.client.get('/api/auth/oidc/logged-out', params={'state':state, 'returnTo':'https://evil.example'}, follow_redirects=False)
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.headers['location'], 'https://portal.example/signin?reauth=1')
        replay = self.client.get('/api/auth/oidc/logged-out', params={'state':state}, follow_redirects=False)
        self.assertEqual(replay.status_code, 400)
        self.assertNotIn('/translate', replay.text)

    def test_logout_browser_binding_expiry_and_concurrent_tabs(self):
        a, b = self.start_logout(), self.start_logout()
        stranger = TestClient(app, base_url='https://translate.example')
        self.assertEqual(stranger.get('/api/auth/oidc/logged-out', params={'state':a}).status_code, 400)
        for state in (b,a):
            response = self.client.get('/api/auth/oidc/logged-out', params={'state':state}, follow_redirects=False)
            self.assertEqual(response.status_code, 303)
        expired = self.start_logout()
        with patch('app.services.oidc_repository.time.time', return_value=time.time()+301):
            self.assertEqual(self.client.get('/api/auth/oidc/logged-out', params={'state':expired}).status_code, 400)
        self.repo.transaction('login-state', 'browser', 'nonce', 'verifier', '/history')
        self.assertIsNone(self.repo.consume_logout('login-state','browser'))

    def test_failed_logout_and_retry_do_not_claim_global_success(self):
        token, _, _ = self.repo.login(self.settings.oidc_issuer_uri,self.claims(),300)
        self.client.cookies.set('academic_session', token)
        with patch('app.api.oidc.provider', AsyncMock(side_effect=OSError('offline'))):
            response = self.client.post('/api/auth/logout')
        self.assertEqual(response.json()['logout_url'], '/api/auth/oidc/logged-out')
        self.assertFalse(self.repo.valid_session(digest(token),self.settings.oidc_issuer_uri))
        page = self.client.get(response.json()['logout_url'])
        self.assertEqual(page.status_code,400)
        self.assertIn('role="alert"',page.text)
        self.assertNotIn('统一登录已结束',page.text)
        self.assertEqual(self.client.post('/api/auth/oidc/logout/retry',headers={'origin':'https://evil.example'}).status_code,403)
        with patch('app.api.oidc.provider', AsyncMock(return_value=(self.remote,self.metadata))):
            retry = self.client.post('/api/auth/oidc/logout/retry',follow_redirects=False)
        self.assertEqual(retry.status_code,303)
        self.assertTrue(retry.headers['location'].startswith('https://id.example/logout?'))
        self.assertIn('academic_logout_', retry.headers['set-cookie'])
        cancelled = self.start_logout()
        self.assertEqual(self.client.get('/api/auth/oidc/logged-out',params={'state':cancelled,'error':'access_denied'}).status_code,400)

    def test_logout_audit_correlates_phases_without_secrets(self):
        with self.assertLogs('app.api.oidc', level='INFO') as captured:
            state = self.start_logout()
            result = self.client.get('/api/auth/oidc/logged-out',params={'state':state},follow_redirects=False)
        self.assertEqual(result.status_code,303)
        lines = '\n'.join(captured.output)
        self.assertIn('phase=logout.local_revoked outcome=success',lines)
        self.assertIn('phase=logout.provider outcome=started',lines)
        self.assertIn('phase=logout.callback outcome=success',lines)
        self.assertNotIn(state,lines)
        self.assertNotIn('test-secret',lines)
        import re
        self.assertEqual(len(set(re.findall(r'operation_id=([a-f0-9]+)',lines))),1)
        with patch('app.api.oidc.logger.info',side_effect=OSError('disk full')):
            state = self.start_logout()
            self.assertEqual(self.client.get('/api/auth/oidc/logged-out',params={'state':state},follow_redirects=False).status_code,303)

    def test_portal_destination_validation(self):
        for target in ('https://evil.example/signin?reauth=1','http://portal.example/signin?reauth=1',
                       'https://portal.example/signin?reauth=1&returnTo=//evil',
                       'https://portal.example/signin?reauth=1#fragment',
                       'https://user@portal.example/signin?reauth=1'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                Settings(portal_allowed_origin='https://portal.example',portal_login_url=target)

    def test_version_two_database_is_upgraded_without_touching_accounts(self):
        from app.services.database import oidc_logout_transactions
        with self.db.begin() as db:
            db.execute(users.insert().values(id='old',username='old',display_name='Old',password='old'))
            db.execute(versions.delete().where(versions.c.version==3))
        oidc_logout_transactions.drop(self.db)
        upgrade(self.db, metadata)
        upgrade(self.db, metadata)
        with self.db.connect() as db:
            self.assertEqual(db.execute(select(users.c.id)).scalars().all(), ['old'])
            self.assertEqual(db.execute(select(versions.c.version)).scalars().all(), [1,2,3,4])

class SignedTokenTests(unittest.IsolatedAsyncioTestCase):
    async def test_id_token_rejects_bad_nonce_audience_issuer_expiry_and_signature(self):
        settings=Settings(oidc_issuer_uri='https://id.example/realms/test',oidc_client_id='t',
            oidc_client_secret='secret',app_public_url='https://t.example')
        client=remote(settings.oidc_issuer_uri,'t','secret')
        key=RSAKey.generate_key(2048,parameters={'kid':'one'})
        valid={'iss':settings.oidc_issuer_uri,'sub':'u','aud':'t','nonce':'n','iat':int(time.time()),'exp':int(time.time())+100}
        with patch.object(client,'load_server_metadata',AsyncMock(return_value={'issuer':settings.oidc_issuer_uri,'id_token_signing_alg_values_supported':['RS256']})), patch.object(client,'fetch_jwk_set',AsyncMock(return_value={'keys':[key.as_dict(private=False)]})):
            for delta in ({'nonce':'wrong'},{'aud':'other'},{'iss':'https://evil'},{'exp':1}):
                with self.subTest(delta=delta):
                    encoded=jwt.encode({'alg':'RS256','kid':'one'},{**valid,**delta},key)
                    with self.assertRaises(Exception):await client.parse_id_token({'id_token':encoded},nonce='n',leeway=0)
            encoded=jwt.encode({'alg':'RS256','kid':'one'},valid,RSAKey.generate_key(2048))
            with self.assertRaises(Exception):await client.parse_id_token({'id_token':encoded},nonce='n')

    async def test_signed_backchannel_logout_claim_validation(self):
        settings=Settings(oidc_issuer_uri='https://id.example/realms/test',oidc_client_id='t')
        key=RSAKey.generate_key(2048,parameters={'kid':'one'})
        client=remote(settings.oidc_issuer_uri,'t','secret')
        valid={'iss':settings.oidc_issuer_uri,'aud':'t','iat':int(time.time()),'jti':'unique','sid':'sid',
            'events':{'http://schemas.openid.net/event/backchannel-logout':{}}}
        with patch.object(client,'fetch_jwk_set',AsyncMock(return_value={'keys':[key.as_dict(private=False)]})):
            encoded=jwt.encode({'alg':'RS256','kid':'one'},valid,key)
            self.assertEqual((await logout_claims(client,settings,encoded))['sid'],'sid')
            for delta in ({'nonce':'forbidden'},{'aud':'evil'},{'events':{}},{'iat':1}):
                encoded=jwt.encode({'alg':'RS256','kid':'one'},{**valid,**delta},key)
                with self.assertRaises(ValueError):await logout_claims(client,settings,encoded)
