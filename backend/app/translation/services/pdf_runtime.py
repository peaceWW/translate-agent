"""Serialize native PDF operations across preview and composition worker threads."""
from functools import wraps
from threading import RLock
from time import perf_counter
import logging

logger = logging.getLogger(__name__)

_LOCK = RLock()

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
