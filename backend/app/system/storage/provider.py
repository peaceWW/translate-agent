"""Object storage providers selected by STORAGE_BACKEND."""
from app.system.storage.s3 import ObjectFiles
from app.system.registry import ProviderRegistry

STORAGE_PROVIDERS = ProviderRegistry("存储")


class LocalObjectStore:
    """Keep local files authoritative and allow optional remote copies of translations."""

    enabled = False

    def __init__(self, settings, client=None):
        self._objects = ObjectFiles(settings, client)
        self.repository = self._objects.repository

    def get(self, doc_id, kind="source"):
        return self.repository.get(doc_id, kind)

    def forget(self, doc_id):
        self.repository.forget(doc_id)

    def put(self, doc_id, user_id, filename, content, kind="source"):
        if kind != "translated":
            raise ValueError("本地存储模式仅支持上传译文")
        return self._objects.put(doc_id, user_id, filename, content, kind=kind)

    def materialize(self, doc_id, path, kind="source"):
        raise FileNotFoundError("本地存储模式不从对象存储恢复文件")

    def delete_objects(self, doc_id):
        # Previous S3 deployments may leave remote rows after switching to local.
        if self.get(doc_id, "source") or self.get(doc_id, "translated"):
            self._objects.delete_objects(doc_id)


def create_s3_store(settings, client=None):
    return ObjectFiles(settings, client)


def create_local_store(settings, client=None):
    return LocalObjectStore(settings, client)


def register_storage_provider(name: str, factory):
    return STORAGE_PROVIDERS.register(name, factory)


def create_storage(settings=None, client=None):
    if settings is None:
        from app.system.config import get_settings
        settings = get_settings()
    return STORAGE_PROVIDERS.create(settings.storage_backend, settings, client)


register_storage_provider("local", create_local_store)
register_storage_provider("s3", create_s3_store)
