import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.core.config import Settings
from app.services.llm import LLMService
from app.services.page_pipeline import ordered_pages
from app.agents.layout_annotator import LayoutAnnotator
from app.models.schemas import LayoutBlock, BBox, BlockType, LLMConfig


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def setUp(self):
        # Circuit/probe state is shared module-wide across LLMService
        # instances; isolate it between tests.
        LLMService.reset_health()

    async def tearDown(self):
        LLMService.reset_health()
    async def test_overlapping_preparation_bounded_and_ordered_publication(self):
        first = asyncio.Event()
        second = asyncio.Event()
        release = asyncio.Event()
        started, published = [], []

        async def prepare(page):
            started.append(page)
            if page == 1:
                first.set()
                await release.wait()
            if page == 2:
                second.set()
            return page

        async def consume():
            async with ordered_pages(prepare, 5, 2) as pages:
                async for page, value in pages:
                    published.append(value)
                    self.assertEqual(page, value)

        task = asyncio.create_task(consume())
        try:
            await asyncio.wait_for(first.wait(), 1)
            await asyncio.wait_for(second.wait(), 1)
            self.assertEqual(started, [1, 2])
            self.assertEqual(published, [])
        finally:
            release.set()
            await task
        self.assertEqual(published, [1, 2, 3, 4, 5])

    async def test_publish_failure_cancels_unpublished_work(self):
        second_started, cancelled = asyncio.Event(), asyncio.Event()
        async def prepare(page):
            if page == 1:
                await second_started.wait()
                return page
            second_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        with self.assertRaisesRegex(ValueError, 'compose failed'):
            async with ordered_pages(prepare, 4, 2) as pages:
                async for _, _ in pages:
                    raise ValueError('compose failed')
        self.assertTrue(cancelled.is_set())

    async def test_model_limit_and_timeout_release_slots(self):
        llm = LLMService()
        llm.settings = Settings(llm_concurrency=2, llm_request_budget_seconds=.05)
        active, peak = 0, 0
        async def request(**kwargs):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.Event().wait()
            finally:
                active -= 1
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=request)))
        results = await asyncio.gather(*(llm._request(client, model='test') for _ in range(5)),
                                       return_exceptions=True)
        self.assertEqual(peak, 2)
        self.assertEqual(active, 0)
        self.assertTrue(all(isinstance(value, TimeoutError) for value in results))
        client.chat.completions.create = AsyncMock(return_value='success')
        self.assertEqual(await llm._request(client, model='test'), 'success')

    async def test_consecutive_failures_trip_fast_fail_then_recover(self):
        from app.services.llm import ModelUnavailable
        llm = LLMService()
        llm.settings = Settings(llm_concurrency=1, llm_failure_threshold=2,
                                llm_failure_cooldown_seconds=.2,
                                llm_health_ttl_seconds=60)
        calls = []
        async def failing(**kwargs):
            calls.append(1)
            raise RuntimeError('api down')
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=failing)))
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await llm._request(client, model='test')
        self.assertEqual(len(calls), 2)
        # Tripped: rejected without reaching the client.
        started = asyncio.get_running_loop().time()
        with self.assertRaises(ModelUnavailable):
            await llm._request(client, model='test')
        self.assertLess(asyncio.get_running_loop().time() - started, 0.1)
        self.assertEqual(len(calls), 2)
        # After the cooldown a probe goes through; success resets the breaker.
        await asyncio.sleep(.25)
        client.chat.completions.create = AsyncMock(return_value='success')
        self.assertEqual(await llm._request(client, model='test'), 'success')
        self.assertEqual(await llm._request(client, model='test'), 'success')

    async def test_availability_probe_down_cached_then_recover(self):
        from app.services.llm import ModelUnavailable
        llm = LLMService()
        llm.settings = Settings(llm_probe_timeout_seconds=.2, llm_health_ttl_seconds=60,
                                llm_health_failure_ttl_seconds=.5)
        cfg = llm.load_config()
        calls = []
        async def failing(**kwargs):
            calls.append(1)
            raise RuntimeError('503 Service is too busy')
        llm._clients[(cfg.api_key or "EMPTY", cfg.base_url)] = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=failing)))
        health = await llm.availability()
        self.assertFalse(health['ok'])
        self.assertEqual(health['status'], 'down')
        self.assertIn('503', health['message'])
        # Cached failure: within the failure TTL no second probe fires.
        await llm.availability()
        self.assertEqual(len(calls), 1)
        with self.assertRaises(ModelUnavailable):
            await llm.ensure_available()
        # After the TTL a probe goes through; success clears the failure count.
        llm._clients[(cfg.api_key or "EMPTY", cfg.base_url)] = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value='ok'))))
        await asyncio.sleep(.55)
        health = await llm.availability()
        self.assertTrue(health['ok'])
        self.assertEqual(health['circuit']['consecutive_failures'], 0)
        self.assertEqual(len(calls), 1)

    async def test_ensure_available_without_evidence_never_probes(self):
        # Cold state: no breaker trip, no cached probe → pre-flight must pass
        # without creating a client or touching the network.
        llm = LLMService()
        self.assertEqual(llm._clients, {})
        await llm.ensure_available()
        self.assertEqual(llm._clients, {})

    async def test_open_circuit_reports_down_without_probing_then_recovers(self):
        LLMService.reset_health()
        llm = LLMService()
        llm.settings = Settings(llm_concurrency=1, llm_failure_threshold=2,
                                llm_failure_cooldown_seconds=.1)
        calls = []
        async def failing(**kwargs):
            calls.append(1)
            raise RuntimeError('api down')
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=failing)))
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await llm._request(client, model='test')
        health = await llm.availability()
        self.assertFalse(health['ok'])
        self.assertIn('熔断', health['message'])
        self.assertTrue(health['circuit']['open'])
        self.assertGreater(health['circuit']['retry_after_seconds'], 0)
        # The breaker already knows: no extra endpoint probe was made.
        self.assertEqual(len(calls), 2)
        # Half-open: once the cooldown lapses, a probe may recover the circuit.
        llm._clients[(llm.load_config().api_key or "EMPTY", llm.load_config().base_url)] = \
            SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(return_value='ok'))))
        await asyncio.sleep(.15)
        health = await llm.availability()
        self.assertTrue(health['ok'])
        self.assertFalse(health['circuit']['open'])
        self.assertEqual(health['circuit']['consecutive_failures'], 0)

    async def test_page_layout_is_local_unless_explicitly_enabled(self):
        from app.application.page_preparation import PagePreparation
        llm = SimpleNamespace(chat=AsyncMock(return_value='{"annotations":[]}'))
        prep = PagePreparation(settings=Settings(_env_file=None), layout_annotator=LayoutAnnotator(llm),
                               renderer=None, translator=None, vision=None, structured=None, page_repair=None)
        heading = LayoutBlock(source_id='heading', page=1, type=BlockType.SECTION,
                              text='Receiver architecture', bbox=BBox(x0=40, y0=30, x1=310, y1=52),
                              meta=dict(source_font_size=14, font_size_hint=14, bold=True))
        local = heading.model_copy(deep=True)
        stats = await prep._annotate([local], LLMConfig(), None)
        self.assertEqual(stats['heuristic'], 1)
        self.assertTrue(local.meta['style']['locked'])
        llm.chat.assert_not_awaited()
        prep.settings.layout_llm_enabled = True
        await prep._annotate([heading], LLMConfig(), None)
        llm.chat.assert_awaited_once()

    async def test_plain_prose_skips_style_model_but_heading_does_not(self):
        llm = SimpleNamespace(chat=AsyncMock(return_value='{"annotations":[]}'))
        annotator = LayoutAnnotator(llm)
        body = LayoutBlock(source_id='body', page=1, type=BlockType.PARAGRAPH,
            text='This is a normal paragraph with several lines of prose and no special formatting.',
            bbox=BBox(x0=40, y0=120, x1=300, y1=165),
            meta=dict(source_font_size=10, font_size_hint=10, page_width=600, page_height=800,
                      line_rects=[[40,120,300,135],[40,135,300,150],[40,150,200,165]]))
        stats = await annotator.annotate_page([body], config=LLMConfig(), only_uncertain=True)
        self.assertEqual(stats['heuristic'], 1)
        llm.chat.assert_not_awaited()
        heading = body.model_copy(deep=True, update=dict(source_id='heading', type=BlockType.SECTION,
                                                       text='Receiver architecture'))
        heading.meta = dict(source_font_size=14, font_size_hint=14, bold=True)
        await annotator.annotate_page([heading], config=LLMConfig(), only_uncertain=True)
        llm.chat.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
