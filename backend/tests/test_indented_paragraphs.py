import tempfile
import unittest
from pathlib import Path

import fitz

from app.agents.layout_annotator import LayoutAnnotator
from app.models.schemas import BlockType, TranslatedBlock
from app.services.pdf_parser import PDFParserService, _split_line_records_into_paragraphs
from app.services.pdf_composer import PDFComposerService
from app.services.semantic_builder import build_semantic_units


def lines(items):
    return [dict(text=text, bbox=[x, 100 + i * 12, right, 110 + i * 12],
                 empty=False, has_sup=False, has_sub=False)
            for i, (text, x, right) in enumerate(items)]


class IndentedParagraphTests(unittest.TestCase):
    def test_equal_leading_new_indent_is_a_paragraph(self):
        records = lines([
            ('In order to understand the receiver', 50, 290),
            ('we study this circuit in detail.', 40, 250),
            ('Fig. 2 gives another example of the', 50, 290),
            ('voltage response in this circuit.', 40, 240),
        ])
        groups = _split_line_records_into_paragraphs(records)
        self.assertEqual([len(g) for g in groups], [2, 2])
        self.assertEqual(groups[1][0]['paragraph_break_before'], 'indent')

    def test_wrapped_sentence_does_not_split(self):
        records = lines([
            ('We evaluate the behavior of', 50, 290),
            ('the receiver and its output', 40, 290),
            ('During normal system operation', 50, 290),
            ('under typical conditions.', 40, 240),
        ])
        self.assertEqual(len(_split_line_records_into_paragraphs(records)), 1)

    def test_hanging_list_and_centered_equation_do_not_split(self):
        for middle, x in [('2. Perform the next operation', 50), ('V = I R', 130)]:
            records = lines([('List of setup instructions',40,290), ('Complete this step.',40,230),
                             (middle,x,290), ('Following instruction text.',40,290)])
            self.assertEqual(len(_split_line_records_into_paragraphs(records)), 1)

    def test_real_two_column_page_keeps_natural_paragraphs(self):
        source = Path(__file__).resolve().parents[1] / 'data/docs/06ba33b4cd7a42f1a506a65d4f36674e/source.pdf'
        if not source.exists():
            self.skipTest('Local user PDF is not part of the repository')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blocks = [b for b in PDFParserService().parse(source, root/'assets') if b.page == 2]
            first = next(b for b in blocks if b.text.startswith('In order to understand'))
            second = next(b for b in blocks if b.text.startswith('Fig. 2 gives'))
            right = next(b for b in blocks if b.text.startswith('Employing analog'))
            self.assertNotIn('Fig. 2 gives', first.text)
            self.assertEqual(second.type, BlockType.PARAGRAPH)
            self.assertLess(first.bbox.x1, right.bbox.x0)
            self.assertLess(first.bbox.y1, second.bbox.y0)
            LayoutAnnotator().annotate_page_heuristic(blocks)
            self.assertTrue(all(b.translate and not b.meta.get('merge_into') for b in [first,second,right]))
            units = build_semantic_units(blocks)
            self.assertTrue(any(u.primary_source_id == second.source_id for u in units))
            translations = [
                '为了理解可靠符号检测，我们考察图 1 所示的接收器。输入信号先经 ADC 数字化，再进行数字均衡。低损耗信道能够可靠检测信号，高损耗信道则需要额外均衡。',
                '图 2 进一步展示两个信道的 BER 电压浴缸曲线，每条曲线表示错误检测不可靠“0”或“1”符号的概率。',
            ]
            translated = [TranslatedBlock(source_id=b.source_id,page=2,type=b.type,source_text=b.text,
                translated_text=t,translate=True) for b,t in zip([first,second], translations)]
            report = {}
            PDFComposerService().compose_page(source,root/'out.pdf',2,blocks,translated,report=report)
            outcomes = {r['source_id']: r for r in report['block_outcomes']}
            self.assertEqual(outcomes[first.source_id]['layout_status'], 'inserted')
            self.assertEqual(outcomes[second.source_id]['layout_status'], 'inserted')
            with fitz.open(root/'out.pdf') as doc:
                spans = [s for b in doc[0].get_text('dict')['blocks'] for l in b.get('lines',[]) for s in l['spans']]
                a = next(s for s in spans if s['text'].startswith('为了'))
                b = next(s for s in spans if s['text'].startswith('图'))
                self.assertGreater(b['bbox'][1], a['bbox'][3] + 20)
                self.assertAlmostEqual(a['bbox'][0], first.bbox.x0 + first.meta['first_line_indent'] + 1, delta=1)
                self.assertAlmostEqual(b['bbox'][0], second.bbox.x0 + second.meta['first_line_indent'] + 1, delta=1)


if __name__ == '__main__':
    unittest.main()
