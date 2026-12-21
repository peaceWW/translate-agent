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

    def test_shared_model_is_read_only(self):
        a = self.a.get('/api/llm/config').json()
        self.assertEqual(a, self.b.get('/api/llm/config').json())
        self.assertEqual(a['model'], 'DeepSeek-V4.1-Flash-1017')
        for prefix in ('translation_', 'vision_'):
            self.assertEqual(a[prefix+'model'], a['model'])
            self.assertEqual(a[prefix+'base_url'], a['base_url'])
