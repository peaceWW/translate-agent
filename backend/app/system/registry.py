"""Name-to-factory registry used by configurable system providers."""


class ProviderRegistry:
    def __init__(self, kind: str):
        self.kind = kind
        self._factories = {}

    def register(self, name: str, factory):
        key = (name or "").strip()
        if not key:
            raise ValueError(f"{self.kind} 实现名称不能为空")
        self._factories[key] = factory
        return factory

    def require(self, name: str):
        key = (name or "").strip()
        factory = self._factories.get(key)
        if factory is None:
            known = ", ".join(sorted(self._factories)) or "无"
            raise ValueError(f"未知{self.kind}实现 {key or '(空)'}，可选：{known}")
        return factory

    def create(self, name: str, *args, **kwargs):
        return self.require(name)(*args, **kwargs)

    def names(self):
        return tuple(sorted(self._factories))
