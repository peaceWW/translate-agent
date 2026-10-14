"""Regression coverage for measured styles and atomic PDF replacement."""
import asyncio
import json
import tempfile
import unittest
import unicodedata
from pathlib import Path
from unittest.mock import AsyncMock

import fitz

from app.agents.layout_annotator import LayoutAnnotator
from app.models.schemas import BBox, BlockType, LayoutBlock, LLMConfig, TranslatedBlock
from app.services.layout_strategy import apply_annotation, bind_style_library, resolve_compose_plan
from app.services.layout_absorb import apply_semantic_absorbs
from app.services.layout_rebuild import rebind_cached_translations
from app.services.pdf_composer import PDFComposerService, TermsContent, _insert_layout_html
from app.services.pdf_fonts import base_text_css, merge_archives
from app.services.pdf_parser import PDFParserService


def block(sid='a', text='This paragraph describes the circuit operation in detail.', size=12, **meta):
    return LayoutBlock(source_id=sid, page=1, type=BlockType.PARAGRAPH,
        bbox=BBox(x0=72, y0=120, x1=540, y1=170), text=text,
        meta={'font_size_hint': size, 'source_font_size': size, 'align': 'left',
              'layout_role': 'paragraph', 'strategy_id': 'body_flow', **meta})


class StyleContractTests(unittest.TestCase):
    def test_binding_is_idempotent_and_does_not_flatten_headings(self):
        body = block()
        title = block('title', 'Main title', 24, strategy_id='heading', layout_role='title', align='center')
        section = block('section', 'Section', 18, strategy_id='heading', layout_role='section')
        first = bind_style_library([body, title, section])
        for _ in range(3):
            self.assertEqual(bind_style_library([body, title, section]), first)
        self.assertEqual([b.meta['style']['font_size'] for b in [body, title, section]], [12, 24, 18])
        self.assertEqual(title.meta['style']['align'], 'center')

    def test_reclassification_clears_stale_terms_and_toc(self):
        for role, sid in [('terms', 'terms_rows'), ('toc', 'toc_table')]:
            b = block()
            apply_annotation(b, layout_role=role, strategy_id=sid, confidence=1, layout_source='heuristic')
            bind_style_library([b])
            apply_annotation(b, layout_role='paragraph', strategy_id='body_flow', confidence=1, layout_source='llm')
            bind_style_library([b])
            self.assertEqual(resolve_compose_plan(b).strategy_id, 'body_flow')
            self.assertFalse(b.meta.get('terms'))
            self.assertFalse(b.meta.get('toc'))

    def test_low_confidence_is_not_locked(self):
        b = block()
        apply_annotation(b, layout_role='toc', strategy_id='toc_table', confidence=.01, layout_source='llm')
        bind_style_library([b])
        self.assertEqual(resolve_compose_plan(b).strategy_id, 'body_flow')

    def test_annotation_uses_image_and_preserves_terms_heading(self):
        b = block(text='Terms', size=18, bold=True)
        llm = AsyncMock()
        llm.chat_with_images.return_value = json.dumps({'annotations': [{
            'source_id': 'a', 'layout_role': 'short_label', 'strategy_id': 'short_nowrap', 'confidence': 1,
        }]})
        image = Path('page.png')
        asyncio.run(LayoutAnnotator(llm).annotate_page([b], config=LLMConfig(model='qwen-vl-max'), image_path=image))
        llm.chat.assert_not_called()
        self.assertEqual(llm.chat_with_images.call_args.args[1], [image])
        self.assertEqual(b.meta['style']['font_size'], 18)
        self.assertEqual(b.meta['strategy_id'], 'heading')

    def test_glossary_column_geometry_is_independent_of_key_length(self):
        with fitz.open() as doc:
            page = doc.new_page()
            for i, key in enumerate(['AB', 'RMB', 'QoR']):
                spare, scale = _insert_layout_html(page, fitz.Rect(72, 100 + i*40, 540, 138+i*40),
                    TermsContent([(key, 'Definition')], 72),
                    css=base_text_css(12, line_height=1.15, bold=False, align='left'),
                    scale_low=1, archive=merge_archives())
                self.assertGreaterEqual(spare, 0)
                self.assertEqual(scale, 1)
            words = page.get_text('words')
            starts = [w[0] for w in words if unicodedata.normalize('NFKC', w[4]) == 'Definition']
            self.assertEqual(len(starts), 3)
            self.assertLess(max(starts)-min(starts), .01)
            self.assertAlmostEqual(starts[0], 145, delta=.2)

    def test_independent_translation_halves_are_both_preserved(self):
        a = block(text='Since gm ∝ √')
        a.bbox = BBox(x0=50, y0=100, x1=280, y1=160)
        b = block('b', 'Id, the power is reduced to 1/4.')
        b.bbox = BBox(x0=50, y0=160, x1=280, y1=220)
        ts = [TranslatedBlock(source_id=x.source_id, page=1, type=x.type,
              source_text=x.text, translated_text=t, translate=True)
              for x, t in [(a, '由于 gm ∝ √'), (b, 'Id，功耗降低至四分之一。')]]
        merged = apply_semantic_absorbs([a, b], ts)[0].translated_text
        self.assertIn('由于', merged)
        self.assertIn('四分之一', merged)
        ts[0].translated_text = '[翻译失败: failed]'
        self.assertFalse(any(t.translated_text.startswith('[MERGED_INTO:')
                             for t in apply_semantic_absorbs([a, b], ts)))

    def test_failed_host_does_not_erase_merged_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((72, 130), 'Host')
                page.insert_text((200, 130), 'Member')
                doc.save(root/'source.pdf')
            host = block(text='Host Member')
            member = block('b', 'Member', merge_into='a')
            member.bbox = BBox(x0=200, y0=118, x1=250, y1=135)
            member.translate = False
            failed = TranslatedBlock(source_id='a', page=1, type=host.type,
                source_text=host.text, translated_text='[翻译失败: failed]', translate=True)
            report = {}
            PDFComposerService().compose(root/'source.pdf', root/'out.pdf', [host, member], [failed], report=report)
            with fitz.open(root/'out.pdf') as doc:
                self.assertIn('Member', doc[0].get_text())
                self.assertIn('Host', doc[0].get_text())

    def test_parser_preserves_heading_and_splits_footer_page_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=612, height=792)
                page.insert_text((72, 300), 'Terms', fontsize=18, fontname='hebo')
                page.insert_text((72, 730), 'Copyright 2023 Company', fontsize=8)
                page.insert_text((506, 730), 'Page 4', fontsize=12)
                doc.save(path)
            blocks = PDFParserService().parse(path)
            terms = next(b for b in blocks if b.text == 'Terms')
            number = next(b for b in blocks if b.text == 'Page 4')
            footer = next(b for b in blocks if b.text.startswith('Copyright'))
            self.assertEqual(terms.type, BlockType.SECTION)
            self.assertEqual(number.type, BlockType.PAGE_NUMBER)
            self.assertFalse(number.translate)
            self.assertEqual(footer.meta['source_font_size'], 8)

    def test_cached_merge_marker_is_remapped_to_fresh_ids(self):
        a, b = block('old-a', 'First'), block('old-b', 'Second')
        b.bbox.y0, b.bbox.y1 = 180, 210
        fresh = [a.model_copy(deep=True), b.model_copy(deep=True)]
        fresh[0].source_id, fresh[1].source_id = 'new-a', 'new-b'
        cached = [TranslatedBlock(source_id=x.source_id, page=1, type=x.type,
                  source_text=x.text, translated_text=t, translate=True)
                  for x, t in [(a, '第一部分和第二部分'), (b, '[MERGED_INTO:old-a]')]]
        result = rebind_cached_translations(fresh, [a, b], cached)
        self.assertEqual(result[1].translated_text, '[MERGED_INTO:new-a]')


class VirtuosoFixtureTests(unittest.TestCase):
    def test_cached_sample_geometry_and_actual_fonts(self):
        root = Path(__file__).resolve().parents[1]/'data/docs/4b31edf261294236be873af8389ea496'
        if not (root/'source.pdf').exists():
            self.skipTest('Local user sample is not part of the repository')
        cache_root = root/'before-style-v22' if (root/'before-style-v22').exists() else root
        old = [LayoutBlock(**b) for b in json.loads((cache_root/'layout.json').read_text(encoding='utf8'))]
        cached = [TranslatedBlock(**t) for t in json.loads((cache_root/'result.json').read_text(encoding='utf8'))['blocks']]
        fresh = PDFParserService().parse(root/'source.pdf')
        LayoutAnnotator().annotate_page_heuristic(fresh)
        translated = rebind_cached_translations(fresh, old, cached)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/'out.pdf'
            report = {}
            PDFComposerService().compose(root/'source.pdf', out, fresh, translated, report=report)
            self.assertEqual(len(report['retained_blocks']), 1)
            self.assertIn('疑似漏译', report['retained_blocks'][0]['reason'])
            with fitz.open(out) as doc:
                spans = [s for b in doc[0].get_text('dict')['blocks'] if b['type'] == 0
                         for line in b['lines'] for s in line['spans'] if s['text'].strip()]
                for label in ['目的', '受众', '术语']:
                    span = next(s for s in spans if s['text'] == label)
                    self.assertAlmostEqual(span['size'], 18, delta=.05)
                    self.assertAlmostEqual(span['origin'][0], 73, delta=.1)
                body = next(s for s in spans if s['text'].startswith('本文档旨在'))
                self.assertAlmostEqual(body['size'], 12, delta=.05)
                for label in ['标注浏览器', '布线助手', '布线约束管理器', '结果质量']:
                    span = next(s for s in spans if s['text'] == label)
                    self.assertAlmostEqual(span['origin'][0], 145.02, delta=.1)
                number = next(s for s in spans if s['text'].strip() == 'Page 4')
                self.assertAlmostEqual(number['origin'][0], 506.4, delta=.1)
                self.assertAlmostEqual(number['size'], 12, delta=.05)
                self.assertIn('RAK', ' '.join(s['text'] for s in spans))
                self.assertEqual(next(x for x in report['block_outcomes'] if x['source_id'] == report['retained_blocks'][0]['source_id'])['translation_status'], 'unchanged_suspected')
