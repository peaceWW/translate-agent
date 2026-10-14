"""Offline reproduction for the supplied optical receiver PDF, page 5."""
import asyncio
import json
import os
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from app.agents.vision_translator import VisionTranslationAgent
from app.models.schemas import LLMConfig
from app.services.pdf_parser import PDFParserService
from app.services.translation_trace import trace_scope

SOURCE = Path(os.environ.get('OPTICAL_RECEIVER_PDF', r'D:/xxworkspace/deom/deom/A_22-Gb_s_Time-Interleaved_Low-Power_Optical_Receiver_With_a_Two-Bit_Integrating_Front_End.pdf'))
PARTIAL = '接收器的工作始于对初始完全放电的输入电容积分两个UI内的光电流。积分阶段结束后，使用开关对该电容进行放电。复位阶段持续时间为两个UI。在积分期间有四种可能的波形，对应于四个可能的积分比特组合：00、01、10和11。当PD带宽较高时，这四种波形如图3(c)所示；当PD带宽受限且远低于数据速率时，如图3(d)所示。所有可能性的三角叠加（即眼图）在图3(c)和(d)的最右侧显示。该三角波形代表了前端输入处的符号。'


@unittest.skipUnless(SOURCE.exists(), 'Set OPTICAL_RECEIVER_PDF to the private source PDF')
class OpticalPage5CoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blocks = PDFParserService().parse(SOURCE)
        cls.block = next(b for b in cls.blocks if b.page == 5 and 'The operation of the receiver' in b.text)

    def test_parser_extracts_complete_paragraph_and_vision_payload_keeps_tail(self):
        source=self.block.text
        self.assertGreater(len(source),800)
        self.assertIn('70%',source)
        self.assertIn('35%',source)
        self.assertIn('single stage is given by',source)
        payload=VisionTranslationAgent()._block_payload(self.block)
        self.assertEqual(payload['text_hint'],source)

    def test_screenshot_partial_translation_is_rejected_before_composition(self):
        llm=SimpleNamespace(chat_with_images=AsyncMock(return_value=json.dumps({'translations':[
            {'source_id':self.block.source_id,'translation':PARTIAL}]})))
        with tempfile.TemporaryDirectory() as folder:
            trace = Path(folder) / 'translation.jsonl'
            with trace_scope(trace, doc_id='optical-repro', run_id='page-5'):
                result=asyncio.run(VisionTranslationAgent(llm).translate_page(
                    [self.block],Path('unused.png'),source_lang='en',target_lang='zh',config=LLMConfig(vision_model='mock-vl')))[0]
            rows = [json.loads(line) for line in trace.read_text(encoding='utf8').splitlines()]
            self.assertEqual(rows[0]['page'], 5)
            self.assertIn(self.block.source_id, rows[0]['source_ids'])
            self.assertIn('70%', rows[0]['inputs']['page_blocks'][0]['text'])
            self.assertIn('70%', rows[-1]['output'][0]['qa']['translation_reason'])
        self.assertTrue(result.translated_text.startswith('[翻译失败:'), result.translated_text)
        self.assertIn('70%',str(result.qa))
