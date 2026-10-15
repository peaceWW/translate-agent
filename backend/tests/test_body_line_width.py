import json
import tempfile
import unittest
from pathlib import Path

import fitz
from app.models.schemas import LayoutBlock, TranslatedBlock
from app.services.pdf_composer import PDFComposerService, _body_line_right_limit, _expand_rect_horizontally


class BodyLineWidthTests(unittest.TestCase):
    def block(self, name, x0, x1, y):
        return LayoutBlock(source_id=name, page=1, type='paragraph', text='Example sentence.',
                           bbox=dict(x0=x0, y0=y, x1=x1, y1=y+12))

    def test_column_width_requires_evidence_and_respects_other_column(self):
        line = self.block('line', 72, 250, 100)
        self.assertEqual(_body_line_right_limit(line, [line]), 250)
        neighbour = self.block('body', 72, 540, 120)
        self.assertEqual(_body_line_right_limit(line, [line, neighbour]), 540)
        column = self.block('column', 310, 540, 130)
        self.assertEqual(_body_line_right_limit(line, [line, neighbour, column]), 304)
        rect = _expand_rect_horizontally(fitz.Rect(72, 100, 250, 120), 350,
                                        fitz.Rect(0, 0, 552, 792), [fitz.Rect(280, 100, 340, 120)],
                                        preserve_left=True)
        self.assertLess(rect.x1, 280)
        self.assertEqual(rect.x0, 72)

    def test_real_sentence_stays_on_one_line_with_one_point_body_reduction(self):
        root = Path(__file__).resolve().parents[1]/'data/docs/cd3b03464363422487ee708f518fbdb8'
        if not (root/'source.pdf').exists():
            self.skipTest('Local PDF fixture is unavailable')
        blocks = [LayoutBlock.model_validate(x) for x in json.loads((root/'layout.json').read_text(encoding='utf8'))]
        results = [TranslatedBlock.model_validate(x) for x in json.loads((root/'result.json').read_text(encoding='utf8'))['blocks']]
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/'page.pdf'
            PDFComposerService().compose_page(root/'source.pdf', output, 6, blocks, results, report={})
            with fitz.open(output) as doc:
                lines = [line for block in doc[0].get_text('dict')['blocks'] for line in block.get('lines', [])]
                matching = [line for line in lines if 'IC23.1' in ''.join(s['text'] for s in line['spans'])]
                self.assertEqual(len(matching), 1)
                self.assertIn('Virtuoso', ''.join(s['text'] for s in matching[0]['spans']))
                self.assertIn('MXL', ''.join(s['text'] for s in matching[0]['spans']))
                self.assertTrue(all(abs(s['size']-11) < .1 for s in matching[0]['spans']))

