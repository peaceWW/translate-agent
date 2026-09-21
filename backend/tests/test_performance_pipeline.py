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
