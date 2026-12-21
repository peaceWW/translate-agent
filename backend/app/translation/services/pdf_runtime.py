"""Serialize native PDF operations across preview and composition worker threads."""
from concurrent.futures import ThreadPoolExecutor
from functools import partial, wraps
from threading import RLock
from time import perf_counter, sleep
import asyncio
import logging

from app.system.blocking import drain_on_cancel

logger = logging.getLogger(__name__)

_LOCK = RLock()
_PDF_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-runtime")


def serialized_pdf(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        queued = perf_counter()
        with _LOCK:
            started = perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                logger.info('pdf operation=%s lock_wait_seconds=%.3f work_seconds=%.3f',
                            function.__qualname__, started-queued, perf_counter()-started)
    return wrapped


def yield_pdf_thread():
    """Release the GIL so list and progress requests can run during long PDF work."""
    sleep(0)


async def run_pdf(function, *args, **kwargs):
    """Run native PDF work on the dedicated PDF thread, not the default pool."""
    loop = asyncio.get_running_loop()
    return await drain_on_cancel(
        loop.run_in_executor(_PDF_EXECUTOR, partial(function, *args, **kwargs))
    )
