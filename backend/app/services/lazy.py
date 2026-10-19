"""Thread-safe compatibility facade with no import-time resource acquisition."""
from threading import RLock


class LazyService:
    def __init__(self, factory):
        self._factory = factory
        self._instance = None
        self._lock = RLock()

    def resolve(self):
        with self._lock:
            if self._instance is None:
                self._instance = self._factory()
            return self._instance

    def __getattr__(self, name):
        return getattr(self.resolve(), name)

    def reset(self):
        """Only called after the resolved service has shut down."""
        with self._lock:
            self._instance = None
