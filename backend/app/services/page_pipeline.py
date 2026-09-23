"""Bounded model preparation; publication remains ordered and sequential."""
import asyncio
from contextlib import asynccontextmanager


@asynccontextmanager
async def ordered_pages(prepare, page_count: int, concurrency: int):
    tasks = {}
    next_page = 1

    def fill():
        nonlocal next_page
        while next_page <= page_count and len(tasks) < concurrency:
            tasks[next_page] = asyncio.create_task(prepare(next_page))
            next_page += 1

    async def results():
        fill()
        for page in range(1, page_count + 1):
            value = await tasks[page]
            # Keep the current page in the window until it has been published.
            yield page, value
            del tasks[page]
            fill()

    try:
        yield results()
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
