import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.core.config import Settings
from app.main import app
from app.services import accounts
from app.services.schema_migrations import upgrade, initialize_global_config
from app.services.database import metadata


class GatewayAndAdminTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = create_engine('sqlite:///' + str(Path(self.tmp.name) / 'auth.db'))
        upgrade(self.db, metadata)
        initialize_global_config(self.db, metadata)
        self.settings = Settings(auth_mode='local', admin_usernames='alice')
        self.patchers = [
            patch('app.core.config.get_settings', return_value=self.settings),
            patch('app.services.accounts.engine', return_value=self.db),
            patch('app.api.accounts.engine', return_value=self.db),
            patch('app.api.documents.engine', return_value=self.db),
        ]
        for item in self.patchers:
            item.start()
        self.admin = TestClient(app)
        self.user = TestClient(app)
        for client, name in ((self.admin, 'alice'), (self.user, 'bob')):
            response = client.post('/api/auth/register', json=dict(username=name, password='testing-secret-123'))
            self.assertEqual(response.status_code, 200, response.text)

    def tearDown(self):
        for item in self.patchers:
            item.stop()
        self.db.dispose()
        self.tmp.cleanup()

    def test_request_id_header_and_auth_matrix(self):
        anonymous = TestClient(app).get('/api/health')
        self.assertEqual(anonymous.status_code, 200)
        self.assertTrue(anonymous.headers.get('x-request-id'))
        me = self.admin.get('/api/auth/me')
        self.assertEqual(me.json()['role'], 'admin')
        self.assertEqual(self.user.get('/api/auth/me').json()['role'], 'user')
        self.assertEqual(self.user.put('/api/llm/config', json={'model': 'x', 'base_url': 'http://example'}).status_code, 403)
        self.assertEqual(self.user.get('/api/admin/diagnostics').status_code, 403)
        self.assertEqual(TestClient(app).get('/api/admin/diagnostics').status_code, 401)

    def test_admin_can_update_masked_config_and_read_diagnostics(self):
        current = self.admin.get('/api/llm/config').json()
        current['model'] = 'Admin-Model'
        current['api_key'] = 'admin-secret-key'
        saved = self.admin.put('/api/llm/config', json=current)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['model'], 'Admin-Model')
        self.assertEqual(saved.json()['api_key'], '****')
        current['api_key'] = '****'
        kept = self.admin.put('/api/llm/config', json=current)
        self.assertEqual(kept.status_code, 200, kept.text)
        self.assertEqual(kept.json()['api_key'], '****')
        self.assertNotIn('admin-secret-key', kept.text)
        diagnostics = self.admin.get('/api/admin/diagnostics')
        self.assertEqual(diagnostics.status_code, 200, diagnostics.text)
        body = diagnostics.json()
        self.assertEqual(body['model'], 'Admin-Model')
        self.assertNotIn('testing-secret', diagnostics.text)
        self.assertTrue(saved.headers.get('x-request-id'))
