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
        self.tmp = tempfile.TemporaryDirectory()
        self.db = create_engine('sqlite:///'+str(Path(self.tmp.name)/'auth.db'))
        accounts.metadata.create_all(self.db)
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

    def test_personal_model_keys_and_password_not_plaintext(self):
        self.assertEqual(self.a.put('/api/llm/config',json={'api_key':'private-a-secret'}).status_code,200)
        self.assertEqual(self.a.get('/api/llm/config').json()['api_key'],'****')
        self.assertNotIn('private-a-secret',self.b.get('/api/llm/config/raw').text)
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

    def test_saved_qwen_models_persist_and_remain_private_after_reconnect(self):
        defaults = Settings(default_qwen_api_key='test-default-key', deepseek_api_key='test-fixed-key')
        cfg = LLMConfig(provider='qwen', model='qwen-plus', base_url=accounts.QWEN_URL,
                        api_key='test-default-key', vision_model='qwen-vl-max')
        with self.db.connect() as db:
            user_ids = list(db.execute(select(accounts.users.c.id)).scalars())
        for user_id in user_ids:
            accounts.save_user_config(user_id, cfg)
        with patch('app.api.llm.get_settings',return_value=defaults), patch('app.api.llm.service.settings', defaults):
            a=self.a.get('/api/llm/config').json()
            b=self.b.get('/api/llm/config').json()
            self.assertEqual((a['provider'],a['model'],a['vision_model']),('qwen','qwen-plus','qwen-vl-max'))
            self.assertEqual(a['api_key'],'****')
            a['model']='personal-model'
            r=self.a.put('/api/llm/config',json=a)
            self.assertEqual(r.status_code,200,r.text)
            self.assertNotIn('test-default-key',r.text)
            self.assertNotIn('test-default-key',self.a.get('/api/llm/config/raw').text)
            with self.db.connect() as db:
                rows=list(db.execute(select(accounts.configs.c.value)).scalars())
            self.assertEqual(len(rows),2)
            self.assertTrue(all('test-default-key' in row for row in rows))
            self.db.dispose()  # Reopen from disk, not an in-memory account/config cache.
            self.assertEqual(self.a.get('/api/llm/config').json()['model'],'personal-model')
            self.assertEqual(self.b.get('/api/llm/config').json()['model'],b['model'])
            for field in ('base_url','translation_base_url','vision_base_url'):
                bad=dict(a);bad[field]='https://untrusted.example/v1'
                if field=='translation_base_url':bad['translation_model']='other-model'
                self.assertEqual(self.a.put('/api/llm/config',json=bad).status_code,400)
            a['api_key']='personal-secret'
            a['base_url']='https://personal.example/v1'
            self.assertEqual(self.a.put('/api/llm/config',json=a).status_code,200)
            self.assertEqual(self.b.get('/api/llm/config').json()['base_url'],accounts.QWEN_URL)
            preset = self.b.get('/api/llm/preset/deepseek').json()
            self.assertEqual(self.b.put('/api/llm/config', json=preset).status_code, 200)
            self.assertEqual(self.b.get('/api/llm/config').json()['model'], 'deepseek-flash')
            self.assertEqual(TestClient(app).get('/api/llm/config').status_code,401)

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
            self.assertEqual(self.a.get('/api/llm/config').json()['model'], 'custom-text')
            preset = self.a.get('/api/llm/preset/deepseek').json()
            self.assertEqual(self.a.put('/api/llm/config', json=preset).status_code, 200)
            self.db.dispose()
            restored = self.a.get('/api/llm/config').json()
            self.assertEqual(restored, config)
            with self.db.connect() as db:
                values = list(db.execute(select(accounts.configs.c.value)).scalars())
            self.assertTrue(any('test-deepseek-fixed' in value for value in values))
