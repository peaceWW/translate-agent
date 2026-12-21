"""Model providers selected by MODEL_PROVIDER."""
from app.system.registry import ProviderRegistry
from app.system.model.client import LLMService

MODEL_PROVIDERS = ProviderRegistry("模型")


def create_openai_compat(settings=None):
    service = LLMService()
    if settings is not None:
        service.settings = settings
    return service


def register_model_provider(name: str, factory):
    return MODEL_PROVIDERS.register(name, factory)


def create_model_service(settings=None):
    if settings is None:
        from app.system.config import get_settings
        settings = get_settings()
    return MODEL_PROVIDERS.create(settings.model_provider, settings)


register_model_provider("openai_compat", create_openai_compat)
