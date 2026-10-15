import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock, Mock
from types import SimpleNamespace
import fitz
from fastapi import HTTPException
from app.agents.orchestrator import DocumentAgent
from app.api import documents
from app.core.config import Settings
from app.models.schemas import BBox, BlockType, DocumentMeta, LayoutBlock, LLMConfig, TranslateRequest, TranslatedBlock


class IncrementalTranslationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path('tests').resolve())
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(data_dir=Path(self.tmp.name))
        with patch('app.agents.orchestrator.get_settings', return_value=self.settings):
            self.agent = DocumentAgent()
        self.doc_id = 'incremental-test'
        self.agent._doc_dir(self.doc_id).mkdir(parents=True)
        self.blocks = []
        with fitz.open() as doc:
            for number in range(1, 4):
                page = doc.new_page(width=400, height=500)
                page.insert_text((30, 50), f'Source paragraph page {number}', fontsize=12)
                self.blocks.append(LayoutBlock(source_id=f'p{number}',page=number,
                    type=BlockType.PARAGRAPH if number < 3 else BlockType.FORMULA,
                    bbox=BBox(x0=30,y0=30,x1=340,y1=70),text=f'Source paragraph page {number}',
                    translate=number < 3))
            doc.save(self.agent.source_pdf_path(self.doc_id))
        self.agent._docs[self.doc_id] = DocumentMeta(doc_id=self.doc_id, filename='paper.pdf',
            page_count=3, created_at='2026-09-17T00:00:00Z')
        self.agent.parser = SimpleNamespace(parse=Mock(side_effect=lambda *a, **kw: [
            b.model_copy(deep=True) for b in self.blocks if kw.get("pages") is None or b.page in kw["pages"]]))
        self.agent.layout_annotator = SimpleNamespace(annotate_page=AsyncMock(return_value={}))
        self.entered_second = asyncio.Event()
        self.continue_second = asyncio.Event()
        self.fail_second = False

        async def translate(block, **kwargs):
            if block.page == 2:
                self.entered_second.set()
                await self.continue_second.wait()
                if self.fail_second:
                    raise RuntimeError('model unavailable on page 2')
            return TranslatedBlock(source_id=block.source_id,page=block.page,type=block.type,
                source_text=block.text,translated_text=f'第 {block.page} 页的译文段落',translate=True)
        self.agent.translator = SimpleNamespace(translate_block=translate)
        async def structured(blocks, **kwargs):
            return [await translate(b) if b.translate else TranslatedBlock(
                source_id=b.source_id, page=b.page, type=b.type, source_text=b.text,
                translated_text=b.text, translate=False) for b in blocks]
        self.agent.structured = SimpleNamespace(translate_page_units=structured)

    async def begin(self):
        task = asyncio.create_task(self.agent.run_translation(self.doc_id, TranslateRequest(), LLMConfig(model='mock-text', provider='custom', base_url='http://mock')))
        try:
            await asyncio.wait_for(self.entered_second.wait(), 10)
            async def published():
                while self.agent.get_meta(self.doc_id).completed_pages != [1]:
                    if task.done():
                        await task
                    await asyncio.sleep(.01)
            await asyncio.wait_for(published(), 10)
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        self.addAsyncCleanup(self.finish_task, task)
        return task

    async def finish_task(self, task):
        self.continue_second.set()
        await asyncio.gather(task, return_exceptions=True)

    async def test_page_is_readable_while_next_page_is_still_translating(self):
        task = await self.begin()
        meta = self.agent.get_meta(self.doc_id)
        self.assertEqual(meta.completed_pages, [1])
        self.assertEqual(meta.current_page, 2)
        self.assertFalse(meta.output_ready)
        self.assertFalse(task.done())
        with patch.object(documents, 'document_agent', self.agent):
            response = documents.preview_page(self.doc_id, 1, 'target', 1.0, meta.translation_run_id)
            self.assertTrue(response.body.startswith(b'\x89PNG'))
            state = await documents.get_document(self.doc_id)
            self.assertEqual([b.page for b in state['result'].blocks], [1])
            with self.assertRaises(HTTPException):
                documents.preview_page(self.doc_id, 2, 'target', 1.0)
            with self.assertRaises(HTTPException):
                await documents.download_translated(self.doc_id)
        self.continue_second.set()
        await task
        self.assertEqual(meta.completed_pages, [1, 2, 3])
        self.assertTrue(meta.output_ready)
        with patch.object(documents, 'document_agent', self.agent):
            before = await documents.get_progress(self.doc_id)
            self.assertNotIn('result', before)
            self.assertEqual(before['meta'].completed_pages, [1, 2, 3])
            response = await documents.download_translated(self.doc_id)
            self.assertEqual(response.headers['content-disposition'], 'attachment; filename="paper_chinese.pdf"')
            meta.filename = '论文.最终版.PDF'
            response = await documents.download_translated(self.doc_id)
            from urllib.parse import unquote
            self.assertIn('论文.最终版_chinese.pdf', unquote(response.headers['content-disposition']))
            meta.filename = r'C:\upload\paper.pdf'
            response = await documents.download_translated(self.doc_id)
            self.assertEqual(response.headers['content-disposition'], 'attachment; filename="paper_chinese.pdf"')
        # The blank/protected page is also published, without a model request.
        with fitz.open(self.agent.output_pdf_path(self.doc_id)) as complete:
            self.assertEqual(len(complete), 3)
            for index in range(3):
                with fitz.open(self.agent.page_pdf_path(self.doc_id, index+1)) as single:
                    self.assertEqual(complete[index].get_pixmap().samples, single[0].get_pixmap().samples)

    async def test_failure_preserves_pages_and_retry_invalidates_old_generation(self):
        self.fail_second = True
        task = await self.begin()
        old_run = self.agent.get_meta(self.doc_id).translation_run_id
        self.continue_second.set()
        with self.assertRaises(RuntimeError):
            await task
        meta = self.agent.get_meta(self.doc_id)
        self.assertEqual(meta.status, 'failed')
        self.assertEqual(meta.completed_pages, [1])
        with patch('app.agents.orchestrator.get_settings', return_value=self.settings):
            recovered = DocumentAgent()
        self.assertEqual(recovered.get_meta(self.doc_id).completed_pages, [1])
        with patch.object(documents, 'document_agent', recovered):
            self.assertEqual(documents.preview_page(self.doc_id, 1, 'target', 1.0).status_code, 200)
        self.agent.begin_translation(self.doc_id, TranslateRequest(), LLMConfig(model='mock-text', provider='custom', base_url='http://mock'))
        self.assertNotEqual(meta.translation_run_id, old_run)
        self.assertEqual(meta.completed_pages, [])
        self.assertEqual([b.page for b in self.agent.get_result(self.doc_id).blocks], [1])
        with patch.object(documents, 'document_agent', self.agent):
            with self.assertRaises(HTTPException) as changed:
                documents.preview_page(self.doc_id, 1, 'target', 1.0, old_run)
            self.assertEqual(changed.exception.status_code, 409)
            self.assertEqual(documents.preview_page(self.doc_id, 1, 'target', 1.0, meta.translation_run_id).status_code, 200)

    async def test_layout_failure_does_not_publish_that_page(self):
        original = self.agent.composer.compose_page
        def compose(*args, **kwargs):
            if args[2] == 2:
                raise ValueError('layout rejected')
            return original(*args, **kwargs)
        self.agent.composer.compose_page = compose
        task = await self.begin()
        self.continue_second.set()
        # 单页排版失败：该页不发布、不并入结果，但任务继续并正常完成。
        result = await task
        self.assertEqual(self.agent.get_meta(self.doc_id).status, 'completed')
        self.assertEqual(self.agent.get_meta(self.doc_id).completed_pages, [1, 3])
        self.assertEqual([b.page for b in self.agent.get_result(self.doc_id).blocks], [1, 3])
        self.assertEqual([entry['page'] for entry in result.layout_report['page_failures']], [2])
        self.assertIn('layout rejected', result.layout_report['page_failures'][0]['reason'])
        self.assertTrue(self.agent.get_meta(self.doc_id).output_ready)

    async def test_repair_only_reuses_valid_blocks_and_retries_unchanged(self):
        self.continue_second.set()
        result = await self.agent.run_translation(self.doc_id, TranslateRequest(), LLMConfig(model='mock-text', provider='custom', base_url='http://mock'))
        result.blocks[1].translated_text = result.blocks[1].source_text
        self.agent._save_result(result)
        called = []
        original = self.agent.structured.translate_page_units
        async def track(blocks, **kwargs):
            called.extend(b.source_id for b in blocks if b.translate)
            return await original(blocks, **kwargs)
        self.agent.structured.translate_page_units = track
        repaired = await self.agent.run_translation(self.doc_id, TranslateRequest(repair_only=True), LLMConfig(model='mock-text', provider='custom', base_url='http://mock'))
        self.assertEqual(called, ['p2'])
        self.assertEqual(len(repaired.blocks), 3)
        self.assertEqual(repaired.blocks[1].qa['translation_status'], 'translated')
        self.assertTrue((self.agent._doc_dir(self.doc_id) / 'runs' / repaired.translation_run_id / 'retry-source.json').exists())

    async def test_unchanged_vision_output_enters_text_fallback(self):
        self.continue_second.set()
        async def echo(blocks, *args, **kwargs):
            return [TranslatedBlock(source_id=b.source_id,page=b.page,type=b.type,
                source_text=b.text,translated_text=b.text,translate=b.translate,qa={'vision': True}) for b in blocks]
        self.agent.vision = SimpleNamespace(translate_page=echo)
        result = await self.agent.run_translation(self.doc_id, TranslateRequest(), LLMConfig(vision_model='mock-vision'))
        self.assertEqual(result.layout_report['text_fallbacks'], 2)
        self.assertTrue(all(b.qa['translation_status'] == 'translated' for b in result.blocks if b.translate))
        self.assertEqual(len({b.source_id for b in result.blocks}), 3)

    async def test_repeated_headers_use_validated_cache_with_new_ids(self):
        self.settings.page_concurrency = 1
        self.continue_second.set()
        for b in self.blocks[:2]:
            b.text = 'Routing Assistant User Guide'
            b.meta['chrome'] = 'header'
        calls = []
        original = self.agent.structured.translate_page_units
        async def track(blocks, **kwargs):
            calls.extend(b.source_id for b in blocks if b.translate)
            return await original(blocks, **kwargs)
        self.agent.structured.translate_page_units = track
        result = await self.agent.run_translation(self.doc_id, TranslateRequest(), LLMConfig(model='mock-text', provider='custom', base_url='http://mock'))
        self.assertEqual(calls, ['p1'])
        self.assertEqual(result.blocks[1].source_id, 'p2')
        self.assertEqual(result.blocks[1].page, 2)
        self.assertTrue(result.blocks[1].qa['cached_translation'])
        self.assertEqual(result.blocks[0].translated_text, result.blocks[1].translated_text)

    async def test_selected_pages_skip_models_and_preserve_unselected_pixels(self):
        calls=[]
        original=self.agent.structured.translate_page_units
        async def track(blocks, **kwargs):
            calls.extend(b.page for b in blocks if b.translate)
            return await original(blocks, **kwargs)
        self.agent.structured.translate_page_units=track
        await self.agent.run_translation(self.doc_id, TranslateRequest(pages=[1]), LLMConfig(model='mock-text', provider='custom', base_url='http://mock'))
        self.assertEqual(calls,[1])
        self.assertEqual(self.agent.get_meta(self.doc_id).completed_pages, [1])
        self.assertFalse(self.agent.page_pdf_path(self.doc_id, 2).exists())
        self.assertFalse(self.agent.page_pdf_path(self.doc_id, 3).exists())
        self.assertEqual(self.agent.parser.parse.call_count, 1)
        self.assertEqual(self.agent.parser.parse.call_args.kwargs["pages"], [1])
        self.assertFalse(self.entered_second.is_set())
        with fitz.open(self.agent.source_pdf_path(self.doc_id)) as source, fitz.open(self.agent.output_pdf_path(self.doc_id)) as target:
            self.assertEqual(len(target),3)
            for page in (1,2):
                self.assertEqual(source[page].get_pixmap().samples,target[page].get_pixmap().samples)

    async def test_unselected_preview_is_source_before_any_translation_completes(self):
        run = self.agent.begin_translation(self.doc_id, TranslateRequest(pages=[2]), LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        with patch.object(documents, 'document_agent', self.agent):
            for status in ('queued', 'translating', 'failed'):
                self.agent.get_meta(self.doc_id).status = status
                original = documents.preview_page(self.doc_id, 1, 'source', 1.0)
                preview = documents.preview_page(self.doc_id, 1, 'target', 1.0, run)
                self.assertEqual(preview.body, original.body)
                with self.assertRaises(HTTPException):
                    documents.preview_page(self.doc_id, 2, 'target', 1.0, run)

    async def test_nonconsecutive_selection_only_composes_selected_pages(self):
        compose = self.agent.composer.compose_page
        with patch.object(self.agent.composer, 'compose_page', wraps=compose) as tracked:
            result = await self.agent.run_translation(self.doc_id, TranslateRequest(pages=[3, 1]),
                LLMConfig(model='mock-text', provider='custom', base_url='http://mock'))
        self.assertEqual([call.args[2] for call in tracked.call_args_list], [1, 3])
        self.assertEqual(self.agent.get_meta(self.doc_id).completed_pages, [1, 3])
        self.assertEqual(result.layout_report['page_count'], 2)
        self.assertFalse(self.entered_second.is_set())
        with fitz.open(self.agent.source_pdf_path(self.doc_id)) as source, fitz.open(self.agent.output_pdf_path(self.doc_id)) as target:
            self.assertEqual(len(target), 3)
            self.assertEqual(source[1].get_pixmap().samples, target[1].get_pixmap().samples)
            for number in (1, 3):
                with fitz.open(self.agent.page_pdf_path(self.doc_id, number)) as single:
                    self.assertEqual(target[number-1].get_pixmap().samples, single[0].get_pixmap().samples)

    async def test_local_output_upload_failure_can_retry_without_translation(self):
        from unittest.mock import MagicMock
        self.settings.upload_translated_to_oss = True
        self.settings.s3_endpoint_url = 'http://oss.test'
        self.settings.s3_access_key = 'test'
        self.settings.s3_secret_key = 'test'
        engine = MagicMock()
        engine.connect.return_value.__enter__.return_value.execute.return_value.scalar.return_value = 'owner'
        with patch('app.services.accounts.engine', return_value=engine), patch.object(self.agent.object_files, 'put', side_effect=OSError('offline')):
            await self.agent.run_translation(self.doc_id, TranslateRequest(pages=[1]),
                LLMConfig(model='mock-text', provider='custom', base_url='http://mock'))
        meta = self.agent.get_meta(self.doc_id)
        self.assertEqual(meta.status, 'completed')
        self.assertTrue(meta.output_ready)
        self.assertEqual(meta.oss_upload_status, 'failed')
        before = self.agent.output_pdf_path(self.doc_id).read_bytes()
        with patch('app.services.accounts.engine', return_value=engine), patch.object(self.agent.object_files, 'put', return_value={'object_key': 'users/owner/doc/translated.pdf'}) as put:
            self.agent.upload_translated(self.doc_id)
        self.assertEqual(meta.oss_upload_status, 'uploaded')
        self.assertEqual(put.call_args.args[3], before)
        self.assertEqual(put.call_args.kwargs['kind'], 'translated')
        self.assertEqual(self.agent.output_pdf_path(self.doc_id).read_bytes(), before)

    async def test_pending_translation_cannot_upload_old_output(self):
        self.agent.begin_translation(self.doc_id, TranslateRequest(pages=[1]), LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        with patch.object(self.agent.object_files, 'put') as put:
            with self.assertRaises(ValueError):
                self.agent.upload_translated(self.doc_id)
            put.assert_not_called()
    async def test_failed_selected_page_loads_neighbors_only_for_repair(self):
        self.continue_second.set()
        self.fail_second = True
        async def failed(blocks, **kwargs):
            return [TranslatedBlock(source_id=b.source_id, page=b.page, type=b.type,
                source_text=b.text, translated_text='[翻译失败: simulated]', translate=True) for b in blocks]
        self.agent.structured.translate_page_units = failed
        self.agent.page_repair = SimpleNamespace(repair_page=AsyncMock(
            side_effect=lambda blocks, results, **kwargs: (results, 0)))
        await self.agent.run_translation(self.doc_id, TranslateRequest(pages=[2]), LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        self.assertEqual([call.kwargs['pages'] for call in self.agent.parser.parse.call_args_list],
                         [[2], [1, 3]])
        context = self.agent.page_repair.repair_page.call_args.kwargs
        self.assertEqual([b.page for b in context['prev_blocks']], [1])
        self.assertEqual([b.page for b in context['next_blocks']], [3])
        self.assertEqual({b.page for b in self.agent.get_layout(self.doc_id)}, {2})
        self.assertEqual({b.page for b in self.agent.get_result(self.doc_id).blocks}, {2})

    async def test_incremental_selection_retains_pages_and_retries_only_selection(self):
        self.continue_second.set()
        calls=[]
        original=self.agent.structured.translate_page_units
        async def track(blocks, **kwargs):
            calls.extend(b.page for b in blocks if b.translate)
            return await original(blocks, **kwargs)
        self.agent.structured.translate_page_units=track
        await self.agent.run_translation(self.doc_id, TranslateRequest(pages=[1]), LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        meta=self.agent.get_meta(self.doc_id)
        self.assertEqual(meta.completed_pages,[1])
        self.assertEqual(meta.translated_pages,[1])
        with fitz.open(self.agent.output_pdf_path(self.doc_id)) as doc:
            original_translation=doc[0].get_pixmap().samples
        run=self.agent.begin_translation(self.doc_id,TranslateRequest(pages=[2]),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        self.assertEqual(meta.completed_pages,[])
        self.assertEqual(meta.translated_pages,[1])
        with patch.object(documents,'document_agent',self.agent):
            self.assertEqual(documents.preview_page(self.doc_id,1,'target',1.0,run).status_code,200)
            source=documents.preview_page(self.doc_id,3,'source',1.0)
            target=documents.preview_page(self.doc_id,3,'target',1.0,run)
            self.assertEqual(source.body,target.body)
        await self.agent.run_translation(self.doc_id,TranslateRequest(pages=[2]),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'),run_id=run)
        self.assertEqual(calls,[1,2])
        self.assertEqual(meta.completed_pages,[2])
        self.assertEqual(meta.translated_pages,[1,2])
        self.assertEqual([b.page for b in self.agent.get_result(self.doc_id).blocks],[1,2])
        with fitz.open(self.agent.output_pdf_path(self.doc_id)) as doc:
            self.assertEqual(original_translation,doc[0].get_pixmap().samples)
            second_translation=doc[1].get_pixmap().samples
        await self.agent.run_translation(self.doc_id,TranslateRequest(pages=[1]),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        self.assertEqual(calls,[1,2,1])
        with fitz.open(self.agent.output_pdf_path(self.doc_id)) as doc:
            self.assertEqual(second_translation,doc[1].get_pixmap().samples)
        with patch('app.agents.orchestrator.get_settings',return_value=self.settings):
            recovered=DocumentAgent()
        self.assertEqual(recovered.get_meta(self.doc_id).translated_pages,[1,2])

    async def test_failed_retranslation_keeps_previous_page(self):
        await self.agent.run_translation(self.doc_id,TranslateRequest(pages=[1]),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        previous=self.agent.page_pdf_path(self.doc_id,1).read_bytes()
        run=self.agent.begin_translation(self.doc_id,TranslateRequest(pages=[1]),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        with fitz.open(stream=previous,filetype='pdf') as old, fitz.open(self.agent.page_pdf_path(self.doc_id,1)) as current:
            self.assertEqual(old[0].get_pixmap().samples,current[0].get_pixmap().samples)
        # 单页排版失败不再中断整个任务：跳过该页、保留旧译文，任务正常完成。
        with patch.object(self.agent.composer,'compose_page',side_effect=ValueError('layout rejected')):
            result=await self.agent.run_translation(self.doc_id,TranslateRequest(pages=[1]),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'),run_id=run)
        self.assertEqual(result.status,'completed')
        self.assertEqual([entry['page'] for entry in result.layout_report['page_failures']],[1])
        self.assertIn('layout rejected',result.layout_report['page_failures'][0]['reason'])
        self.assertFalse(result.qa.overall_pass)
        self.assertIn('排版校验未通过',result.message)
        self.assertEqual(self.agent.get_meta(self.doc_id).translated_pages,[1])
        self.assertEqual(self.agent.get_meta(self.doc_id).completed_pages,[])
        with patch.object(documents,'document_agent',self.agent):
            self.assertEqual(documents.preview_page(self.doc_id,1,'target',1.0,run).status_code,200)

    async def test_page_compose_failure_skips_page_and_continues_remaining_pages(self):
        self.continue_second.set()  # fixture 的 page-2 翻译 mock 在等这个事件
        real=self.agent.composer.compose_page
        def flaky(source_pdf,output_pdf,page_number,*args,**kwargs):
            if page_number==1:
                raise ValueError('保护区差异超阈值')
            return real(source_pdf,output_pdf,page_number,*args,**kwargs)
        with patch.object(self.agent.composer,'compose_page',side_effect=flaky):
            result=await self.agent.run_translation(self.doc_id,TranslateRequest(),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        meta=self.agent.get_meta(self.doc_id)
        # 任务整体完成，失败页被跳过，其余页正常发布。
        self.assertEqual(meta.status,'completed')
        self.assertNotIn(1,meta.translated_pages)
        self.assertNotIn(1,meta.completed_pages)
        self.assertIn(2,meta.translated_pages)
        self.assertEqual([entry['page'] for entry in result.layout_report['page_failures']],[1])
        self.assertIn('保护区差异超阈值',result.layout_report['page_failures'][0]['reason'])
        self.assertFalse(result.qa.overall_pass)
        self.assertIn('排版校验未通过',result.message)
        self.assertTrue(any('排版校验未通过已跳过' in detail for detail in result.qa.details))
        # 输出全文中失败页保留原文。
        with fitz.open(self.agent.source_pdf_path(self.doc_id)) as source, \
             fitz.open(self.agent.output_pdf_path(self.doc_id)) as output:
            self.assertEqual(source[0].get_pixmap().samples,output[0].get_pixmap().samples)

    async def test_legacy_page_metadata_uses_selection_not_document_length(self):
        import json
        await self.agent.run_translation(self.doc_id,TranslateRequest(pages=[1]),LLMConfig(model='mock-text', provider='custom', base_url='http://mock', translation_mode='text'))
        index=self.agent._index_path()
        records=json.loads(index.read_text(encoding='utf-8'))
        records[0].pop('translated_pages')
        records[0]['completed_pages']=[1,2,3]
        index.write_text(json.dumps(records),encoding='utf-8')
        with patch('app.agents.orchestrator.get_settings',return_value=self.settings):
            recovered=DocumentAgent()
        self.assertEqual(recovered.get_meta(self.doc_id).translated_pages,[1])
        self.assertEqual(recovered.get_meta(self.doc_id).completed_pages,[1])


if __name__ == '__main__':
    unittest.main()
