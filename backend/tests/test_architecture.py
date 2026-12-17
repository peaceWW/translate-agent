import ast
import asyncio
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fitz
from sqlalchemy import create_engine, select, text

from app.agents.orchestrator import DocumentAgent
from app.core.config import Settings
from app.models.schemas import DocumentMeta, TranslateResult, TranslateRequest, LLMConfig
from app.services.task_repository import TaskRepository, WorkspaceLease, atomic_json
from app.services.schema_migrations import upgrade, versions
from app.services.database import metadata, users
from app.services.llm import LLMService
from app.services.page_pipeline import ordered_pages


class PersistenceTests(unittest.TestCase):
    def test_atomic_failure_preserves_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'documents.json'
            atomic_json(path, {'run': 'old'})
            with patch('app.services.task_repository.os.replace', side_effect=OSError('disk failure')):
                with self.assertRaises(OSError):
                    atomic_json(path, {'run': 'new'})
            self.assertEqual(json.loads(path.read_text()), {'run': 'old'})
            self.assertEqual(list(Path(tmp).glob('*.tmp')), [])

    def test_workspace_lease_rejects_second_process_and_releases(self):
        with tempfile.TemporaryDirectory() as tmp:
            lease = WorkspaceLease(tmp)
            lease.acquire()
            code = 'from app.services.task_repository import WorkspaceLease; import sys; x=WorkspaceLease(sys.argv[1]); x.acquire(); x.release()'
            try:
                blocked = subprocess.run([sys.executable, '-c', code, tmp], capture_output=True, timeout=10)
                self.assertNotEqual(blocked.returncode, 0)
            finally:
                lease.release()
            available = subprocess.run([sys.executable, '-c', code, tmp], capture_output=True, timeout=10)
            self.assertEqual(available.returncode, 0, available.stderr)

    def test_schema_baseline_upgrades_old_database_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = create_engine('sqlite:///' + str(Path(tmp) / 'test.db'))
            try:
                metadata.create_all(engine)  # pre-versioned installation
                with engine.begin() as db:
                    db.execute(users.insert().values(id='existing', username='existing', display_name='Existing', password='hash'))
                upgrade(engine, metadata)
                upgrade(engine, metadata)
                with engine.connect() as db:
                    self.assertEqual(list(db.execute(select(versions.c.version)).scalars()), [1, 2, 3, 4])
                    self.assertEqual(db.execute(select(users.c.id)).scalar(), 'existing')
            finally:
                engine.dispose()

    def test_new_database_and_incompatible_schema(self):
        for bad in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                engine = create_engine('sqlite:///' + str(Path(tmp) / 'test.db'))
                try:
                    if bad:
                        with engine.begin() as db:
                            db.execute(text('CREATE TABLE users (id VARCHAR(32) PRIMARY KEY)'))
                        with self.assertRaises(RuntimeError):
                            upgrade(engine, metadata)
                        with engine.connect() as db:
                            self.assertEqual(list(db.execute(select(versions.c.version))), [])
                    else:
                        upgrade(engine, metadata)
                        with engine.connect() as db:
                            self.assertEqual(db.execute(select(versions.c.version)).scalar(), 1)
                finally:
                    engine.dispose()


class TaskTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(data_dir=Path(self.tmp.name), storage_backend='local', upload_translated_to_oss=False)
        with patch('app.agents.orchestrator.get_settings', return_value=self.settings):
            self.agent = DocumentAgent()
        self.meta = DocumentMeta(doc_id='doc', filename='fixture.pdf', created_at='2026-10-14',
                                 page_count=2, status='completed', output_ready=True, translation_run_id='old', completed_pages=[1])
        self.agent._docs['doc'] = self.meta
        self.agent.store.document_dir('doc').mkdir(parents=True)
        with fitz.open() as doc:
            doc.new_page()
            doc.save(self.agent.output_pdf_path('doc'))
            page = self.agent.page_pdf_path('doc', 1)
            page.parent.mkdir(parents=True)
            doc.save(page)
        self.result = TranslateResult(doc_id='doc', translation_run_id='old', status='completed', progress=100,
                                     output_pdf=str(self.agent.output_pdf_path('doc')))
        self.agent._save_result(self.result)
        self.agent._save_index()

    async def test_recovery_keeps_only_durable_readable_published_pages(self):
        self.meta.status = 'translating'
        self.meta.completed_pages = [1, 2]
        self.meta.translated_pages = [1, 2]
        self.meta.oss_upload_status = 'uploading'
        self.agent.page_pdf_path('doc', 2).write_bytes(b'corrupt')
        self.agent._save_index()
        self.agent.startup()
        restored = self.agent.get_meta('doc')
        self.assertEqual(restored.status, 'failed')
        self.assertEqual(restored.completed_pages, [1])
        self.assertEqual(restored.translated_pages, [1])
        self.assertFalse(restored.output_ready)
        self.assertEqual(restored.oss_upload_status, 'failed')
        self.assertEqual(self.agent.get_result('doc').status, 'failed')
        self.agent.begin_translation('doc', TranslateRequest(pages=[1]), LLMConfig())
        with self.assertRaises(ValueError):
            self.agent.begin_translation('doc', TranslateRequest(), LLMConfig())

    async def test_old_run_cannot_write_or_execute(self):
        old = self.result.model_copy(deep=True)
        new = self.agent.begin_translation('doc', TranslateRequest(), LLMConfig())
        with self.assertRaises(ValueError):
            self.agent._save_result(old)
        with self.assertRaises(ValueError):
            await self.agent.run_translation('doc', TranslateRequest(), LLMConfig(), 'old')
        self.assertEqual(self.agent.get_result('doc').translation_run_id, new)

    async def test_slow_upload_does_not_block_loop_and_prevents_mutation(self):
        started, release = threading.Event(), threading.Event()
        def upload(*args):
            started.set()
            if not release.wait(5):
                raise TimeoutError('test timed out')
            return {'object_key': 'translated.pdf'}
        with patch.object(self.agent.publication, 'upload', side_effect=upload):
            task = asyncio.create_task(self.agent.upload_translated_async('doc'))
            try:
                await asyncio.wait_for(asyncio.to_thread(started.wait, 2), 3)
                self.assertTrue(started.is_set())
                from httpx import AsyncClient, ASGITransport
                from app.main import app
                async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                    response = await asyncio.wait_for(client.get('/api/health'), .5)
                    self.assertEqual(response.status_code, 200)
                with self.assertRaises(ValueError):
                    self.agent.begin_translation('doc', TranslateRequest(), LLMConfig())
                with self.assertRaises(ValueError):
                    self.agent.delete_doc('doc')
                with self.assertRaises(ValueError):
                    await self.agent.upload_translated_async('doc')
            finally:
                release.set()
                await task
        self.assertEqual(self.meta.oss_upload_status, 'uploaded')

    async def test_duplicate_executor_is_rejected(self):
        run_id = self.agent.begin_translation('doc', TranslateRequest(), LLMConfig())
        entered, release = asyncio.Event(), asyncio.Event()
        async def work(*args):
            entered.set()
            await release.wait()
            return self.result
        with patch.object(self.agent, '_translate_pages', side_effect=work):
            task = asyncio.create_task(self.agent.run_translation('doc', TranslateRequest(), LLMConfig(), run_id))
            await entered.wait()
            try:
                with self.assertRaises(ValueError):
                    await self.agent.run_translation('doc', TranslateRequest(), LLMConfig(), run_id)
            finally:
                release.set()
                await task

    async def test_stop_translation_cancels_live_run_and_frees_the_document(self):
        run_id = self.agent.begin_translation('doc', TranslateRequest(), LLMConfig())
        entered, release = asyncio.Event(), asyncio.Event()
        async def work(*args):
            entered.set()
            await release.wait()
            return self.result
        with patch.object(self.agent, '_translate_pages', side_effect=work):
            task = asyncio.create_task(self.agent.run_translation('doc', TranslateRequest(), LLMConfig(), run_id))
            await entered.wait()
            outcome = self.agent.stop_translation('doc')
            self.assertTrue(outcome['ok'])
            with self.assertRaises((asyncio.CancelledError, asyncio.TimeoutError)):
                await asyncio.wait_for(task, 2)
        self.assertEqual(self.meta.status, 'failed')
        self.assertIn('已手动停止', self.meta.message)
        self.assertNotIn('doc', self.agent._executing)
        self.assertNotIn('doc', self.agent._stop_requested)
        self.assertNotIn('doc', self.agent._run_tasks)
        # A stopped document is idle again: retranslation must be accepted.
        self.agent.begin_translation('doc', TranslateRequest(pages=[1]), LLMConfig())

    async def test_stop_without_live_run_rejects_or_settles_zombies(self):
        # Completed document: nothing to stop.
        with self.assertRaises(ValueError):
            self.agent.stop_translation('doc')
        # Zombie status (running but no live task, e.g. after a crash): stop
        # must settle it so the document can be operated on again.
        self.meta.status = 'translating'
        outcome = self.agent.stop_translation('doc')
        self.assertTrue(outcome['ok'])
        self.assertEqual(self.meta.status, 'failed')
        self.assertIn('已手动停止', self.meta.message)
        self.agent.delete_doc('doc')

    async def test_retranslation_clears_previous_processing_report(self):
        self.result.layout_report = {
            'version': 4, 'status': 'passed',
            'retained_blocks': [
                {'page': 1, 'source_id': 'a', 'reason': '旧 run 的保留原因'},
                {'page': 2, 'source_id': 'b', 'reason': '未重译页的保留原因'},
            ],
            'block_outcomes': [
                {'source_id': 'a', 'page': 1, 'translation_status': 'translated', 'layout_status': 'inserted'},
                {'source_id': 'b', 'page': 2, 'translation_status': 'translated', 'layout_status': 'inserted'},
            ],
            'style_warnings': [{'page': 1, 'reason': '旧样式告警'}],
            'page_timings': [{'page': 1, 'render': .1}, {'page': 2, 'render': .1}],
            'details': ['第 1 页：旧 run 的保留原因', '第 2 页：未重译页的保留原因'],
        }
        self.result.qa.details = ['旧 QA 告警']
        self.agent._save_result(self.result)
        self.agent.begin_translation('doc', TranslateRequest(pages=[1]), LLMConfig())
        report = self.agent.get_result('doc').layout_report
        self.assertEqual(report['status'], 'in_progress')
        # Page 1 is re-translated this run: its previous diagnostics must not
        # leak into the new run's 处理结果; page 2's kept-page entries survive.
        self.assertEqual(report['retained_blocks'],
                         [{'page': 2, 'source_id': 'b', 'reason': '未重译页的保留原因'}])
        self.assertEqual(report['block_outcomes'],
                         [{'source_id': 'b', 'page': 2, 'translation_status': 'translated', 'layout_status': 'inserted'}])
        self.assertEqual(report['style_warnings'], [])
        self.assertEqual(report['page_timings'], [{'page': 2, 'render': .1}])
        self.assertNotIn('details', report)
        self.assertEqual(self.agent.get_result('doc').qa.details, [])

    async def test_stale_upload_result_cannot_publish_new_run_metadata(self):
        self.meta.translation_run_id = 'new'
        with self.assertRaises(ValueError):
            self.agent.uploads._end_upload('doc', 'old', {'object_key': 'old.pdf'})
        self.assertNotEqual(self.meta.oss_upload_status, 'uploaded')
        self.assertIsNone(self.meta.oss_object_key)

    async def test_upload_failure_keeps_local_and_required_publication_rejects(self):
        with patch.object(self.agent.publication, 'upload', side_effect=OSError('offline')):
            await self.agent.upload_translated_async('doc')
            self.assertTrue(self.meta.output_ready)
            self.assertEqual(self.meta.oss_upload_status, 'failed')
            with self.assertRaises(ValueError):
                await self.agent.upload_translated_async('doc', required=True)
        self.assertTrue(self.agent.output_pdf_path('doc').exists())

    async def test_failed_state_write_does_not_leave_upload_or_maintenance_locked(self):
        with patch.object(self.agent.store, 'save_index', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                await self.agent.upload_translated_async('doc')
            self.assertNotEqual(self.meta.oss_upload_status, 'uploading')
            with self.assertRaises(OSError):
                self.agent.rebuild_layout('doc')
        self.assertEqual(self.meta.status, 'completed')
        self.assertTrue(self.meta.output_ready)
        self.assertNotIn('doc', self.agent._executing)

    async def test_unknown_block_restores_completed_document_state(self):
        self.assertIsNone(await self.agent.retranslate_block('doc', 'missing', manual_text='test'))
        self.assertEqual(self.meta.status, 'completed')
        self.assertTrue(self.meta.output_ready)
        self.assertEqual(self.meta.completed_pages, [1])

    async def test_manual_block_repair_failure_then_retry_has_consistent_status(self):
        from app.models.schemas import LayoutBlock, BBox, TranslatedBlock
        block = LayoutBlock(source_id='b', page=1, type='paragraph', text='An example sentence.',
                            bbox=BBox(x0=0, y0=0, x1=200, y1=30))
        self.agent._layouts['doc'] = [block]
        self.result.blocks = [TranslatedBlock(source_id='b', page=1, type='paragraph',
            source_text=block.text, translated_text='原译文', translate=True)]
        with patch.object(self.agent.composer, 'compose', side_effect=ValueError('layout rejected')):
            await self.agent.retranslate_block('doc', 'b', manual_text='这是一段示例。')
        self.assertEqual(self.meta.status, 'failed')
        self.assertFalse(self.meta.output_ready)
        self.assertEqual(self.agent.get_result('doc').status, 'failed')
        with patch.object(self.agent.composer, 'compose'):
            await self.agent.retranslate_block('doc', 'b', manual_text='这是一段示例。')
        self.assertEqual(self.meta.status, 'completed')
        self.assertTrue(self.meta.output_ready)
        self.assertEqual(self.agent.get_result('doc').status, 'completed')


class ConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_units_run_concurrently_and_keep_source_order(self):
        from app.services.structured_translator import StructuredTranslator
        from app.models.schemas import LayoutBlock, BBox
        blocks = [LayoutBlock(source_id=f'b{i}', page=1, type='paragraph',
            text=f'An example sentence {i}.', bbox=BBox(x0=0, y0=i*30, x1=200, y1=i*30+20)) for i in range(2)]
        units = [SimpleNamespace(primary_source_id=b.source_id, page=1, source_text=b.text,
                  unit_id=b.source_id, absorb_source_ids=[], member_source_ids=[b.source_id]) for b in blocks]
        translator = StructuredTranslator(SimpleNamespace())
        both = asyncio.Event()
        started = []
        async def translate(unit, **kwargs):
            started.append(unit.unit_id)
            if len(started) == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 1)
            return '译文 ' + unit.unit_id
        with patch('app.services.structured_translator.build_semantic_units', return_value=units), \
             patch.object(translator, 'translate_unit', side_effect=translate):
            result = await translator.translate_page_units(blocks, source_lang='en', target_lang='zh', config=LLMConfig())
        self.assertEqual([b.source_id for b in result], ['b0', 'b1'])
        self.assertEqual(len(started), 2)

    async def test_prefetch_advances_past_slow_first_page_but_stays_bounded(self):
        release, third = asyncio.Event(), asyncio.Event()
        started, result = [], []
        async def prepare(page):
            started.append(page)
            if page == 1:
                await release.wait()
            if page == 3:
                third.set()
            return page
        async def run():
            async with ordered_pages(prepare, 8, 2, 3) as stream:
                async for page, _ in stream:
                    result.append(page)
        task = asyncio.create_task(run())
        try:
            await asyncio.wait_for(third.wait(), 1)
            self.assertEqual(started, [1, 2, 3])
            self.assertEqual(result, [])
        finally:
            release.set()
            await task
        self.assertEqual(result, list(range(1, 9)))

    async def test_model_limits_are_shared_and_queue_times_out(self):
        first, second = LLMService(), LLMService()
        settings = Settings(llm_concurrency=1, llm_queue_timeout_seconds=.04, llm_request_budget_seconds=2)
        first.settings = second.settings = settings
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def request(**kwargs):
            calls.append(kwargs['model'])
            entered.set()
            await release.wait()
            return 'ok'
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
        task = asyncio.create_task(first._request(client, model='first'))
        try:
            await entered.wait()
            with self.assertRaisesRegex(TimeoutError, '排队'):
                await second._request(client, model='second')
            self.assertEqual(calls, ['first'])
        finally:
            release.set()
            await task
        self.assertEqual(await second._request(client, model='after'), 'ok')

    async def test_explicit_model_capability_overrides_legacy_name_heuristic(self):
        self.assertFalse(LLMConfig(model='gpt-4o', translation_mode='text').has_vision_model())
        self.assertTrue(LLMConfig(model='custom-model', translation_mode='vision').has_vision_model())
        self.assertTrue(LLMConfig(model='gpt-4o').has_vision_model())


class BoundaryTests(unittest.TestCase):
    def test_internal_imports_have_no_cycles(self):
        root = Path(__file__).parents[1] / 'app'
        files = {'app.' + '.'.join(p.relative_to(root).with_suffix('').parts): p
                 for p in root.rglob('*.py') if p.name != '__init__.py'}
        edges = {name: set() for name in files}
        for name, path in files.items():
            tree = ast.parse(path.read_text(encoding='utf8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    targets = [node.module] + [node.module + '.' + a.name for a in node.names]
                    edges[name].update(t for t in targets if t in files)
        visited = set()
        def visit(name, stack):
            self.assertNotIn(name, stack, ' -> '.join(stack + [name]))
            if name in visited:
                return
            for target in edges[name]:
                visit(target, stack + [name])
            visited.add(name)
        for name in edges:
            visit(name, [])

    def test_http_does_not_reach_into_task_storage_or_run_sql(self):
        root = Path(__file__).parents[1] / 'app'
        for path in (root / 'api').glob('*.py'):
            tree = ast.parse(path.read_text(encoding='utf8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'document_agent':
                    self.assertFalse(node.attr.startswith('_'), str(path))
                if isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(node.module, 'sqlalchemy', str(path))
        for name in ('database', 'account_repository', 'object_repository', 'accounts'):
            self.assertNotIn('from fastapi', (root / 'services' / (name + '.py')).read_text(encoding='utf8'))
