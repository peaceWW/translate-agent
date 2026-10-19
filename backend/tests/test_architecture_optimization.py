"""Behavioral checks for cancellation, persistence and the application boundary."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

import fitz

from app.agents.orchestrator import DocumentAgent
from app.core.config import Settings
from app.models.schemas import DocumentMeta, TranslateRequest, LLMConfig
from app.services.blocking import run_blocking
from app.services.snapshot_writer import SnapshotWriter
from app.services.task_repository import DocumentBusy


class WriterTests(unittest.IsolatedAsyncioTestCase):
    async def test_order_and_frozen_inputs_across_async_and_sync_callers(self):
        writer = SnapshotWriter(4)
        entered, release = threading.Event(), threading.Event()
        written = []

        def first(value):
            entered.set()
            if not release.wait(3):
                raise TimeoutError('test gate')
            written.append(value)

        a = asyncio.create_task(writer.submit(first, {'pages': [1]}))
        await asyncio.to_thread(entered.wait, 2)
        value = {'pages': [2]}
        b = asyncio.create_task(writer.submit(written.append, value))
        await asyncio.sleep(0)
        value['pages'].append(99)
        c = asyncio.create_task(asyncio.to_thread(writer.write, written.append, {'pages': [3]}))
        release.set()
        try:
            await asyncio.gather(a, b, c)
            self.assertEqual(written, [{'pages': [1]}, {'pages': [2]}, {'pages': [3]}])
        finally:
            await writer.close()

    async def test_failure_blocks_queued_success_until_explicit_recovery(self):
        writer = SnapshotWriter(4)
        entered, release = threading.Event(), threading.Event()
        written = []

        def fail():
            entered.set()
            release.wait(3)
            raise OSError('disk failure')

        a = asyncio.create_task(writer.submit(fail))
        await asyncio.to_thread(entered.wait, 2)
        b = asyncio.create_task(writer.submit(written.append, 'must not publish'))
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(a, b, return_exceptions=True)
        self.assertIsInstance(results[0], OSError)
        self.assertIsInstance(results[1], RuntimeError)
        self.assertEqual(written, [])
        writer.recover()
        await writer.submit(written.append, 'recovered')
        self.assertEqual(written, ['recovered'])
        await writer.close()

    async def test_bounded_queue_and_cancellation_drain(self):
        writer = SnapshotWriter(1)
        entered, release = threading.Event(), threading.Event()
        def work():
            entered.set()
            release.wait(3)
        task = asyncio.create_task(writer.submit(work))
        await asyncio.to_thread(entered.wait, 2)
        try:
            with self.assertRaises(DocumentBusy):
                await writer.submit(lambda: None)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await writer.close()
        with self.assertRaises(RuntimeError):
            await writer.submit(lambda: None)


class DocumentOptimizationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.settings = Settings(_env_file=None, data_dir=self.root, storage_backend='local',
                                 upload_translated_to_oss=False)
        self.agent = DocumentAgent(settings=self.settings, load=False)
        self.agent.llm.ensure_available = AsyncMock()
        self.meta = DocumentMeta(doc_id='document', filename='paper.pdf', page_count=1,
                                 created_at='2026-10-16')
        self.agent._docs[self.meta.doc_id] = self.meta
        path = self.agent.source_pdf_path(self.meta.doc_id)
        path.parent.mkdir(parents=True)
        with fitz.open() as pdf:
            pdf.new_page().insert_text((40, 40), 'Example sentence.')
            pdf.save(path)
        self.agent._save_index()

    async def asyncTearDown(self):
        await self.agent.shutdown()
        self.tmp.cleanup()

    async def test_cancel_does_not_release_document_while_native_worker_writes(self):
        entered, release = threading.Event(), threading.Event()
        output = self.root / 'worker-finished'
        def work():
            entered.set()
            release.wait(3)
            output.write_text('finished')
        async def workflow(*args):
            await run_blocking(work)
        with patch.object(self.agent, '_translate_pages', side_effect=workflow):
            run = self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
            task = asyncio.create_task(self.agent.run_translation('document', TranslateRequest(), LLMConfig(), run))
            await asyncio.to_thread(entered.wait, 2)
            try:
                self.agent.stop_translation('document')
                await asyncio.sleep(0)
                self.agent.stop_translation('document')
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                with self.assertRaises(DocumentBusy):
                    self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(output.exists())
        self.assertEqual(self.meta.status, 'failed')
        self.assertFalse(self.meta.output_ready)
        self.assertNotIn('document', self.agent._executing)

    async def test_page_index_failure_rolls_back_visibility_and_restart_is_conservative(self):
        self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
        result = self.agent.get_result('document').model_copy(deep=True)
        page = self.agent.page_pdf_path('document', 1)
        self.agent.composer.copy_page(self.agent.source_pdf_path('document'), page, 1)
        with patch.object(self.agent.store, 'save_index', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                await self.agent.pages.commit_page(result, self.meta, page_number=1, next_page=None, layout=[])
        self.assertEqual(self.meta.completed_pages, [])
        self.assertEqual(self.meta.translated_pages, [])
        self.assertFalse(self.meta.output_ready)
        self.agent.startup()
        self.assertEqual(self.agent.get_meta('document').completed_pages, [])
        self.assertEqual(self.agent.get_meta('document').status, 'failed')

    async def test_duplicate_page_commit_does_not_duplicate_published_pages(self):
        self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
        result = self.agent.get_result('document').model_copy(deep=True)
        self.agent.composer.copy_page(self.agent.source_pdf_path('document'), self.agent.page_pdf_path('document', 1), 1)
        for _ in range(2):
            await self.agent.pages.commit_page(result, self.meta, page_number=1, next_page=None, layout=[])
        self.assertEqual(self.meta.completed_pages, [1])
        self.assertEqual(self.meta.translated_pages, [1])
        self.assertEqual(json.loads(self.agent.store.index_path.read_text(encoding='utf-8'))[0]['completed_pages'], [1])

    async def test_layout_and_result_write_failures_do_not_publish_page(self):
        for method in ('save_layout', 'save_result'):
            with self.subTest(method=method):
                self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
                self.meta = self.agent.get_meta('document')
                result = self.agent.get_result('document').model_copy(deep=True)
                self.agent.composer.copy_page(self.agent.source_pdf_path('document'), self.agent.page_pdf_path('document', 1), 1)
                with patch.object(self.agent.store, method, side_effect=OSError('disk full')):
                    with self.assertRaises(OSError):
                        await self.agent.pages.commit_page(result, self.meta, page_number=1, next_page=None, layout=[])
                self.assertEqual(self.meta.completed_pages, [])
                self.assertFalse(self.meta.output_ready)
                self.agent.startup()
                self.meta = self.agent.get_meta('document')
                self.assertEqual(self.meta.status, 'failed')
                self.assertEqual(self.meta.completed_pages, [])

    async def test_final_index_failure_does_not_publish_completed_result(self):
        self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
        result = self.agent.get_result('document').model_copy(deep=True)
        result.status = 'completed'
        result.output_pdf = str(self.agent.output_pdf_path('document'))
        self.agent.composer.copy_page(self.agent.source_pdf_path('document'), Path(result.output_pdf), 1)
        with patch.object(self.agent.store, 'save_index', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                await self.agent.pages.finish(result, self.meta)
        self.assertFalse(self.meta.output_ready)
        self.assertNotEqual(self.meta.status, 'completed')
        self.assertNotEqual(self.agent.get_result('document').status, 'completed')

    async def test_missing_page_cannot_be_marked_published(self):
        self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
        result = self.agent.get_result('document').model_copy(deep=True)
        with self.assertRaisesRegex(ValueError, 'PDF'):
            await self.agent.pages.commit_page(result, self.meta, page_number=1, next_page=None, layout=[])
        self.assertEqual(self.meta.completed_pages, [])

    async def test_old_result_cannot_publish_into_current_run(self):
        self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
        old = self.agent.get_result('document').model_copy(deep=True)
        self.meta.status = 'failed'
        self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
        with self.assertRaisesRegex(ValueError, '旧运行'):
            await self.agent.pages.commit_page(old, self.meta, page_number=1, next_page=None, layout=[])
        self.assertEqual(self.agent.get_result('document').translation_run_id, self.meta.translation_run_id)

    async def test_application_lifespan_releases_lease_and_rebuilds_lazy_instance(self):
        from app import main
        from app.services.lazy import LazyService
        from app.services.task_repository import WorkspaceLease
        lazy = LazyService(lambda: DocumentAgent(settings=self.settings, load=False))
        with patch.object(main, 'settings', self.settings), \
             patch.object(main.documents, 'document_agent', lazy), \
             patch('app.services.accounts.reset_all_model_configs'):
            for _ in range(2):
                async with main.lifespan(main.app):
                    self.assertIs(main.app.state.document_agent, lazy.resolve())
                    with self.assertRaises(RuntimeError):
                        WorkspaceLease(self.root).acquire()
                self.assertIsNone(lazy._instance)
        lease = WorkspaceLease(self.root)
        lease.acquire()
        lease.release()

    async def test_shutdown_drains_active_native_work_before_closing_writer(self):
        entered, release = threading.Event(), threading.Event()
        def work():
            entered.set()
            release.wait(3)
        async def workflow(*args):
            await run_blocking(work)
        with patch.object(self.agent, '_translate_pages', side_effect=workflow):
            run = self.agent.begin_translation('document', TranslateRequest(), LLMConfig())
            task = self.agent.track_task(asyncio.create_task(
                self.agent.run_translation('document', TranslateRequest(), LLMConfig(), run)))
            await asyncio.to_thread(entered.wait, 2)
            closing = asyncio.create_task(self.agent.shutdown())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertFalse(closing.done())
            release.set()
            await closing
        self.assertTrue(task.cancelled())
        self.assertEqual(self.meta.status, 'failed')
        with self.assertRaises(RuntimeError):
            await self.agent.writer.submit(lambda: None)

    async def test_async_start_reserves_before_copying_retained_pages(self):
        entered, release = threading.Event(), threading.Event()
        original = self.agent.lifecycle.begin_translation
        def begin(*args, **kwargs):
            entered.set()
            release.wait(3)
            return original(*args, **kwargs)
        with patch.object(self.agent.lifecycle, 'begin_translation', side_effect=begin):
            task = asyncio.create_task(self.agent.begin_translation_async('document', TranslateRequest(), LLMConfig()))
            await asyncio.to_thread(entered.wait, 2)
            try:
                with self.assertRaises(DocumentBusy):
                    self.agent.delete_doc('document')
                with self.assertRaises(DocumentBusy):
                    await self.agent.begin_translation_async('document', TranslateRequest(), LLMConfig())
            finally:
                release.set()
            await task
        self.assertEqual(self.meta.status, 'queued')


class ContractAndImportTests(unittest.TestCase):
    def test_frontend_contract_is_current(self):
        script = Path(__file__).parents[2] / 'scripts/generate_contracts.py'
        subprocess.run([sys.executable, str(script), '--check'], check=True, capture_output=True)

    def test_import_does_not_create_data_or_initialize_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / 'not-created'
            env = {**os.environ, 'DATA_DIR': str(data),
                   'DATABASE_URL': 'sqlite:///' + str(Path(tmp) / 'not-created.sqlite3')}
            code = ('from unittest.mock import patch; '
                    'from app.services.database import _engine; '
                    'from app.services import task_repository; '
                    'from pathlib import Path; '
                    'import app.main; import app.agents.orchestrator; '
                    'assert app.agents.orchestrator.document_agent._instance is None')
            subprocess.run([sys.executable, '-c', code], env=env, check=True, capture_output=True)
            self.assertFalse(data.exists())
            self.assertFalse((Path(tmp) / 'not-created.sqlite3').exists())
