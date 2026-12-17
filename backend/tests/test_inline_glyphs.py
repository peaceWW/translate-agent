import tempfile
import unittest
from pathlib import Path

import fitz

from app.models.schemas import TranslatedBlock
from app.services.pdf_composer import PDFComposerService
from app.services.pdf_parser import PDFParserService
from app.services.translation_validation import translation_issue


class InlineGlyphTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'source.pdf'
        self.out = self.root / 'out.pdf'

    def make_page(self, signed=False):
        with fitz.open() as doc:
            page = doc.new_page(width=420, height=320)
            pixel = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 4, 4), False)
            pixel.clear_with(0)
            png = pixel.tobytes('png')
            for y in (70, 82):
                left = 'The measured sensitivity is' if signed else 'The feedback resistance'
                if y == 82:
                    left = left.lower()
                page.insert_text((40, y), left, fontsize=10)
                x = 40 + fitz.get_text_length(left, fontsize=10) + 3
                if signed:
                    page.insert_image((x, y-3, x+6, y-2.4), stream=png, keep_proportion=False)
                    page.insert_text((x+7, y), '30 dBm with the same receiver,', fontsize=10)
                else:
                    page.insert_image((x, y-7, x+7, y), stream=png)
                    page.insert_image((x+7, y-4, x+11, y+1), stream=png, keep_proportion=False)
                    page.insert_text((x+14, y), 'controls the amplifier gain,', fontsize=10)
            # Same image resource as the inline glyphs but a standalone illustration.
            page.insert_image((60, 160, 160, 260), stream=png)
            doc.save(self.source)
        blocks = PDFParserService().parse(self.source, self.root / 'assets')
        body = [b for b in blocks if b.translate]
        self.assertEqual(len(body), 1)
        return blocks, body[0]

    def compose(self, blocks, host, text):
        result = TranslatedBlock(source_id=host.source_id, page=1, type=host.type,
                                 source_text=host.text, translated_text=text, translate=True)
        report = {}
        PDFComposerService().compose_page(self.source, self.out, 1, blocks, [result], report=report)
        return report

    def test_signed_quantity_is_bound_and_loss_rejected(self):
        blocks, host = self.make_page(signed=True)
        self.assertEqual(host.text.count('−30 dBm'), 2)
        self.assertTrue(translation_issue(host.text, '灵敏度为30 dBm和−30 dBm。'))
        report = self.compose(blocks, host, '灵敏度分别为−30 dBm和−30 dBm。')
        self.assertEqual(report['translated_blocks'], 1)
        with fitz.open(self.out) as doc:
            self.assertEqual(doc[0].get_text().count('−30'), 2)

    def test_reused_images_group_by_position_not_xref(self):
        blocks, host = self.make_page()
        self.assertEqual([len(i['parts']) for i in host.meta['inline_icons']], [2, 2])
        self.assertEqual(host.text.count('[[ICON:0]]'), 1)
        self.assertEqual(host.text.count('[[ICON:1]]'), 1)
        self.assertTrue(any(b.protected and b.bbox.y0 == 160 for b in blocks))
        report = self.compose(blocks, host, '反馈电阻[[ICON:0]]和[[ICON:1]]控制放大器增益。')
        self.assertEqual(report['translated_blocks'], 1)
        decision = report['layout_decisions'][0]
        self.assertAlmostEqual(decision['bbox'][0], 40, delta=.1)
        with fitz.open(self.out) as doc:
            self.assertNotIn('feedback', doc[0].get_text())
            self.assertEqual(len(doc[0].get_image_info()), 7)

    def test_missing_variable_retains_whole_paragraph(self):
        blocks, host = self.make_page()
        report = self.compose(blocks, host, '反馈电阻[[ICON:0]]控制放大器增益。')
        self.assertEqual(report['translated_blocks'], 0)
        with fitz.open(self.out) as doc:
            self.assertEqual(doc[0].get_text().count('feedback'), 2)
            self.assertEqual(len(doc[0].get_image_info()), 5)

    def test_drop_cap_and_raster_units_in_one_paragraph(self):
        from app.services.semantic_builder import split_into_segments, SegmentType

        with fitz.open() as doc:
            page = doc.new_page(width=420, height=320)
            page.insert_text((40, 88), 'C', fontsize=30, fontname='tibo')
            page.insert_text((63, 70), 'OMMUNICATION traffic includes voice and', fontsize=10)
            page.insert_text((63, 82), 'image data sent using two different optical', fontsize=10)
            pixel = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 5, 6), False)
            pixel.clear_with(0)
            x = 40
            for run in ('wavelengths: 1.49', 'm downstream and 1.31'):
                page.insert_text((x, 94), run, fontsize=10)
                x += fitz.get_text_length(run, fontsize=10) + 3
                page.insert_image((x, 89, x + 5, 95), stream=pixel.tobytes('png'))
                x += 5.3
            page.insert_text((x, 94), 'm upstream.', fontsize=10)
            doc.save(self.source)
        blocks = PDFParserService().parse(self.source, self.root / 'assets')
        host = next(b for b in blocks if b.text.startswith('COMMUNICATION'))
        self.assertFalse(any(b.text == 'C' for b in blocks))
        self.assertAlmostEqual(host.bbox.x0, 40)
        self.assertEqual(host.meta['first_line_indent'], 0)
        quantities = [s.source for s in split_into_segments(host.text) if s.type == SegmentType.QUANTITY]
        self.assertEqual(quantities, ['1.49 [[ICON:0]]m', '1.31 [[ICON:1]]m'])
        text = '通信流量使用1.49 [[ICON:0]]m和1.31 [[ICON:1]]m。'
        self.assertTrue(translation_issue(host.text, text.replace('1.31', '1.49')))
        report = self.compose(blocks, host, text)
        self.assertEqual(report['translated_blocks'], 1, report['retained_blocks'])
        with fitz.open(self.out) as doc:
            self.assertNotIn('C', doc[0].get_text())
            self.assertIn('通信流量', doc[0].get_text())
            self.assertEqual(len(doc[0].get_image_info()), 4)

    def test_tiny_lock_does_not_collapse_a_column(self):
        from app.services.compose_strategies import _shrink_away_from_locks
        original = fitz.Rect(40, 40, 290, 240)
        box = fitz.Rect(original)
        bottom = fitz.Rect(120, 232, 126, 238)
        self.assertTrue(_shrink_away_from_locks(box, [bottom], original))
        self.assertEqual(box.width, original.width)
        self.assertFalse(box.intersects(bottom))
        middle = fitz.Rect(120, 130, 126, 136)
        self.assertFalse(_shrink_away_from_locks(fitz.Rect(original), [middle], original))

    def test_independent_letter_beside_list_is_not_a_drop_cap(self):
        from app.services.inline_glyphs import restore_drop_caps

        def line(text, bbox):
            return dict(bbox=bbox, spans=[dict(text=text)])

        rows = [line('A', (40, 60, 60, 90)), line('Example label', (62, 60, 180, 70)),
                line('More details', (62, 72, 180, 82)), line('Another item', (62, 84, 180, 94))]
        restore_drop_caps([dict(type=0, lines=rows)])
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]['spans'][0]['text'], 'A')
