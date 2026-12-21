import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import fitz
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from app.main import app
from app.services import accounts
from app.api import documents
from app.agents.orchestrator import DocumentAgent
from app.core.config import Settings
from app.models.schemas import LayoutBlock, TranslatedBlock, TranslateRequest, LLMConfig
from app.services.personal_terms import term_matches, apply_terms
from app.services.translation_validation import validate_result

class PrivacyTests(unittest.TestCase):
    def setUp(self):
        self.mode = patch('app.core.config.get_settings', return_value=Settings(auth_mode='local'))
        self.mode.start()
        self.addCleanup(self.mode.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db = create_engine('sqlite:///'+str(Path(self.tmp.name)/'auth.db'))
        from app.services.schema_migrations import upgrade
        upgrade(self.db, accounts.metadata)
        self.patcher = patch('app.services.accounts.engine', return_value=self.db)
        self.patcher.start()
        self.document_engine = patch('app.api.documents.engine', return_value=self.db)
        self.document_engine.start()
        self.auth_engine = patch("app.api.accounts.engine", return_value=self.db)
        self.auth_engine.start()
        with patch('app.agents.orchestrator.get_settings', return_value=Settings(data_dir=Path(self.tmp.name)/'data')):
            self.agent = DocumentAgent()
        self.replace = patch.object(documents,'document_agent',self.agent)
        self.replace.start()
        self.a,self.b=TestClient(app),TestClient(app)
        for client,name in [(self.a,'alice'),(self.b,'bob')]:
            response=client.post('/api/auth/register',json=dict(username=name,password='testing-secret-123'))
            self.assertEqual(response.status_code,200,response.text)
        d=fitz.open();d.new_page().insert_text((72,72),'Example sentence.');self.pdf=d.tobytes();d.close()

    def tearDown(self):
        self.replace.stop();self.auth_engine.stop();self.document_engine.stop();self.patcher.stop();self.db.dispose();self.tmp.cleanup()

    def upload(self):
        response=self.a.post('/api/documents/upload',files={'file':('paper.pdf',self.pdf,'application/pdf')})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['status'],'uploaded')
        return response.json()['doc_id']

    def test_ownership_every_document_surface_and_delete(self):
        doc=self.upload()
        self.assertEqual(len(self.a.get('/api/documents').json()),1)
        self.assertEqual(self.b.get('/api/documents').json(),[])
        paths=['','/progress','/layout','/result','/source.pdf','/translated.pdf','/pages/1.png']
        for suffix in paths:
            self.assertEqual(self.b.get('/api/documents/'+doc+suffix).status_code,404,suffix)
        for suffix,body in [('/translate',{}),('/rebuild-layout',{}),('/blocks/abc/retranslate',{})]:
            self.assertEqual(self.b.post('/api/documents/'+doc+suffix,json=body).status_code,404)
        self.assertEqual(self.b.post('/api/documents/chat',json={'doc_id':doc,'question':'test'}).status_code,404)
        self.assertEqual(self.b.delete('/api/documents/'+doc).status_code,404)
        self.assertEqual(self.a.get('/api/documents/'+doc+'/source.pdf').status_code,200)
        self.agent._docs[doc].status='translating'
        self.assertEqual(self.a.delete('/api/documents/'+doc).status_code,409)
        self.agent._docs[doc].status='uploaded'
        self.assertEqual(self.a.delete('/api/documents/'+doc).status_code,200)
        self.assertFalse(self.agent._doc_dir(doc).exists())
        self.assertEqual(self.a.get('/api/documents/'+doc+'/source.pdf').status_code,404)

    def test_auth_logout_csrf_and_term_isolation(self):
        self.assertEqual(TestClient(app).get('/api/documents').status_code,401)
        r=self.a.post('/api/terminology',json={'term':'Virtuoso MXL'})
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.b.get('/api/terminology').json(),[])
        self.assertEqual(self.b.delete('/api/terminology/'+r.json()['id']).status_code,404)
        self.assertEqual(self.a.post('/api/terminology',json={'term':'other'},headers={'Origin':'http://evil.example'}).status_code,403)
        self.a.post('/api/auth/logout')
        self.assertEqual(self.a.get('/api/documents').status_code,401)
        self.assertEqual(self.a.post('/api/auth/login',json={'username':'alice','password':'wrong-password'}).status_code,401)
        self.assertEqual(self.a.post('/api/auth/login',json={'username':'alice','password':'testing-secret-123'}).status_code,200)

    def test_rejected_personal_keys_and_password_not_plaintext(self):
        self.assertEqual(self.a.put('/api/llm/config',json={'api_key':'private-a-secret'}).status_code,403)
        self.assertEqual(self.a.get('/api/llm/config').json()['api_key'],'')
        self.assertNotIn('private-a-secret',self.b.get('/api/llm/config/raw').text)
        self.assertEqual(self.a.get('/api/admin/diagnostics').status_code,403)
        with self.db.connect() as db:
            self.assertNotIn('testing-secret',db.execute(select(accounts.users.c.password)).scalar())

    def test_page_validation_and_frozen_terms(self):
        doc=self.upload()
        with self.assertRaises(ValueError):self.agent.begin_translation(doc,TranslateRequest(pages=[2]),LLMConfig())
        with self.assertRaises(ValueError):self.agent.begin_translation(doc,TranslateRequest(pages=[]),LLMConfig())
        self.agent.begin_translation(doc,TranslateRequest(pages=[1,1]),LLMConfig(protected_terms=['Virtuoso']))
        self.assertEqual(self.agent.get_meta(doc).selected_pages,[1])
        self.assertEqual(self.agent.get_meta(doc).protected_terms,['Virtuoso'])

    def test_terms_are_literal_longest_first_and_validated(self):
        self.assertEqual(term_matches('CAD CADENCE Virtuoso MXL',['CAD','Virtuoso','Virtuoso MXL']),['CAD','Virtuoso MXL'])
        b=LayoutBlock(source_id='x',page=1,type='paragraph',bbox=dict(x0=0,y0=0,x1=100,y1=20),text='Use Virtuoso MXL.')
        apply_terms([b],{1},['Virtuoso MXL'])
        t=TranslatedBlock(source_id='x',page=1,type='paragraph',source_text=b.text,translated_text='使用工具。',translate=True)
        self.assertEqual(validate_result(b,t,'zh').qa['translation_status'],'failed')
        t.translated_text='使用 Virtuoso MXL。'
        self.assertEqual(validate_result(b,t,'zh').qa['translation_status'],'translated')
        b.text='Virtuoso MXL.'
        apply_terms([b],{1},['Virtuoso MXL'])
        self.assertFalse(b.translate)
        apply_terms([b],{2},[])
        self.assertFalse(b.translate)

    def test_all_accounts_reset_including_missing_corrupt_and_custom_configs(self):
        import json
        defaults = Settings(deepseek_api_key='test-fixed-key')
        with self.db.connect() as db:
            user_ids = list(db.execute(select(accounts.users.c.id)).scalars())
        with self.db.begin() as db:
            db.execute(accounts.configs.insert().values(user_id=user_ids[0], value='{broken json'))
        with patch('app.services.llm.get_settings', return_value=defaults), patch('app.api.llm.service.settings', defaults):
            self.assertEqual(accounts.reset_all_model_configs(), 2)
            self.assertEqual(accounts.reset_all_model_configs(), 2)
            with self.db.connect() as db:
                rows = list(db.execute(select(accounts.configs.c.value)).scalars())
            self.assertEqual(len(rows), 2)
            for raw in rows:
                cfg = json.loads(raw)
                self.assertEqual(cfg['provider'], 'deepseek')
                for prefix in ('', 'translation_', 'vision_'):
                    self.assertEqual(cfg[prefix + 'model'], 'deepseek-flash')
                    self.assertEqual(cfg[prefix + 'api_key'], 'test-fixed-key')
            custom = LLMConfig(provider='qwen', model='qwen-plus', base_url='https://other.example/v1', api_key='other-key')
            response = self.a.put('/api/llm/config', json=custom.model_dump())
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['model'], 'deepseek-flash')
            self.assertNotIn('test-fixed-key', response.text)
            self.db.dispose()
            for client in (self.a, self.b):
                self.assertEqual(client.get('/api/llm/config').json()['model'], 'deepseek-flash')

    def test_new_account_and_preset_restore_use_deepseek_for_all_roles(self):
        defaults = Settings(deepseek_api_key='test-deepseek-fixed')
        with patch('app.services.llm.get_settings', return_value=defaults), \
             patch('app.api.llm.service.settings', defaults):
            response = self.a.get('/api/llm/config')
            self.assertEqual(response.status_code, 200)
            config = response.json()
            self.assertEqual(config['provider'], 'deepseek')
            self.assertEqual(config['max_tokens'], 16384)
            for prefix in ('', 'translation_', 'vision_'):
                self.assertEqual(config[prefix + 'model'], 'deepseek-flash')
                self.assertEqual(config[prefix + 'base_url'], 'https://api.deepseek.com/v1')
                self.assertEqual(config[prefix + 'api_key'], '****')
            self.assertNotIn('test-deepseek-fixed', response.text)
            custom = LLMConfig(provider='custom', model='custom-text', base_url='https://custom.example/v1',
                               api_key='personal-secret', translation_mode='text')
            self.assertEqual(self.a.put('/api/llm/config', json=custom.model_dump()).status_code, 200)
            self.assertEqual(self.a.get('/api/llm/config').json()['model'], 'deepseek-flash')
            preset = self.a.get('/api/llm/preset/deepseek').json()
            self.assertEqual(self.a.put('/api/llm/config', json=preset).status_code, 200)
            self.db.dispose()
            restored = self.a.get('/api/llm/config').json()
            self.assertEqual(restored, config)
            with self.db.connect() as db:
                values = list(db.execute(select(accounts.configs.c.value)).scalars())
            self.assertTrue(any('test-deepseek-fixed' in value for value in values))
