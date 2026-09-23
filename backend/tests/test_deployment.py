import importlib.util
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.services.pdf_fonts import resolve_cjk_font_files


class DeploymentTests(unittest.TestCase):
    def test_production_routes_preserve_api_and_spa(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'index.html').write_text('<html>application</html>')
            app = FastAPI()
            @app.get('/api/health')
            def health():
                return {'status': 'ok'}
            fake = types.ModuleType('app.main')
            fake.app = app
            with patch.dict(os.environ, {'FRONTEND_DIST': folder}), patch.dict('sys.modules', {'app.main': fake}):
                spec = importlib.util.spec_from_file_location('deployment_web', Path(__file__).parents[1]/'app/web.py')
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            client = TestClient(app)
            for route in ('/', '/translate', '/translate/abc', '/models', '/history'):
                self.assertEqual(client.get(route).text, '<html>application</html>')
            self.assertEqual(client.get('/api/health').json(), {'status':'ok'})
            for route in ('/api/missing', '/assets/missing.js', '/missing'):
                self.assertEqual(client.get(route).status_code, 404)

    def test_portable_font_configuration_and_missing_font(self):
        with tempfile.TemporaryDirectory() as folder:
            font = Path(folder)/'regular.otf'
            font.write_bytes(b'fixture')
            resolve_cjk_font_files.cache_clear()
            try:
                with patch.dict(os.environ, {'CJK_SANS_REGULAR': str(font), 'CJK_SANS_BOLD': str(font)}):
                    self.assertEqual(resolve_cjk_font_files('yahei'), (font, font))
                resolve_cjk_font_files.cache_clear()
                with patch.dict(os.environ, {'CJK_SANS_REGULAR': str(font/'missing')}):
                    with self.assertRaises(FileNotFoundError):
                        resolve_cjk_font_files('yahei')
            finally:
                resolve_cjk_font_files.cache_clear()
