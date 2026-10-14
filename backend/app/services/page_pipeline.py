"""Bounded preparation window independent of ordered page publication."""
import asyncio
from contextlib import asynccontextmanager


@asynccontextmanager
async def ordered_pages(prepare, page_count: int, concurrency: int, prefetch: int | None = None):
    if concurrency < 1 or page_count < 0:
        raise ValueError('invalid page pipeline limits')
    window = max(concurrency, prefetch or concurrency)
    semaphore = asyncio.Semaphore(concurrency)
    tasks = {}
    next_page = 1

    async def bounded(page):
        async with semaphore:
            return await prepare(page)

    def fill():
        nonlocal next_page
        while next_page <= page_count and len(tasks) < window:
            tasks[next_page] = asyncio.create_task(bounded(next_page))
            next_page += 1

    async def results():
        fill()
        for page in range(1, page_count + 1):
            value = await tasks[page]
            del tasks[page]
            # Prepare the next page while the consumer composes this one.
            fill()
            yield page, value

    try:
        yield results()
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
