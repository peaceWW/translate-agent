"""One ordered, bounded file writer shared by synchronous and asynchronous callers."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import RLock
from time import perf_counter
import logging

from app.system.blocking import drain_on_cancel
from app.translation.services.task_repository import DocumentBusy

logger = logging.getLogger(__name__)


class SnapshotWriter:
    def __init__(self, max_pending=32):
        if max_pending < 1:
            raise ValueError('max_pending must be positive')
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='task-snapshots')
        self._lock = RLock()
        self._pending = set()
        self._closed = False
        self._revision = 0
        self._failure = None
        self.max_pending = max_pending

    def _submit(self, function, args, kwargs):
        # Copy before returning to the caller: later model mutations must never
        # change a queued command. The worker never acquires the agent's lock.
        args, kwargs = deepcopy(args), deepcopy(kwargs)
        with self._lock:
            self._pending = {future for future in self._pending if not future.done()}
            if self._closed:
                raise RuntimeError('snapshot writer is closed')
            if len(self._pending) >= self.max_pending:
                raise DocumentBusy('任务状态写入繁忙，请稍后重试')
            self._revision += 1
            revision = self._revision
            queued = perf_counter()

            def write():
                started = perf_counter()
                try:
                    with self._lock:
                        if self._failure is not None:
                            raise RuntimeError('previous snapshot failed; recovery required') from self._failure
                    return function(*args, **kwargs)
                except Exception as exc:
                    with self._lock:
                        if self._failure is None:
                            self._failure = exc
                    raise
                finally:
                    logger.info('snapshot revision=%s queue_seconds=%.4f write_seconds=%.4f',
                                revision, started - queued, perf_counter() - started)

            future = self._executor.submit(write)
            self._pending.add(future)
            future.add_done_callback(self._finished)
            return future

    def _finished(self, future):
        with self._lock:
            self._pending.discard(future)

    def write(self, function, *args, **kwargs):
        return self._submit(function, args, kwargs).result()

    def recover(self):
        """Explicit failure/retry checkpoint; never reset past an in-flight write."""
        with self._lock:
            if self._failure is None:
                return
            if any(not future.done() for future in self._pending):
                raise DocumentBusy('任务状态仍在写入，请等待完成')
            self._failure = None

    async def submit(self, function, *args, **kwargs):
        return await drain_on_cancel(asyncio.wrap_future(self._submit(function, args, kwargs)))

    async def flush(self):
        with self._lock:
            pending = tuple(self._pending)
        if pending:
            results = await drain_on_cancel(asyncio.gather(
                *(asyncio.wrap_future(f) for f in pending), return_exceptions=True))
            for value in results:
                if isinstance(value, BaseException):
                    raise value

    async def close(self):
        with self._lock:
            self._closed = True
        try:
            await self.flush()
        finally:
            self._executor.shutdown(wait=True)
