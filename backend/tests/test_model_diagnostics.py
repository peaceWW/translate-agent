import asyncio
import unittest
from unittest.mock import AsyncMock, patch
from app.models.schemas import LLMConfig, LayoutBlock, BBox, BlockType
from app.services.llm import LLMService
from app.core.config import Settings
from app.services.layout_strategy import bind_style_library, tag_page_chrome, resolve_compose_plan
from app.services.translation_validation import is_literal
from app.services.translation_prompt import translation_system


class ModelDiagnosticsTests(unittest.TestCase):
    def test_connection_checks_effective_models_and_real_image_input(self):
        service = LLMService()
        service.settings = Settings(_env_file=None)
        cfg = LLMConfig(model='reason', api_key='reason-key', translation_model='translate',
                        translation_api_key='translate-key', translation_base_url='https://translation.example/v1',
                        vision_model='vision', vision_api_key='vision-key', vision_base_url='https://vision.example/v1')
        with patch.object(service, 'chat', AsyncMock(return_value='连接成功')) as text, patch.object(service, 'chat_with_images', AsyncMock(return_value='red')) as vision:
            result = asyncio.run(service.test_connection(cfg))
        self.assertTrue(result['ok'])
        self.assertEqual([call.kwargs['config'].model for call in text.call_args_list], ['deepseek-flash', 'deepseek-flash'])
        self.assertTrue(text.call_args_list[1].kwargs['config'].api_key == service.settings.deepseek_api_key)
        self.assertTrue(vision.call_args.kwargs['config'].api_key == service.settings.deepseek_api_key)
        self.assertTrue(vision.call_args.args[1][0].startswith(b'\x89PNG'))
        self.assertEqual(len(result['checks']), 3)

    def test_partial_failure_and_skipped_vision_are_explicit(self):
        service=LLMService()
        with patch.object(service,'chat',AsyncMock(side_effect=['ok', RuntimeError('failed secret-key')])):
            result=asyncio.run(service.test_connection(LLMConfig(model='mock-text', provider='custom', base_url='http://mock', api_key='secret-key', translation_mode='text')))
        self.assertFalse(result['ok'])
        self.assertEqual(result['checks'][1]['status'],'failed')
        self.assertEqual(result['checks'][2]['status'],'skipped')
        self.assertNotIn('secret-key',str(result))

    def test_footer_detection_never_enables_display_equation_or_symbol(self):
        blocks=[LayoutBlock(source_id=str(i),page=1,type=kind,bbox=BBox(x0=50,y0=740,x1=300,y1=755),
                            text=text,translate=False,protected=True,meta={'page_height':792,'font_size_hint':10})
                for i,(kind,text) in enumerate([(BlockType.FORMULA,'I<sub>pd</sub> = 2RP.\n(15)'),
                                              (BlockType.PARAGRAPH,'C<sub>P</sub>')])]
        tag_page_chrome(blocks)
        self.assertTrue(all(not b.translate and b.protected for b in blocks))
        self.assertTrue(all('chrome' not in b.meta for b in blocks))
        self.assertTrue(is_literal('C<sub>P</sub>'))
        self.assertFalse(is_literal('The capacitor C<sub>P</sub> stores charge.'))

    def test_wrapped_author_prose_overrides_stale_nowrap_style(self):
        block=LayoutBlock(source_id='author',page=1,type=BlockType.PARAGRAPH,
                          bbox=BBox(x0=50,y0=600,x1=300,y1=620),
                          text='The authors are with the Department of Electrical and Computer Engi-\nneering, Example University, Montreal, Canada.',
                          meta={'strategy_id':'keep_breaks','layout_source':'llm','layout_confidence':1,
                                'style':{'locked':True,'strategy_id':'keep_breaks'},'font_size_hint':8})
        self.assertEqual(resolve_compose_plan(block).strategy_id,'body_flow')
        bind_style_library([block])
        self.assertEqual(block.meta['style']['code'],'body')
        self.assertFalse(block.meta['style']['single_line'])

    def test_shared_prompt_preserves_custom_and_complete_information_rule(self):
        prompt=translation_system('JSON only','术语遵循光通信领域')
        self.assertIn('JSON only',prompt)
        self.assertIn('术语遵循光通信领域',prompt)
        self.assertIn('不得为适应版面删减信息',prompt)

    def test_author_sample_pages_recompose_without_retained_prose(self):
        import json
        import tempfile
        from pathlib import Path
        import fitz
        from app.models.schemas import TranslatedBlock
        from app.services.pdf_composer import PDFComposerService
        root=Path(__file__).resolve().parents[2]/'.runtime'/'optical-repro'
        if not (root/'source.pdf').exists():
            self.skipTest('Private reproduction PDF is not committed')
        blocks=[LayoutBlock.model_validate(x) for x in json.loads((root/'layout.json').read_text(encoding='utf-8'))]
        translated=[TranslatedBlock.model_validate(x) for x in json.loads((root/'result.json').read_text(encoding='utf-8'))['blocks']]
        with tempfile.TemporaryDirectory() as tmp:
            for page in (1,5):
                page_blocks=[b for b in blocks if b.page==page]
                tag_page_chrome(page_blocks)
                bind_style_library(page_blocks)
                target=Path(tmp)/f'{page}.pdf'
                report={}
                PDFComposerService().compose_page(root/'source.pdf',target,page,page_blocks,translated,report=report)
                self.assertEqual(report['retained_blocks'],[])
                if page==5:
                    with fitz.open(root/'source.pdf') as src, fitz.open(target) as out:
                        clip=fitz.Rect(402,737,564,753)
                        self.assertEqual(src[4].get_pixmap(clip=clip).samples,out[0].get_pixmap(clip=clip).samples)
