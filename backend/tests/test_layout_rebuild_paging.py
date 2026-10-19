import unittest
from pathlib import Path
from unittest.mock import Mock

from app.agents.orchestrator import DocumentAgent
from app.models.schemas import DocumentMeta, TranslateResult, QASummary


class LayoutRebuildPagingTests(unittest.TestCase):
    def agent(self):
        agent = object.__new__(DocumentAgent)
        meta = DocumentMeta(doc_id='doc', filename='source.pdf', page_count=3,
                            created_at='2026-10-14', translated_pages=[1, 3])
        result = TranslateResult(doc_id='doc', status='completed', progress=100)
        agent.get_meta = Mock(return_value=meta)
        agent.get_result = Mock(return_value=result)
        agent.get_layout = Mock(return_value=[])
        agent._doc_dir = Mock(return_value=Path('unused-test-directory'))
        agent.source_pdf_path = Mock(return_value=Path('source.pdf'))
        agent.output_pdf_path = Mock(return_value=Path('target.pdf'))
        agent.parser = Mock()
        agent.parser.parse.return_value = []
        agent.layout_annotator = Mock()
        agent.composer = Mock()
        agent.composer.compose.side_effect = AssertionError('Whole-document composition is forbidden')
        agent.store = Mock()
        agent.writer = Mock()
        agent.writer.write.side_effect = lambda fn, *args: fn(*args)
        agent.qa = Mock()
        agent.qa.check.return_value = QASummary()
        agent._layouts = {}
        agent._save_result = Mock()
        agent._save_index = Mock()
        return agent, meta, result

    def test_rebuild_checks_pages_individually_and_preserves_untranslated_page(self):
        agent, meta, result = self.agent()
        def compose(source, target, page, blocks, translated, *, report):
            report.update(translated_blocks=page, protected_regions_checked=2,
                          coverage_counts={'translated/inserted': page})
        agent.composer.compose_page.side_effect = compose
        self.assertIs(agent._rebuild_layout('doc'), result)
        self.assertEqual([c.args[2] for c in agent.composer.compose_page.call_args_list], [1, 3])
        files = agent.composer.assemble_pages.call_args.args[2]
        self.assertEqual(len(files), 3)
        self.assertIsNone(files[1])
        self.assertEqual(result.layout_report['translated_blocks'], 4)
        self.assertEqual(result.layout_report['protected_regions_checked'], 4)
        self.assertEqual(result.layout_report['coverage_counts'], {'translated/inserted': 4})
        self.assertTrue(meta.output_ready)
        self.assertEqual(meta.progress, 100)
        self.assertIsNone(meta.current_page)

    def test_failed_page_never_assembles_or_publishes_result(self):
        agent, meta, result = self.agent()
        agent.composer.compose_page.side_effect = ValueError('protected pixels changed')
        with self.assertRaisesRegex(ValueError, 'protected pixels'):
            agent._rebuild_layout('doc')
        agent.composer.assemble_pages.assert_not_called()
        agent._save_result.assert_not_called()
        agent.store.save_layout.assert_not_called()
        self.assertFalse(meta.output_ready)
