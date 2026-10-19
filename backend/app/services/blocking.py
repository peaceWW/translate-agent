"""Cancellation-safe boundary for blocking operations which may still mutate files."""
import asyncio
from functools import partial


async def drain_on_cancel(awaitable):
    """Do not release a run's ownership while its worker is still writing.

    Repeated cancellation is possible during shutdown; keep draining in that case.
    The caller still observes cancellation after the operation has settled.
    """
    task = asyncio.ensure_future(awaitable)
    cancelled = False
    while True:
        try:
            value = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
            if task.done():
                break
        except Exception:
            if not cancelled:
                raise
            break
    if cancelled:
        # Retrieve any error to avoid an unhandled-task warning. The lifecycle
        # records cancellation and conservatively keeps the output unavailable.
        if task.done() and not task.cancelled():
            task.exception()
        raise asyncio.CancelledError()
    return value


async def run_blocking(function, *args, **kwargs):
    return await drain_on_cancel(asyncio.to_thread(partial(function, *args, **kwargs)))
