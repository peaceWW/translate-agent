import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from app.services.translation_trace import emit, trace_scope, traced
from app.services.translation_validation import translation_issue

class TranslationTraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_runs_threads_and_redaction(self):
        @traced('translation')
        async def translate(text):
            await asyncio.to_thread(emit, 'worker', text=text, api_key='hidden', image='data:image/png;base64,AAAA')
            return text
        with tempfile.TemporaryDirectory() as folder:
            async def run(number):
                path = Path(folder) / str(number) / 'translation.jsonl'
                with trace_scope(path, doc_id=str(number), run_id='test', secrets=('custom-token',)):
                    await translate('source ' + str(number) + ' custom-token')
                return path
            paths = await asyncio.gather(run(1), run(2))
            for number, path in enumerate(paths, 1):
                raw = path.read_text(encoding='utf8')
                rows = [json.loads(line) for line in raw.splitlines()]
                self.assertEqual([r['event'] for r in rows], ['start', 'worker', 'finish'])
                self.assertTrue(all(r['doc_id'] == str(number) for r in rows))
                self.assertTrue(all(r['module'] == 'translation' for r in rows))
                for secret in ('custom-token','AAAA','hidden'):
                    self.assertNotIn(secret, raw)
                self.assertIn('[redacted]', raw)
            before = paths[0].read_bytes()
            emit('outside')
            self.assertEqual(paths[0].read_bytes(), before)

    async def test_error_is_logged_and_propagates(self):
        @traced('vision_translation')
        async def fail():
            raise ValueError('failed custom-token')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'translation.jsonl'
            with trace_scope(path, doc_id='d', secrets=('custom-token',)):
                with self.assertRaises(ValueError):
                    await fail()
            rows = [json.loads(line) for line in path.read_text(encoding='utf8').splitlines()]
            self.assertEqual(rows[-1]['event'], 'error')
            self.assertEqual(rows[-1]['error_type'], 'ValueError')
            self.assertEqual(rows[-1]['error'], 'failed [redacted]')

class PercentageCoverageTests(unittest.TestCase):
    def test_missing_tail_is_not_accepted(self):
        self.assertIn('70%', translation_issue('Receiver bandwidth is 70%, reduced to 35%.', '接收器带宽降低到35%。'))

    def test_full_width_and_spaced_percentages_are_accepted(self):
        self.assertIsNone(translation_issue('Bandwidth is 70%, reduced to 35%.', '带宽为７０％，降低到35 %。'))
