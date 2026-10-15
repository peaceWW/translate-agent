import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fitz

from app.agents.vision_translator import VisionTranslationAgent
from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock, LLMConfig
from app.services.translation_validation import translation_issue, validate_page, validate_result
from app.services.math_layout import translated_html, apply_inline_styles
from app.services.pdf_fonts import base_text_css, merge_archives, measured_text_width
from app.services.pdf_parser import PDFParserService
from app.services.pdf_composer import PDFComposerService
from app.agents.layout_annotator import LayoutAnnotator
from app.services.toc_layout import toc_content, insert_toc
from app.services.layout_strategy import looks_like_terms_text, bind_style_library, parse_terms_entries


def block(text='Close the RCM.', **kwargs):
    return LayoutBlock(source_id='p', page=1, type=BlockType.PARAGRAPH,
                       bbox=BBox(x0=40, y0=40, x1=360, y1=80), text=text, **kwargs)


class CoverageTests(unittest.TestCase):
    def test_prose_and_headers_cannot_pass_as_unchanged_english(self):
        for text in ['Close the RCM.', 'Purpose', 'PURPOSE', 'SUPPORT', 'Virtuoso APR- Chip Assembly Routing for Mature Nodes: RAK']:
            self.assertIn('疑似漏译', translation_issue(text, text))

    def test_explicit_literals_are_preserved(self):
        for text in ['https://support.cadence.com', './run.sh', 'RCC', 'Page 4', 'Virtuoso']:
            self.assertIsNone(translation_issue(text, text))
        self.assertIsNone(translation_issue('Close the RCM.', '关闭 RCM。'))
        self.assertIsNone(translation_issue('关闭 RCM。', 'Close the RCM.', 'en'))

    def test_icon_missing_duplicate_unknown_or_template_is_rejected(self):
        for translated in ['点击图标。', '点击[[ICON:n]]', '点击[[ICON:1]]', '点击[[ICON:0]][[ICON:0]]']:
            self.assertIn('图标', translation_issue('Click [[ICON:0]].', translated))
        self.assertIsNone(translation_issue('Click [[ICON:0]].', '点击[[ICON:0]]。'))

    def test_validation_uses_layout_source_and_reports_missing_ids(self):
        b = block()
        bad = TranslatedBlock(source_id='p', page=1, type=b.type,
                              source_text='RCC', translated_text='RCC', translate=True)
        result = validate_result(b, bad, 'zh')
        self.assertEqual(result.qa['translation_status'], 'unchanged_suspected')
        self.assertTrue(result.translated_text.startswith('[翻译失败:'))
        self.assertEqual(validate_page([b], [], 'zh')[0].qa['translation_status'], 'failed')

    def test_vision_nonempty_english_is_a_failure_for_fallback(self):
        b = block()
        llm = SimpleNamespace(chat_with_images=AsyncMock(return_value=json.dumps({
            'translations': [{'source_id': 'p', 'translation': b.text}]})))
        # Use the actual vision response path, independent of image transport.
        result = asyncio.run(VisionTranslationAgent(llm).translate_page(
            [b], Path('unused.png'), source_lang='en', target_lang='zh', config=LLMConfig()))
        self.assertTrue(result[0].translated_text.startswith('[翻译失败:'))
        self.assertIn('疑似漏译', result[0].translated_text)
        llm.chat_with_images.assert_awaited_once()

    def test_missing_icon_resource_is_not_silently_dropped(self):
        with self.assertRaises(ValueError):
            translated_html('点击[[ICON:0]]', 12, inline_icons=[])
        with self.assertRaises(ValueError):
            translated_html('点击[[ICON:n]]', 12, inline_icons=[{'id': 0}])

    def test_action_emphasis_is_local(self):
        html = apply_inline_styles('操作 5：在 Setup 中启用 Cut keepouts。', [
            {'text': 'Action 5:', 'bold': True, 'color': 0xff0000},
            {'text': 'Setup', 'bold': True, 'color': 0},
        ])
        self.assertIn('color:#ff0000;font-weight:bold">操作 5：</span>在', html)
        self.assertIn('font-weight:bold">Setup</span>', html)
        self.assertTrue(html.endswith('中启用 Cut keepouts。'))

    def test_action_sentence_with_acronyms_is_not_a_glossary(self):
        text = 'Action 10: Run the RCC. To open it using the RCM, click the Check Constraints icon ([[ICON:0]]).'
        b = block(text)
        b.meta.update(strategy_id='terms_rows', layout_role='terms', terms=True,
                      layout_source='llm', layout_confidence=.99)
        self.assertFalse(looks_like_terms_text(text))
        self.assertEqual(parse_terms_entries('操作 10：运行 RCC。在 RCM 中点击图标。'), [])
        bind_style_library([b])
        self.assertEqual(b.meta['style']['strategy_id'], 'body_flow')

    def test_toc_rows_preserve_indentation_page_numbers_and_alignment(self):
        b = block('Purpose........4\n1.1 Setup........12')
        b.meta['line_rects'] = [[40, 40, 360, 55], [52, 60, 360, 75]]
        content = toc_content('目的........4\n1.1 设置........12', b)
        self.assertEqual(content.rows[1][2], 12)
        with self.assertRaises(ValueError):
            toc_content('目的........5\n1.1 设置........12', b)
        with fitz.open() as doc:
            page = doc.new_page(width=400, height=200)
            spare, scale = insert_toc(page, fitz.Rect(40, 40, 360, 80), content,
                                     css=base_text_css(12, line_height=1, bold=False, align='left'), archive=merge_archives())
            self.assertGreaterEqual(spare, 0)
            spans = [s for x in page.get_text('dict')['blocks'] for l in x.get('lines', []) for s in l['spans']]
            pages = [s for s in spans if s['text'] in {'4', '12'}]
            self.assertEqual(len(pages), 2)
            self.assertAlmostEqual(pages[0]['bbox'][2], pages[1]['bbox'][2], delta=.2)

    def test_song_metrics_match_actual_pdf_font(self):
        with fitz.open() as doc:
            page = doc.new_page(width=400, height=200)
            text = '中文目录'
            page.insert_htmlbox(fitz.Rect(20, 20, 380, 80), text,
                css=base_text_css(12, line_height=1, bold=False, align='left', profile='simsun'), archive=merge_archives(profile='simsun'), scale_low=1)
            span = page.get_text('dict')['blocks'][0]['lines'][0]['spans'][0]
            self.assertAlmostEqual(span['bbox'][2]-span['bbox'][0],
                                   measured_text_width(text, 12, profile='simsun') - 4, delta=.2)
            self.assertTrue(any(name in span['font'] for name in ('SimSun', 'NotoSerifCJKsc')), span['font'])

    def test_wrapped_icon_and_closing_fragment_have_one_host(self):
        host = block('Click the icon (')
        host.bbox.y1 = 52
        tail = LayoutBlock(source_id='tail', page=1, type=BlockType.FORMULA,
            bbox=BBox(x0=55,y0=56,x1=65,y1=68),text=').',translate=False)
        icon = LayoutBlock(source_id='icon',page=1,type=BlockType.FIGURE,
            bbox=BBox(x0=40,y0=53,x1=52,y1=65),text='',translate=False,image_path='icon.png')
        PDFParserService._attach_inline_icons([host,tail,icon])
        self.assertEqual(host.text, 'Click the icon ([[ICON:0]]).')
        self.assertEqual(tail.meta['merge_into'], 'p')
        self.assertFalse(tail.protected)
        self.assertEqual(len(host.meta['inline_icons']), 1)

    def test_real_action10_preserves_sentence_color_and_one_icon(self):
        source = Path(__file__).resolve().parents[1] / 'data/docs/cd3b03464363422487ee708f518fbdb8/source.pdf'
        if not source.exists():
            self.skipTest('Local user PDF is not in the repository')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blocks = [b for b in PDFParserService().parse(source, root/'assets') if b.page == 59]
            LayoutAnnotator().annotate_page_heuristic(blocks)
            host = next(b for b in blocks if b.meta.get('inline_icons'))
            translated = TranslatedBlock(source_id=host.source_id, page=59, type=host.type,
                source_text=host.text, translate=True,
                translated_text='操作 10：运行 RCC。在 RCM 中点击 Check Constraints 图标（[[ICON:0]]）打开 RCC。')
            report = {}
            PDFComposerService().compose_page(source, root/'out.pdf', 59, blocks, [translated], report=report)
            outcome = next(x for x in report['block_outcomes'] if x['source_id'] == host.source_id)
            self.assertEqual(outcome['layout_status'], 'inserted', outcome)
            with fitz.open(root/'out.pdf') as doc:
                page = doc[0]
                spans = [s for b in page.get_text('dict')['blocks'] for l in b.get('lines', []) for s in l['spans']]
                self.assertNotIn('[[ICON:', page.get_text())
                action = next(s for s in spans if '操作' in s['text'] and '10' in s['text'])
                self.assertEqual(action['color'] & 0xffffff, 0xff0000)
                self.assertAlmostEqual(action['size'], 11, delta=.05)
                icons = [i for i in page.get_image_info() if 360 < i['bbox'][1] < 410 and i['bbox'][2]-i['bbox'][0] < 40]
                # The source image object is retained under a white mask; only the
                # relocated icon is visible. Never delete shared PDF image objects.
                self.assertEqual(len(icons), 2)
                old = fitz.Rect(host.meta['inline_icons'][0]['bbox'])
                crop = page.get_pixmap(clip=fitz.Rect(old.x0+1, old.y0+1, old.x1-1, old.y1-1))
                # New black/red translated text may occupy the old footprint,
                # but the green check icon must no longer be visible there.
                rgb = list(zip(crop.samples[::3], crop.samples[1::3], crop.samples[2::3]))
                self.assertFalse(any(g > r + 20 and g > b + 20 for r, g, b in rgb))


if __name__ == '__main__':
    unittest.main()
