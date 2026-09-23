import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import fitz
from app.services.pdf_parser import PDFParserService
from app.services.pdf_text import font_control_maps

class SelectedPageParsingTests(unittest.TestCase):
    def test_selected_pages_skip_unselected_extraction_and_match_full_parse(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'sample.pdf'
            with fitz.open() as doc:
                for number in range(1, 5):
                    page = doc.new_page()
                    page.insert_text((40, 70), f'Original paragraph on page {number}.')
                    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 60), False)
                    pix.clear_with(120)
                    page.insert_image(fitz.Rect(40,100,100,160), pixmap=pix)
                doc.save(source)
            parser = PDFParserService()
            with patch('app.services.pdf_parser.font_control_maps', wraps=font_control_maps) as extract:
                selected = parser.parse(source, root / 'selected', pages=[4, 2, 2])
                self.assertEqual(extract.call_count, 2)
            self.assertEqual({b.page for b in selected}, {2, 4})
            self.assertEqual({p.name.split('_')[0] for p in (root / 'selected').glob('*.png')}, {'p2','p4'})
            full = parser.parse(source, root / 'full')
            def signature(block):
                return (block.page, block.type, block.text, block.bbox.model_dump(), block.translate)
            self.assertEqual([signature(b) for b in selected], [signature(b) for b in full if b.page in {2,4}])
            self.assertEqual(parser.parse(source, pages=[]), [])
            with self.assertRaises(ValueError):
                parser.parse(source, pages=[5])
