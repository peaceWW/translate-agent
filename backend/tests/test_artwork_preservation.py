import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fitz

from app.models.schemas import LayoutBlock, TranslatedBlock
from app.services.pdf_composer import PDFComposerService, _assert_image_inventory


class ArtworkPreservationTests(unittest.TestCase):
    def test_hidden_artwork_blocks_publication_and_keeps_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root/'source.pdf', root/'out.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=300, height=300)
                pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 30, 30), False)
                pix.clear_with(30)
                page.insert_image(fitz.Rect(100, 100, 180, 180), stream=pix.tobytes('png'))
                doc.save(source)
            output.write_bytes(b'previous valid output')
            def cover(doc):
                doc[0].draw_rect(fitz.Rect(100, 100, 180, 180), color=None, fill=(1, 1, 1))
            with patch('app.services.pdf_composer.optimize_pdf_fonts', side_effect=cover):
                with self.assertRaisesRegex(ValueError, '保护区发生变化'):
                    PDFComposerService().compose(source, output, [], [], report={})
            self.assertEqual(output.read_bytes(), b'previous valid output')
            self.assertFalse(output.with_suffix('.building.pdf').exists())

    def test_missing_image_after_serialization_blocks_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root/'source.pdf', root/'out.pdf'
            with fitz.open() as doc:
                page = doc.new_page(width=300, height=300)
                pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 30, 30), False)
                pix.clear_with(30)
                page.insert_image(fitz.Rect(100, 100, 180, 180), stream=pix.tobytes('png'))
                doc.save(source)
            def remove(doc):
                doc[0].delete_image(doc[0].get_images()[0][0])
            with patch('app.services.pdf_composer.optimize_pdf_fonts', side_effect=remove):
                with self.assertRaisesRegex(ValueError, '原图对象或位置丢失'):
                    PDFComposerService().compose(source, output, [], [], report={})
            self.assertFalse(output.exists())

    def test_real_pages_50_and_58_preserve_artwork_and_list_alignment(self):
        root = Path(__file__).resolve().parents[1]/'data/docs/cd3b03464363422487ee708f518fbdb8'
        if not (root/'source.pdf').exists():
            self.skipTest('Local user PDF fixture is unavailable')
        blocks = [LayoutBlock.model_validate(b) for b in json.loads((root/'layout.json').read_text(encoding='utf8'))]
        results = [TranslatedBlock.model_validate(b) for b in json.loads((root/'result.json').read_text(encoding='utf8'))['blocks']]
        with tempfile.TemporaryDirectory() as directory, fitz.open(root/'source.pdf') as original:
            for number in (50, 58):
                output, report = Path(directory)/f'{number}.pdf', {}
                PDFComposerService().compose_page(root/'source.pdf', output, number, blocks, results, report=report)
                self.assertFalse(report['pixel_warnings'])
                with fitz.open(output) as translated:
                    _assert_image_inventory(original[number-1], translated[0])
                    # Compare every screenshot and fixed list icon against the original.
                    for item in original[number-1].get_image_info():
                        rect = fitz.Rect(item['bbox'])
                        if number == 58 and rect.width < 40:
                            continue  # Sentence-internal run icon intentionally moves.
                        clip = fitz.Rect(rect.x0+1, rect.y0+1, rect.x1-1, rect.y1-1)
                        self.assertEqual(original[number-1].get_pixmap(clip=clip).samples,
                                         translated[0].get_pixmap(clip=clip).samples)
                if number == 50:
                    hosts = {b.source_id for b in blocks if b.page == 50 and b.text.startswith('[[ICON:')}
                    for decision in report['layout_decisions']:
                        if decision['source_id'] in hosts:
                            self.assertEqual(decision['align'], 'left')
                    self.assertFalse(report['retained_blocks'])
