import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.agents.layout_condenser import LayoutCondenser, char_budget_from_decision, compact_units
from app.agents.orchestrator import DocumentAgent
from app.core.config import Settings
from app.models.schemas import DocumentMeta, LLMConfig, TranslatedBlock

SOURCE = 'The receiver integrates for 0.5 UI and resets for 0.5 UI [7].'
LONG_TRANSLATION = '该接收机对输入进行了 0.5 UI 的积分操作，并且随后进行了 0.5 UI 的复位操作 [7]。'
CONDENSED_TRANSLATION = '该接收机积分 0.5 UI 后复位 0.5 UI [7]。'


class _FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    async def chat(self, prompt, config=None, system_prompt=None):
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class BudgetTests(unittest.TestCase):
    def test_compact_units_weights_cjk_and_latin(self):
        self.assertEqual(compact_units('接收机'), 3.0)
        self.assertEqual(compact_units('abc'), 1.5)
        self.assertAlmostEqual(compact_units('接收机abc'), 4.5)
        self.assertEqual(compact_units('a b'), 1.0)  # spaces are free

    def test_char_budget_from_rect_and_font(self):
        # 200×40pt box at 8pt: 4.63 lines × 25 units × 0.9 safety → 104.
        budget = char_budget_from_decision({'bbox': (72, 100, 272, 140), 'min_font_size_tried': 8})
        self.assertEqual(budget, 104)
        self.assertEqual(char_budget_from_decision({'bbox': (), 'min_font_size_tried': 8}), 0)
        self.assertEqual(char_budget_from_decision({'bbox': (72, 100, 272, 140)}), 0)
        self.assertEqual(char_budget_from_decision('not-a-dict'), 0)


class CondenserTests(unittest.IsolatedAsyncioTestCase):
    def block(self, translation=LONG_TRANSLATION, budget=30):
        return {'source_id': 'a', 'type': 'paragraph', 'source_text': SOURCE,
                'translation': translation, 'budget': budget}

    async def run_condense(self, reply, **kwargs):
        llm = _FakeLLM(reply)
        condenser = LayoutCondenser(llm)
        return await condenser.condense([self.block(**kwargs)], target_lang='zh', config=LLMConfig())

    async def test_accepts_information_preserving_condensation(self):
        accepted = await self.run_condense(
            f'[{{"source_id":"a","translated_text":"{CONDENSED_TRANSLATION}","give_up":false}}]')
        self.assertEqual(accepted, {'a': CONDENSED_TRANSLATION})

    async def test_rejects_dropped_quantity(self):
        accepted = await self.run_condense(
            '[{"source_id":"a","translated_text":"该接收机积分后复位 [7]。","give_up":false}]')
        self.assertEqual(accepted, {})

    async def test_rejects_condensation_without_space_gain(self):
        accepted = await self.run_condense(
            f'[{{"source_id":"a","translated_text":"{LONG_TRANSLATION}","give_up":false}}]')
        self.assertEqual(accepted, {})

    async def test_give_up_and_transport_failure_return_nothing(self):
        self.assertEqual(await self.run_condense(
            '[{"source_id":"a","translated_text":"","give_up":true}]'), {})
        self.assertEqual(await self.run_condense(RuntimeError('endpoint down')), {})
        self.assertEqual(await self.run_condense('not json at all'), {})


class CondenseRefitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings(data_dir=Path(self.tmp.name), storage_backend='local', upload_translated_to_oss=False)
        with patch('app.agents.orchestrator.get_settings', return_value=self.settings):
            self.agent = DocumentAgent()
        self.agent._docs['doc'] = DocumentMeta(doc_id='doc', filename='fixture.pdf', created_at='2026-10-15',
                                               page_count=2, status='translating', translation_run_id='run')

    def exhausted_report(self, strategy_id='body_flow'):
        return {
            'retained_blocks': [{'page': 1, 'source_id': 'a',
                                 'reason': '当前排版策略用尽（已试至 7.00pt，可用 100.0×20.0pt），已保留原文'}],
            'layout_decisions': [{'page': 1, 'source_id': 'a', 'strategy_id': strategy_id,
                                  'bbox': (72, 100, 272, 140), 'min_font_size_tried': 8}],
        }

    async def test_rewords_validated_blocks_and_recomposes_the_page(self):
        tb = TranslatedBlock(source_id='a', page=1, type='paragraph', source_text=SOURCE,
                             translated_text=LONG_TRANSLATION, translate=True)
        payloads = []
        compose_inputs = []

        async def fake_condense(payload, *, target_lang, config):
            payloads.append(payload)
            return {'a': CONDENSED_TRANSLATION}

        def fake_compose(source_pdf, output_pdf, page_number, blocks, results, *, report):
            compose_inputs.append([t.translated_text for t in results])
            report.update(retained_blocks=[], translated_blocks=1)

        with patch.object(self.agent.condenser, 'condense', side_effect=fake_condense), \
             patch.object(self.agent.composer, 'compose_page', side_effect=fake_compose):
            retry, page_results, count = await self.agent._condense_and_refit(
                'doc', Path('source.pdf'), 1, [], [tb], self.exhausted_report(),
                target_lang='zh', config=LLMConfig())
        self.assertEqual(count, 1)
        self.assertEqual(payloads[0][0]['budget'], 104)
        self.assertTrue(page_results[0].qa['layout_condensed'])
        self.assertEqual(page_results[0].translated_text, CONDENSED_TRANSLATION)
        self.assertEqual(page_results[0].qa['pre_condense_translation'], LONG_TRANSLATION)
        # Exactly one re-compose, with the condensed text in place.
        self.assertEqual(compose_inputs, [[CONDENSED_TRANSLATION]])
        self.assertEqual(retry['translated_blocks'], 1)

    async def test_toc_terms_and_unknown_blocks_are_never_reworded(self):
        tb = TranslatedBlock(source_id='a', page=1, type='paragraph', source_text=SOURCE,
                             translated_text=LONG_TRANSLATION, translate=True)
        condense = AsyncMock(return_value={'a': '不应出现'})
        compose = AsyncMock()
        for strategy in ('toc_table', 'terms_rows'):
            with patch.object(self.agent.condenser, 'condense', condense), \
                 patch.object(self.agent.composer, 'compose_page', compose):
                _, page_results, count = await self.agent._condense_and_refit(
                    'doc', Path('source.pdf'), 1, [], [tb], self.exhausted_report(strategy),
                    target_lang='zh', config=LLMConfig())
            self.assertEqual(count, 0)
            self.assertEqual(page_results[0].translated_text, LONG_TRANSLATION)
        condense.assert_not_awaited()
        compose.assert_not_called()

    async def test_pages_without_exhausted_blocks_skip_the_llm_entirely(self):
        tb = TranslatedBlock(source_id='a', page=1, type='paragraph', source_text=SOURCE,
                             translated_text=LONG_TRANSLATION, translate=True)
        report = {'retained_blocks': [{'page': 1, 'source_id': 'a', 'reason': '与公式或图形保护区相交，已保留原文'}],
                  'layout_decisions': []}
        condense = AsyncMock()
        with patch.object(self.agent.condenser, 'condense', condense):
            returned, page_results, count = await self.agent._condense_and_refit(
                'doc', Path('source.pdf'), 1, [], [tb], report,
                target_lang='zh', config=LLMConfig())
        self.assertIs(returned, report)
        self.assertEqual(count, 0)
        condense.assert_not_awaited()
