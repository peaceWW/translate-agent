import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
import fitz
from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock
from app.services.pdf_text import (
    font_control_maps,
    infer_text_align,
    line_text,
    repair_cached_controls,
    repair_legacy_prose_scripts,
)
from app.services.math_layout import translated_html
from app.services.pdf_composer import PDFComposerService
from app.services.pdf_parser import (
    PDFParserService,
    _split_line_records_into_paragraphs,
)


class PDFTextTests(unittest.TestCase):
    def test_legacy_prose_scripts_keep_actual_exponents(self):
        self.assertEqual(repair_legacy_prose_scripts(
            '<sup>这是普通的正文</sup>10<sup>−12</sup>', '<sup>This is ordinary prose</sup>'),
            '这是普通的正文10<sup>−12</sup>')

    def test_baseline_and_real_scripts(self):
        spans = [dict(text='where I', size=10, origin=(20, 50), flags=6),
                 dict(text='pd', size=7, origin=(50, 52), flags=6),
                 dict(text=' is 10', size=10, origin=(60, 50), flags=16),
                 dict(text='−12', size=7, origin=(90, 46), flags=1)]
        result = line_text(dict(spans=spans, bbox=(20, 40, 100, 55)), {})
        self.assertEqual(result, 'where I<sub>pd</sub> is 10<sup>−12</sup>')

    def test_font_specific_control_recovery(self):
        doc = SimpleNamespace(
            xref_get_key=lambda x, k: ('xref', '2 0 R' if k == 'Encoding' else '3 0 R'),
            xref_object=lambda x: '<< /Differences [ 3 /Delta1 ] >>',
            xref_stream=lambda x: b'1 beginbfrange <0003> <0003> <0003> endbfrange')
        page = SimpleNamespace(parent=doc, get_fonts=lambda: [(1,'cff','Type1','ABC+RBLMI','F1','')])
        maps = font_control_maps(page)
        self.assertEqual(maps, {'RBLMI': {3: 'Δ'}})
        spans = [dict(text='\x03v', font='RBLMI')]
        self.assertEqual(repair_cached_controls('电压\x03v', spans, maps), '电压Δv')
        spans.append(dict(text='\x03', font='BLEX'))
        self.assertEqual(repair_cached_controls('\x03', spans, maps), '\x03')

    def test_scripts_are_not_missing_characters(self):
        html, prose, _ = translated_html('电流 I<sub>pd</sub> 和 10<sup>−12</sup>，x < 3', 10)
        self.assertEqual(prose, '电流 Ipd 和 10−12，x < 3')
        self.assertIn('&lt; 3', html)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=500)
                page.insert_text((30, 60), 'The peak PD current and bit period.', fontsize=10)
                doc.save(root/'source.pdf')
            block = LayoutBlock(source_id='body', page=1, type=BlockType.PARAGRAPH,
                                bbox=BBox(x0=30,y0=40,x1=370,y1=100), text='The peak PD current and bit period.')
            translation = TranslatedBlock(source_id='body', page=1, type=block.type,
                source_text=block.text, translated_text='电流 I<sub>pd</sub> 和 10<sup>−12</sup>', translate=True)
            report = {}
            PDFComposerService().compose(root/'source.pdf', root/'target.pdf', [block], [translation], report=report)
            self.assertEqual(report['retained_blocks'], [])
            with fitz.open(root/'target.pdf') as doc:
                self.assertIn('电流', doc[0].get_text().replace(' ', ''))
                self.assertNotIn('The peak', doc[0].get_text())
        self.assertFalse(PDFComposerService._contains_text('电流Δ', '电流'))

    def test_equation_fragments_protected_but_prose_translated(self):
        def block(identifier, text, box, kind=BlockType.PARAGRAPH):
            return LayoutBlock(source_id=identifier, page=1, type=kind, text=text,
                bbox=BBox(x0=box[0],y0=box[1],x1=box[2],y1=box[3]), translate=kind != BlockType.FORMULA)
        blocks = [block('eq', 'Δv = RI', (310,100,410,125), BlockType.FORMULA),
                  block('fragment', 'RCIN\n(1)', (405,100,565,125)),
                  block('body', 'where Ipd is the peak PD current.', (310,130,565,150)),
                  block('fraction', 'C<sub>IN</sub> + 4C<sub>s</sub>\nQ<sub>total</sub>\n(5)', (350,200,565,224)),
                  block('tail', '2Δv<sub>max</sub>. (4)', (400,100,560,125)),
                  block('mixed', 'Δv<sub>DOM</sub> = 1', (310,300,400,325)),
                  block('omega', 'ω', (300,100,320,118)),
                  block('kt', 'kT/C<sub>IN</sub>\n\n=\nI<sub>pd</sub>T<sub>b</sub>', (200,100,380,130)),
                  block('eqnum', '(6)', (500,100,540,118))]
        PDFParserService._protect_formula_fragments(blocks)
        PDFParserService._lock_display_equations(blocks)
        PDFParserService._tag_inline_math(blocks)
        self.assertFalse(blocks[1].translate)
        self.assertTrue(blocks[2].translate)
        self.assertFalse(blocks[3].translate)
        self.assertFalse(blocks[4].translate)
        self.assertFalse(blocks[5].translate)
        self.assertFalse(blocks[6].translate)
        self.assertEqual(blocks[6].type, BlockType.FORMULA)
        # Lone ω next to a display equation is promoted to display LOCK.
        self.assertTrue(blocks[6].meta.get('display_math') or blocks[6].meta.get('inline_math') is not None)
        self.assertFalse(blocks[7].translate)
        self.assertEqual(blocks[7].type, BlockType.FORMULA)
        self.assertFalse(blocks[7].meta.get('inline_math'))  # multi-line display
        self.assertFalse(blocks[8].translate)
        self.assertEqual(blocks[8].type, BlockType.FORMULA)
        self.assertFalse(blocks[8].meta.get('inline_math'))  # equation number → display

    def test_short_radical_scrap_tagged_inline(self):
        blocks = [
            LayoutBlock(
                source_id='p', page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=50, y0=100, x1=250, y1=140),
                text='Since gm ∝', translate=True,
                meta={'page_width': 612},
            ),
            LayoutBlock(
                source_id='r', page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=180, y0=125, x1=195, y1=140),
                text='√', translate=True,
                meta={'page_width': 612},
            ),
            LayoutBlock(
                source_id='eq', page=1, type=BlockType.FORMULA,
                bbox=BBox(x0=350, y0=100, x1=550, y1=130),
                text='i11(t)=Ipd...(14)', translate=False, protected=True,
                meta={'page_width': 612},
            ),
        ]
        PDFParserService._protect_formula_fragments(blocks)
        PDFParserService._lock_display_equations(blocks)
        PDFParserService._tag_inline_math(blocks)
        radical = next(b for b in blocks if b.source_id == 'r')
        display = next(b for b in blocks if b.source_id == 'eq')
        self.assertEqual(radical.type, BlockType.FORMULA)
        self.assertTrue(radical.meta.get('inline_math'))
        self.assertFalse(display.meta.get('inline_math'))
        self.assertTrue(display.meta.get('display_math'))

    def test_infer_align_left_vs_center(self):
        page = fitz.Rect(0, 0, 500, 700)
        wide = fitz.Rect(50, 60, 450, 90)
        # Left-flush line inside a wide box (Purpose / body).
        left_raw = {'lines': [{'bbox': (50, 65, 120, 85)}]}
        self.assertEqual(infer_text_align(left_raw, wide, page), 'left')
        # Balanced padding → center (cover title).
        center_raw = {'lines': [{'bbox': (180, 65, 320, 85)}]}
        self.assertEqual(infer_text_align(center_raw, wide, page), 'center')
        # Tight wrap + page-centered glyphs (block not in left column).
        tight = fitz.Rect(180, 65, 320, 85)
        tight_raw = {'lines': [{'bbox': (180, 65, 320, 85)}]}
        self.assertEqual(infer_text_align(tight_raw, tight, page), 'center')
        # Tight wrap + page-left glyphs → left.
        tight_left = fitz.Rect(50, 65, 120, 85)
        tight_left_raw = {'lines': [{'bbox': (50, 65, 120, 85)}]}
        self.assertEqual(infer_text_align(tight_left_raw, tight_left, page), 'left')
        # Full-width body line in left column (≈ equal page margins) must stay left.
        body_box = fitz.Rect(72, 100, 540, 140)
        body_raw = {'lines': [
            {'bbox': (72, 100, 540, 112)},
            {'bbox': (72, 114, 496, 126)},
        ]}
        self.assertEqual(infer_text_align(body_raw, body_box, fitz.Rect(0, 0, 612, 792)), 'left')

    def test_split_paragraphs_by_gap_and_blank(self):
        # Soft-wrapped para1 + ghost gap line + para2 (Overview-style).
        records = [
            {'text': 'The target design for this flow is a top-level design.',
             'bbox': [72, 112, 528, 124], 'empty': False, 'has_sup': False, 'has_sub': False},
            {'text': '45nm. The design used in this document is a PLL circuit.',
             'bbox': [72, 126, 515, 138], 'empty': False, 'has_sup': False, 'has_sub': False},
            {'text': 'standard cells, and cell arrays with different sizes.',
             'bbox': [72, 140, 498, 152], 'empty': False, 'has_sup': False, 'has_sub': False},
            {'text': 'No abstract cellviews will be used.',
             'bbox': [72, 154, 196, 166], 'empty': False, 'has_sup': False, 'has_sub': False},
            {'text': ' ',
             'bbox': [72, 167, 75, 179], 'empty': True, 'has_sup': False, 'has_sub': False},
            {'text': 'The document consists of three sections to go through the flow.',
             'bbox': [72, 181, 525, 193], 'empty': False, 'has_sup': False, 'has_sub': False},
            {'text': 'setup to more complex and advanced usage.',
             'bbox': [72, 195, 315, 207], 'empty': False, 'has_sup': False, 'has_sub': False},
        ]
        groups = _split_line_records_into_paragraphs(records)
        self.assertEqual(len(groups), 2)
        self.assertIn('No abstract', groups[0][-1]['text'])
        self.assertIn('The document consists', groups[1][0]['text'])

        # Large vertical gap without blank line also splits.
        gapped = [
            {'text': 'First paragraph ends here.',
             'bbox': [72, 100, 400, 112], 'empty': False, 'has_sup': False, 'has_sub': False},
            {'text': 'Second paragraph starts here.',
             'bbox': [72, 130, 400, 142], 'empty': False, 'has_sup': False, 'has_sub': False},
        ]
        self.assertEqual(len(_split_line_records_into_paragraphs(gapped)), 2)

        # Soft wraps only — stay one paragraph.
        wrapped = [
            {'text': 'The target design for this flow is a top-level design. The target',
             'bbox': [72, 100, 528, 112], 'empty': False, 'has_sup': False, 'has_sub': False},
            {'text': 'process node is GPDK 45nm.',
             'bbox': [72, 114, 280, 126], 'empty': False, 'has_sup': False, 'has_sub': False},
        ]
        self.assertEqual(len(_split_line_records_into_paragraphs(wrapped)), 1)

    def test_parse_splits_visual_paragraphs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'two_paras.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=400)
                # insert_textbox with paragraph break → MuPDF often one block + gap.
                page.insert_textbox(
                    fitz.Rect(50, 60, 450, 200),
                    'The target design for this flow is a top-level design. '
                    'No abstract cellviews will be used.\n\n'
                    'The document consists of three sections to go through the flow '
                    'from a basic setup to more advanced usage.',
                    fontsize=11,
                )
                doc.save(path)
            blocks = PDFParserService().parse(path, asset_dir=Path(directory) / 'assets')
            body = [
                b for b in blocks
                if b.translate and b.type == BlockType.PARAGRAPH and len(b.text) > 40
            ]
            self.assertGreaterEqual(len(body), 2, [b.text[:60] for b in body])
            joined = ' '.join(b.text for b in body)
            self.assertIn('top-level design', joined)
            self.assertIn('three sections', joined)
            # Distinct vertical bands (not one merged bbox).
            self.assertLess(body[0].bbox.y1, body[1].bbox.y0 + 2)


if __name__ == '__main__':
    unittest.main()
