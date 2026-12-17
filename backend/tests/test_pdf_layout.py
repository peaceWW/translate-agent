import unittest
import tempfile
import re
from pathlib import Path
import fitz
from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock
from app.services.pdf_composer import PDFComposerService
from app.services.math_layout import (
    format_toc_html,
    is_short_label,
    is_toc_text,
    keeps_line_breaks,
    translated_html,
)


class PDFLayoutTests(unittest.TestCase):
    def test_single_measurement_and_bounded_column_flow(self):
        from unittest.mock import patch
        from app.services import pdf_composer
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'original.pdf'
            blocks, translations = [], []
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=480)
                for i, y in enumerate((50, 174)):
                    text = 'An academic paragraph about optical receivers. ' * 5
                    box = fitz.Rect(40, y, 290, y + 120)
                    page.insert_textbox(box, text, fontsize=10)
                    blocks.append(LayoutBlock(source_id=str(i), page=1, type=BlockType.PARAGRAPH,
                        bbox=BBox(x0=40, y0=y, x1=290, y1=y + 120), text=text,
                        meta={'font_size_hint': 10, 'align': 'left'}))
                    translations.append(TranslatedBlock(source_id=str(i), page=1, type=BlockType.PARAGRAPH,
                        source_text=text, translated_text='光接收器的灵敏度和动态范围。' * 5, translate=True))
                doc.save(source)
            report = {}
            with patch.object(pdf_composer, '_probe_layout', wraps=pdf_composer._probe_layout) as probe:
                PDFComposerService().compose(source, root / 'out.pdf', blocks, translations, report=report)
            self.assertEqual(probe.call_count, 2)
            self.assertFalse(report['retained_blocks'])
            first, second = report['layout_decisions']
            self.assertEqual(first['font_size_used'], 10)
            self.assertGreater(first['line_height'], 1.2)
            self.assertLessEqual(first['line_height'], 1.5)
            self.assertGreater(second['shift_up_pt'], 0)
            self.assertLessEqual(second['shift_up_pt'], 40 * second['line_height'])

    def test_product_heading_never_loses_prefix_to_glossary_parser(self):
        from app.services.layout_strategy import resolve_compose_plan, parse_terms_entries
        block = LayoutBlock(source_id='heading', page=1, type=BlockType.SECTION,
            bbox=BBox(x0=30, y0=20, x1=290, y1=52), text='TSMCN22 PDK Usage Guide',
            meta={'source_font_size': 32, 'style': {'locked': True, 'strategy_id': 'terms_rows'}})
        self.assertFalse(resolve_compose_plan(block).terms)
        self.assertEqual(parse_terms_entries('TSMCN22 PDK 使用指南'), [])

    def test_lock_shrink_rejects_remaining_image_overlap(self):
        from app.services.pdf_composer import _shrink_away_from_locks
        original = fitz.Rect(110, 110, 170, 130)
        candidate = fitz.Rect(original)
        self.assertFalse(_shrink_away_from_locks(candidate, [fitz.Rect(100, 100, 200, 200)], original))

    def test_multiline_label_can_wrap_translation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=300, height=300)
                page.insert_text((30, 60), 'Parallel devices', fontsize=12)
                page.insert_text((30, 75), 'and fingers', fontsize=12)
                doc.save(source)
            block = LayoutBlock(source_id='label', page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=30, y0=48, x1=130, y1=80), text='Parallel devices\nand fingers',
                meta={'strategy_id': 'short_nowrap', 'font_size_hint': 12,
                      'line_rects': [[30, 48, 130, 65], [30, 65, 130, 80]],
                      'style': {'locked': True, 'strategy_id': 'short_nowrap',
                                'font_size': 12, 'single_line': False, 'min_font_size': 8.4}})
            translated = TranslatedBlock(source_id='label', page=1, type=block.type,
                source_text=block.text, translated_text='并联器件的数量以及每个器件的栅指数', translate=True)
            report = {}
            output = root / 'target.pdf'
            PDFComposerService().compose(source, output, [block], [translated], report=report)
            self.assertEqual(report['translated_blocks'], 1)
            self.assertEqual(report['retained_blocks'], [])
            with fitz.open(output) as doc:
                self.assertIn('并联器件', doc[0].get_text().replace(' ', ''))

    def test_slide_agenda_without_page_numbers_uses_body_layout(self):
        from app.services.layout_strategy import resolve_compose_plan
        block = LayoutBlock(source_id='agenda', page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=30, y0=50, x1=250, y1=75), text='Appendix A – Abutment',
            meta={'strategy_id': 'toc_table', 'layout_source': 'llm',
                  'layout_confidence': 1, 'style': {'locked': True, 'strategy_id': 'toc_table'}})
        self.assertFalse(resolve_compose_plan(block).toc)
        block.text = 'Appendix A – Abutment .... 12'
        self.assertTrue(resolve_compose_plan(block).toc)

    def fixture(self, root):
        path = root / 'source.pdf'
        with fitz.open() as doc:
            p = doc.new_page(width=400, height=500)
            p.insert_text((30, 50), 'Academic paper', fontsize=14)
            p.draw_rect(fitz.Rect(220, 110, 360, 200), color=(0, 0, 1), fill=(.8, .9, 1))
            p.insert_text((50, 280), 'E = mc2', fontsize=12)
            doc.save(path)
        blocks = [
            LayoutBlock(
                source_id='title', page=1, type=BlockType.TITLE,
                bbox=BBox(x0=30, y0=30, x1=300, y1=58), text='Academic paper',
            ),
            LayoutBlock(
                source_id='formula', page=1, type=BlockType.FORMULA,
                bbox=BBox(x0=40, y0=263, x1=150, y1=290), text='E = mc2', translate=False,
            ),
        ]
        return path, blocks

    def test_preserves_page_vectors_and_formula(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, blocks = self.fixture(root)
            result = [
                TranslatedBlock(
                    source_id='title', page=1, type=BlockType.TITLE,
                    source_text='Academic paper', translated_text='学术论文', translate=True,
                )
            ]
            report = {}
            output = root / 'translated.pdf'
            PDFComposerService().compose(source, output, blocks, result, report=report)
            with fitz.open(source) as before, fitz.open(output) as after:
                self.assertEqual(before[0].rect, after[0].rect)
                self.assertIn('学术论文', after[0].get_text().replace(' ', ''))
                self.assertIn('E = mc2', after[0].get_text())
                rect = fitz.Rect(210, 100, 370, 210)
                self.assertEqual(
                    before[0].get_pixmap(clip=rect).samples,
                    after[0].get_pixmap(clip=rect).samples,
                )
            self.assertEqual(report['status'], 'passed')

    def test_overflow_retains_source_and_reports_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, blocks = self.fixture(root)
            result = [
                TranslatedBlock(
                    source_id='title', page=1, type=BlockType.TITLE,
                    source_text='Academic paper', translated_text='长译文' * 2000, translate=True,
                )
            ]
            report = {}
            output = root / 'translated.pdf'
            PDFComposerService().compose(source, output, blocks, result, report=report)
            with fitz.open(output) as doc:
                self.assertIn('Academic paper', doc[0].get_text())
            self.assertEqual(report['status'], 'needs_review')
            self.assertEqual(report['retained_blocks'][0]['source_id'], 'title')

    def test_inline_math_and_escaped_prose(self):
        html, prose, archive = translated_html('电压 $V_{in,n}-\\alpha_1$ <script> 10⁻¹²', 10)
        self.assertIn('<img', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('alpha', prose)
        self.assertIn('<sup>', html)
        with fitz.open() as doc:
            p = doc.new_page()
            spare, _ = p.insert_htmlbox(fitz.Rect(30, 30, 300, 100), html, archive=archive)
            self.assertGreaterEqual(spare, 0)
            self.assertNotIn('alpha', p.get_text())

    def test_prose_still_collapses_soft_newlines(self):
        html, prose, _ = translated_html('First line.\nSecond sentence.', 10)
        self.assertNotIn('<br', html)
        self.assertIn('First line. Second sentence.', html)
        self.assertEqual(prose, 'First line.\nSecond sentence.')

    def test_prose_keeps_blank_line_paragraph_break(self):
        html, _, _ = translated_html(
            '第一段内容在这里。\n\n第二段从这里开始。',
            12,
        )
        self.assertIn('<br/><br/>', html)
        self.assertIn('第一段内容在这里。', html)
        self.assertIn('第二段从这里开始。', html)
        # Soft wrap inside a para still collapses; blank line stays.
        html2, _, _ = translated_html(
            '第一段第一行。\n第一段第二行。\n\n第二段。',
            12,
        )
        self.assertIn('第一段第一行。 第一段第二行。', html2)
        self.assertIn('<br/><br/>', html2)

    def test_cover_fields_keep_hard_breaks(self):
        title = 'Virtuoso APR- 芯片组装布线\n用于成熟工艺节点'
        fields = '产品版本：IC23.1\n技术：GPDK045'
        self.assertTrue(keeps_line_breaks(title))
        self.assertTrue(keeps_line_breaks(fields))
        self.assertTrue(keeps_line_breaks('Product Version: IC23.1\nTechnology: GPDK045'))
        html, _, _ = translated_html(title, 14)
        self.assertIn('<br/>', html)
        self.assertIn('white-space:nowrap', html)
        self.assertIn('芯片组装布线', html)
        self.assertIn('用于成熟工艺节点', html)
        # Must not collapse into one flowing line that mid-breaks CJK.
        self.assertNotIn('布线 用于', html)
        field_html, _, _ = translated_html(fields, 10)
        self.assertEqual(field_html.count('<br/>'), 1)
        self.assertIn('产品版本：IC23.1', field_html)
        self.assertIn('技术：GPDK045', field_html)

    def test_short_label_nowrap(self):
        self.assertTrue(is_short_label('2023年5月'))
        html, _, _ = translated_html('2023年5月', 10)
        self.assertIn('white-space:nowrap', html)
        self.assertIn('2023年5月', html)

    def test_compose_cover_fields_no_mid_cjk_split(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=400)
                # Narrow English boxes — Chinese would wrap badly without expand/breaks.
                page.insert_textbox(
                    fitz.Rect(40, 40, 220, 90),
                    'Virtuoso APR- Chip Assembly\nRouting for Mature Nodes',
                    fontsize=11,
                )
                page.insert_textbox(
                    fitz.Rect(40, 140, 160, 180),
                    'Product Version: IC23.1\nTechnology: GPDK045',
                    fontsize=9,
                )
                page.insert_textbox(fitz.Rect(40, 220, 100, 240), 'May 2023', fontsize=10)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='title', page=1, type=BlockType.TITLE,
                    bbox=BBox(x0=40, y0=40, x1=220, y1=90),
                    text='Virtuoso APR- Chip Assembly\nRouting for Mature Nodes',
                    meta={'font_size_hint': 11},
                ),
                LayoutBlock(
                    source_id='fields', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=140, x1=160, y1=180),
                    text='Product Version: IC23.1\nTechnology: GPDK045',
                    meta={'font_size_hint': 9},
                ),
                LayoutBlock(
                    source_id='date', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=220, x1=100, y1=240),
                    text='May 2023',
                    meta={'font_size_hint': 10},
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id='title', page=1, type=BlockType.TITLE,
                    source_text=blocks[0].text,
                    translated_text='Virtuoso APR- 芯片组装布线\n用于成熟工艺节点',
                    translate=True,
                ),
                TranslatedBlock(
                    source_id='fields', page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[1].text,
                    translated_text='产品版本：IC23.1\n技术：GPDK045',
                    translate=True,
                ),
                TranslatedBlock(
                    source_id='date', page=1, type=BlockType.PARAGRAPH,
                    source_text='May 2023',
                    translated_text='2023年5月',
                    translate=True,
                ),
            ]
            report = {}
            output = root / 'out.pdf'
            PDFComposerService().compose(path, output, blocks, result, report=report)
            self.assertEqual(report.get('retained_blocks'), [])
            with fitz.open(output) as doc:
                text = doc[0].get_text()
                joined = re.sub(r'\s+', '', text)
                self.assertIn('芯片组装布线', text)
                self.assertIn('用于成熟工艺节点', text)
                self.assertIn('成熟工艺节点', joined)
                self.assertIn('产品版本', joined)
                self.assertIn('技术', joined)
                self.assertIn('GPDK045', joined)
                self.assertIn('2023年5月', joined)
                # Hard breaks kept: title second line starts with 用于, not mid-phrase 艺.
                self.assertRegex(text, r'用于成熟工艺节点')
                self.assertRegex(text, r'技术')

    def test_toc_detection_and_row_html(self):
        source = (
            'Purpose.......................................................................................................................... 4\n'
            'Audience ........................................................................................................................ 4\n'
            'Terms ............................................................................................................................. 4'
        )
        translated = (
            '目的.......................................................................................................................... 4\n'
            '受众 ........................................................................................................................ 4\n'
            '术语 ............................................................................................................................. 4'
        )
        self.assertTrue(is_toc_text(source))
        self.assertTrue(is_toc_text(translated))
        html, prose, archive = translated_html(translated, 10)
        self.assertEqual(html.count('<tr>'), 3)
        self.assertIn('toc-table', html)
        self.assertIn('toc-leader', html)
        self.assertIn('目的', html)
        self.assertIn('受众', html)
        self.assertNotIn('4受众', html.replace(' ', ''))
        self.assertEqual(prose, '目的4受众4术语4')
        with fitz.open() as doc:
            page = doc.new_page(width=500, height=200)
            spare, _ = page.insert_htmlbox(
                fitz.Rect(40, 40, 460, 160), html, archive=archive,
                css='* {margin:0;padding:0} body {font-family:serif;font-size:10pt}'
                    + 'table.toc-table{width:100%;table-layout:fixed;border-collapse:collapse}'
                    + 'td.toc-title{text-align:left;white-space:nowrap}'
                    + 'td.toc-leader{overflow:hidden;white-space:nowrap;width:99%}'
                    + 'td.toc-page{text-align:right;white-space:nowrap;width:1%}',
            )
            self.assertGreaterEqual(spare, 0)
            rendered = page.get_text()
            self.assertIn('目的', rendered)
            self.assertIn('受众', rendered)
            # Page numbers stay present; short titles must not collapse layout.
            self.assertIn('4', rendered)

    def test_compose_toc_keeps_entries_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            toc_en = (
                'Purpose.......................................... 4\n'
                'Audience ........................................ 4\n'
                'Overview ........................................ 5'
            )
            toc_zh = (
                '目的.......................................... 4\n'
                '受众 ........................................ 4\n'
                '概述 ........................................ 5'
            )
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=300)
                page.insert_textbox(fitz.Rect(40, 40, 460, 160), toc_en, fontsize=10)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='toc',
                    page=1,
                    type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=40, x1=460, y1=160),
                    text=toc_en,
                    meta={'toc': True, 'font_size_hint': 10},
                )
            ]
            result = [
                TranslatedBlock(
                    source_id='toc',
                    page=1,
                    type=BlockType.PARAGRAPH,
                    source_text=toc_en,
                    translated_text=toc_zh,
                    translate=True,
                )
            ]
            report = {}
            output = root / 'out.pdf'
            PDFComposerService().compose(path, output, blocks, result, report=report)
            self.assertEqual(report.get('retained_blocks'), [])
            self.assertTrue(any(d.get('element') == 'toc' for d in report.get('layout_decisions', [])))
            decision = next(d for d in report['layout_decisions'] if d['source_id'] == 'toc')
            self.assertEqual(decision['align'], 'left')
            self.assertIn('TOC', decision['strategy'])
            with fitz.open(output) as doc:
                text = doc[0].get_text()
                self.assertIn('目的', text)
                self.assertIn('受众', text)
                self.assertIn('概述', text)
                words = doc[0].get_text('words')
                # Title+leaders may be one word run; page number is separate and further right.
                title_runs = [w for w in words if '目的' in w[4]]
                page_nums = [w for w in words if w[4] == '4']
                self.assertTrue(title_runs and page_nums)
                self.assertLess(title_runs[0][0], 80)
                self.assertGreater(page_nums[0][0] - title_runs[0][0], 100)

    def test_format_toc_html_handles_section_numbers(self):
        sample = (
            '1.1 Opening/Reviewing the Assistant ........................................................................ 6\n'
            '1.2 Working with Pre-Route Check .......................................................................... 12'
        )
        self.assertTrue(is_toc_text(sample))
        html, prose = format_toc_html(
            '1.1 打开/查看助手 ........................................................................ 6\n'
            '1.2 使用预布线检查 .......................................................................... 12'
        )
        self.assertEqual(html.count('<tr>'), 2)
        self.assertIn('1.1 打开/查看助手', html)
        self.assertEqual(prose, '1.1 打开/查看助手61.2 使用预布线检查12')

    def test_left_section_heading_not_centered(self):
        """Purpose-like left heading in a wide box must stay left, not center."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=400)
                # Wide block region; glyphs flush left (like Purpose / body).
                page.insert_text((50, 80), 'Purpose', fontsize=14)
                page.insert_textbox(
                    fitz.Rect(50, 100, 450, 180),
                    'This document aims to help you get familiar with the flow.',
                    fontsize=10,
                )
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='h', page=1, type=BlockType.TITLE,
                    bbox=BBox(x0=50, y0=60, x1=450, y1=90),
                    text='Purpose',
                    meta={'font_size_hint': 14, 'align': 'left'},
                ),
                LayoutBlock(
                    source_id='p', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=50, y0=100, x1=450, y1=180),
                    text='This document aims to help you get familiar with the flow.',
                    meta={'font_size_hint': 10, 'align': 'left'},
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id='h', page=1, type=BlockType.TITLE,
                    source_text='Purpose', translated_text='目的', translate=True,
                ),
                TranslatedBlock(
                    source_id='p', page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[1].text,
                    translated_text='本文档旨在帮助您熟悉该流程。',
                    translate=True,
                ),
            ]
            report = {}
            out = root / 'out.pdf'
            PDFComposerService().compose(path, out, blocks, result, report=report)
            self.assertEqual(report.get('retained_blocks'), [])
            with fitz.open(out) as doc:
                page = doc[0]
                # Find "目的" x0 — should stay near left of the box, not centered.
                words = page.get_text('words')
                purpose = [w for w in words if '目的' in w[4]]
                self.assertTrue(purpose)
                x0 = purpose[0][0]
                # Center of box would be ~250; left-aligned Chinese sits near x=50.
                self.assertLess(x0, 120)

    def test_body_paragraph_never_centers_even_if_meta_says_center(self):
        """正文压缩适配 must use justify/left, never center."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            body = (
                'This document is intended for circuit and layout designers familiar '
                'with routing flows on mature nodes.'
            )
            zh = '本文档面向熟悉成熟节点设计布线流程的电路和版图设计人员。'
            with fitz.open() as doc:
                page = doc.new_page(width=612, height=792)
                page.insert_textbox(fitz.Rect(72, 200, 540, 260), body, fontsize=12)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='body', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=200, x1=540, y1=260),
                    text=body,
                    # Simulate false-positive center from old infer / meta.
                    meta={'font_size_hint': 12, 'align': 'center', 'centered': True},
                )
            ]
            result = [
                TranslatedBlock(
                    source_id='body', page=1, type=BlockType.PARAGRAPH,
                    source_text=body, translated_text=zh, translate=True,
                )
            ]
            report = {}
            PDFComposerService().compose(path, root / 'out.pdf', blocks, result, report=report)
            self.assertEqual(report.get('retained_blocks'), [])
            decision = next(d for d in report['layout_decisions'] if d['source_id'] == 'body')
            self.assertEqual(decision['element'], 'paragraph')
            self.assertEqual(decision['strategy'], '正文压缩适配(字号/行距)')
            self.assertEqual(decision['align'], 'justify')
            self.assertNotEqual(decision['align'], 'center')

    def test_compose_split_paragraphs_keep_vertical_gap(self):
        """Two Overview-style paragraphs must not share one flowing bbox."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=540, height=400)
                page.insert_textbox(
                    fitz.Rect(72, 80, 480, 150),
                    'The target design for this flow is a top-level design.',
                    fontsize=11,
                )
                page.insert_textbox(
                    fitz.Rect(72, 170, 480, 240),
                    'The document consists of three sections.',
                    fontsize=11,
                )
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='p1', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=80, x1=480, y1=150),
                    text='The target design for this flow is a top-level design.',
                    meta={'font_size_hint': 11, 'align': 'left'},
                ),
                LayoutBlock(
                    source_id='p2', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=170, x1=480, y1=240),
                    text='The document consists of three sections.',
                    meta={'font_size_hint': 11, 'align': 'left'},
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id='p1', page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[0].text,
                    translated_text='本流程的目标设计为顶层设计。',
                    translate=True,
                ),
                TranslatedBlock(
                    source_id='p2', page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[1].text,
                    translated_text='文档分为三个部分。',
                    translate=True,
                ),
            ]
            report = {}
            out = root / 'out.pdf'
            PDFComposerService().compose(path, out, blocks, result, report=report)
            self.assertEqual(report.get('retained_blocks'), [])
            with fitz.open(out) as doc:
                words = doc[0].get_text('words')
                a = next(w for w in words if '顶层设计' in w[4] or '目标设计' in w[4])
                b = next(w for w in words if '三个部分' in w[4] or '文档分为' in w[4])
                self.assertGreater(b[1] - a[3], 8)

    def test_line_rects_meta_used_for_redaction(self):
        """Parser line_rects must drive redact so split paras don't ghost-overlap."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=300)
                # One MuPDF block with two visual lines — we split into two LayoutBlocks.
                page.insert_text((40, 60), 'First English sentence here.', fontsize=11)
                page.insert_text((40, 100), 'Second English sentence here.', fontsize=11)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='a', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=48, x1=280, y1=68),
                    text='First English sentence here.',
                    meta={
                        'font_size_hint': 11,
                        'align': 'left',
                        'line_rects': [[40, 48, 280, 68]],
                    },
                ),
                LayoutBlock(
                    source_id='b', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=88, x1=290, y1=108),
                    text='Second English sentence here.',
                    meta={
                        'font_size_hint': 11,
                        'align': 'left',
                        'line_rects': [[40, 88, 290, 108]],
                    },
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id='a', page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[0].text,
                    translated_text='这里是第一句中文句子。',
                    translate=True,
                ),
                TranslatedBlock(
                    source_id='b', page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[1].text,
                    translated_text='这里是第二句中文句子。',
                    translate=True,
                ),
            ]
            report = {}
            PDFComposerService().compose(path, root / 'out.pdf', blocks, result, report=report)
            self.assertEqual(report.get('retained_blocks'), [])
            with fitz.open(root / 'out.pdf') as doc:
                text = doc[0].get_text()
                self.assertIn('第一句', text)
                self.assertIn('第二句', text)
                self.assertNotIn('First English', text)
                self.assertNotIn('Second English', text)

    def test_terms_abbrev_ignores_decorative_vector_lock(self):
        """Short AB/RA keys must not be retained solely for a page rule vector."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=300)
                # Soft vector cluster overlapping the glossary key (not a formula/image).
                page.draw_rect(
                    fitz.Rect(30, 40, 110, 85),
                    color=(0.85, 0.85, 0.85),
                    fill=(0.95, 0.95, 0.95),
                )
                page.insert_text((40, 60), 'AB', fontsize=11)
                page.insert_text((120, 60), 'Annotation Browser', fontsize=11)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='ab', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=48, x1=70, y1=68),
                    text='AB',
                    meta={
                        'font_size_hint': 11,
                        'align': 'left',
                        'line_rects': [[40, 48, 70, 68]],
                        'layout_role': 'short_label',
                        'strategy_id': 'short_nowrap',
                        'layout_confidence': 0.9,
                        'layout_source': 'llm',
                    },
                ),
                LayoutBlock(
                    source_id='def', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=120, y0=48, x1=320, y1=68),
                    text='Annotation Browser',
                    meta={
                        'font_size_hint': 11,
                        'align': 'left',
                        'line_rects': [[120, 48, 320, 68]],
                    },
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id='ab', page=1, type=BlockType.PARAGRAPH,
                    source_text='AB', translated_text='AB', translate=True,
                ),
                TranslatedBlock(
                    source_id='def', page=1, type=BlockType.PARAGRAPH,
                    source_text='Annotation Browser',
                    translated_text='标注浏览器',
                    translate=True,
                ),
            ]
            report = {}
            PDFComposerService().compose(path, root / 'out.pdf', blocks, result, report=report)
            retained_ids = {e['source_id'] for e in report.get('retained_blocks', [])}
            self.assertNotIn('ab', retained_ids)
            with fitz.open(root / 'out.pdf') as doc:
                text = re.sub(r'\s+', '', doc[0].get_text())
                self.assertIn('标注浏览器', text)
                self.assertNotIn('AnnotationBrowser', text)

    def test_toc_page_unified_font_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            toc_a = 'Purpose................................ 4'
            toc_b = 'Audience .............................. 4'
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=400)
                page.insert_text((72, 100), toc_a, fontsize=14)
                page.insert_text((72, 140), toc_b, fontsize=9)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='t1', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=88, x1=420, y1=110),
                    text=toc_a,
                    meta={
                        'font_size_hint': 14, 'align': 'left', 'toc': True,
                        'strategy_id': 'toc_table', 'layout_role': 'toc',
                        'layout_confidence': 0.95, 'layout_source': 'llm',
                        'line_rects': [[72, 88, 420, 110]],
                    },
                ),
                LayoutBlock(
                    source_id='t2', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=128, x1=420, y1=150),
                    text=toc_b,
                    meta={
                        'font_size_hint': 9, 'align': 'left', 'toc': True,
                        'strategy_id': 'toc_table', 'layout_role': 'toc',
                        'layout_confidence': 0.95, 'layout_source': 'llm',
                        'line_rects': [[72, 128, 420, 150]],
                    },
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id='t1', page=1, type=BlockType.PARAGRAPH,
                    source_text=toc_a, translated_text='目的................................ 4', translate=True,
                ),
                TranslatedBlock(
                    source_id='t2', page=1, type=BlockType.PARAGRAPH,
                    source_text=toc_b, translated_text='受众 .............................. 4', translate=True,
                ),
            ]
            report = {}
            PDFComposerService().compose(path, root / 'out.pdf', blocks, result, report=report)
            sizes = {
                d['source_id']: d['font_size_src']
                for d in report['layout_decisions']
                if d['source_id'] in {'t1', 't2'}
            }
            self.assertEqual(sizes['t1'], sizes['t2'])
            self.assertEqual(sizes['t1'], 11.5)  # median of [9, 14]



    def test_compose_merged_terms_two_column(self):
        """Figure-2 style: AB | CN def in one terms_rows table, no English ghost."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'source.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=400)
                page.insert_text((72, 50), 'Terms', fontsize=14)
                page.insert_text((72, 90), 'AB', fontsize=10)
                page.insert_text((160, 90), 'Annotation Browser', fontsize=10)
                page.insert_text((72, 120), 'RCM', fontsize=10)
                page.insert_text((160, 120), 'Routing Constraint Manager', fontsize=10)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id='h', page=1, type=BlockType.SECTION,
                    bbox=BBox(x0=72, y0=38, x1=140, y1=56), text='Terms',
                    meta={'font_size_hint': 14},
                ),
                LayoutBlock(
                    source_id='ab', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=78, x1=340, y1=96),
                    text='AB\nAnnotation Browser',
                    meta={
                        'font_size_hint': 10, 'align': 'left',
                        'strategy_id': 'terms_rows', 'layout_role': 'terms',
                        'layout_source': 'heuristic', 'terms': True,
                        'line_rects': [[72, 78, 95, 96], [160, 78, 300, 96]],
                        'terms_merged_from': 'ab_d',
                    },
                ),
                LayoutBlock(
                    source_id='ab_d', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=160, y0=78, x1=300, y1=96),
                    text='Annotation Browser', translate=False,
                    meta={'merge_into': 'ab', 'layout_absorb': True,
                          'line_rects': [[160, 78, 300, 96]]},
                ),
                LayoutBlock(
                    source_id='rcm', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=108, x1=340, y1=126),
                    text='RCM\nRouting Constraint Manager',
                    meta={
                        'font_size_hint': 10, 'align': 'left',
                        'strategy_id': 'terms_rows', 'layout_role': 'terms',
                        'layout_source': 'heuristic', 'terms': True,
                        'line_rects': [[72, 108, 100, 126], [160, 108, 340, 126]],
                        'terms_merged_from': 'rcm_d',
                    },
                ),
                LayoutBlock(
                    source_id='rcm_d', page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=160, y0=108, x1=340, y1=126),
                    text='Routing Constraint Manager', translate=False,
                    meta={'merge_into': 'rcm', 'layout_absorb': True,
                          'line_rects': [[160, 108, 340, 126]]},
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id='h', page=1, type=BlockType.SECTION,
                    source_text='Terms', translated_text='\u672f\u8bed', translate=True,
                ),
                TranslatedBlock(
                    source_id='ab', page=1, type=BlockType.PARAGRAPH,
                    source_text='AB\nAnnotation Browser',
                    translated_text='AB\n\u6ce8\u91ca\u6d4f\u89c8\u5668', translate=True,
                ),
                TranslatedBlock(
                    source_id='rcm', page=1, type=BlockType.PARAGRAPH,
                    source_text='RCM\nRouting Constraint Manager',
                    translated_text='RCM\n\u8def\u7531\u7ea6\u675f\u7ba1\u7406\u5668', translate=True,
                ),
            ]
            report = {}
            PDFComposerService().compose(path, root / 'out.pdf', blocks, result, report=report)
            retained = {e['source_id'] for e in report.get('retained_blocks', [])}
            self.assertNotIn('ab', retained)
            self.assertNotIn('rcm', retained)
            decisions = {d['source_id']: d for d in report.get('layout_decisions', [])}
            self.assertEqual(decisions['ab']['element'], 'terms')
            self.assertEqual(decisions['rcm']['strategy_id'], 'terms_rows')
            with fitz.open(root / 'out.pdf') as doc:
                text = re.sub(r'\s+', '', doc[0].get_text())
                self.assertIn('\u672f\u8bed', text)
                self.assertIn('\u6ce8\u91ca\u6d4f\u89c8\u5668', text)
                self.assertIn('\u8def\u7531\u7ea6\u675f\u7ba1\u7406\u5668', text)
                self.assertNotIn('AnnotationBrowser', text)
                self.assertNotIn('RoutingConstraintManager', text)


if __name__ == '__main__':
    unittest.main()
