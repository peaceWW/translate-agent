import json
import tempfile
import unittest
from pathlib import Path

import fitz

from app.models.schemas import LayoutBlock, TranslatedBlock
from app.services.document_structure import is_shell_block, field_rows, restore_toc_numbers
from app.services.math_layout import keeps_line_breaks
from app.services.pdf_composer import PDFComposerService
from app.services.translation_validation import is_literal, translation_issue


class DocumentStructureTests(unittest.TestCase):
    def test_shell_commands_remain_executable_and_prose_is_translatable(self):
        command = 'tar xfz GPDK_Adv_DB_<MMDDYY>.tar.gz\ncd APR_stdcell'
        self.assertTrue(is_shell_block(command))
        self.assertTrue(is_literal(command))
        self.assertIsNone(translation_issue(command, command))
        self.assertIsNotNone(translation_issue(command, '解压文件，然后进入目录'))
        self.assertIsNotNone(translation_issue(command, command.replace('APR_stdcell', 'apr_stdcell')))
        self.assertFalse(is_literal('Action 1: Untar the data tar file and change the directory.'))
        self.assertFalse(is_literal('tar files contain design data'))

    def test_long_field_continuation_is_one_field_not_one_prose_paragraph(self):
        source = ('Library: designLib\nCell: BlockTest\nView: layout_withConstraints '
                  '(or my_layout_withConstraints if you added extra\nPROs in the previous steps)\n'
                  'Application: Layout MXL')
        self.assertTrue(keeps_line_breaks(source))
        rows = field_rows(source)
        self.assertEqual(len(rows), 4)
        self.assertIn('extra PROs', rows[2])
        self.assertEqual(field_rows('A paragraph mentions a Library: but is not a form. Cell: example.'), [])

    def test_toc_only_restores_page_number_with_complete_row_mapping(self):
        source = 'Open browser ..... 42\nExtract nets ..... 44\nFeedback ..... 52'
        target = '打开浏览器 ..... 42\n提取网络 ..... 44\n反馈 .....'
        self.assertTrue(restore_toc_numbers(source, target).endswith('52'))
        with self.assertRaises(ValueError):
            restore_toc_numbers(source, '打开浏览器 ..... 42\n反馈 ..... 52')
        with self.assertRaises(ValueError):
            restore_toc_numbers(source, target.replace('44', '45'))

    def test_real_manual_commands_fields_and_toc(self):
        root = Path(__file__).resolve().parents[1]/'data/docs/3670ad38d3a74211a70845b55b23e553'
        if not (root/'source.pdf').exists():
            self.skipTest('Local PDF fixture is unavailable')
        blocks = [LayoutBlock.model_validate(b) for b in json.loads((root/'layout.json').read_text(encoding='utf8'))]
        results = [TranslatedBlock.model_validate(b) for b in json.loads((root/'result.json').read_text(encoding='utf8'))['blocks']]
        with tempfile.TemporaryDirectory() as directory:
            for number in (3, 6, 31):
                output, report = Path(directory)/f'{number}.pdf', {}
                PDFComposerService().compose_page(root/'source.pdf', output, number, blocks, results, report=report)
                self.assertFalse(report['retained_blocks'])
                with fitz.open(output) as doc:
                    text = doc[0].get_text()
                    if number == 6:
                        self.assertIn('tar xfz GPDK_Adv_DB_<MMDDYY>.tar.gz', text)
                        self.assertIn('cd APR_stdcell', text)
                    elif number == 31:
                        lines = [line for block in doc[0].get_text('dict')['blocks']
                                 for line in block.get('lines', [])]
                        baselines = []
                        for label in ('库：', '单元：', '视图：', '应用：'):
                            matching = [line for line in lines if label in ''.join(s['text'] for s in line['spans'])]
                            self.assertEqual(len(matching), 1)
                            baselines.append(matching[0]['bbox'][1])
                        self.assertEqual(len(set(baselines)), 4)
                        self.assertEqual(baselines, sorted(baselines))
                    else:
                        self.assertIn('打开布线结果浏览器', text)
                        self.assertIn('反馈', text)

            # Missing an entire target row must keep ALL source rows, including
            # the first row adjacent to the preceding translated TOC block.
            invalid = [r.model_copy(deep=True) for r in results]
            last = next(r for r in invalid if r.page == 3 and 'Open the Routing Results Browser' in r.source_text)
            last.translated_text = '\n'.join(last.translated_text.splitlines()[:-1])
            output, report = Path(directory)/'retained.pdf', {}
            PDFComposerService().compose_page(root/'source.pdf', output, 3, blocks, invalid, report=report)
            self.assertTrue(report['retained_blocks'])
            with fitz.open(output) as doc:
                self.assertIn('Open the Routing Results Browser', doc[0].get_text())
                self.assertIn('Feedback', doc[0].get_text())
