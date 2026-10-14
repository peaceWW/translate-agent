from fastapi import APIRouter, Depends, HTTPException
from app.models.schemas import LLMConfig
from app.core.config import get_settings
from app.services.llm import LLMService
from app.api.auth import current_user
from app.services.accounts import user_config, save_user_config, QWEN_URL

router = APIRouter(prefix='/api/llm', tags=['personal models'], dependencies=[Depends(current_user)])
service = LLMService()
KEY_FIELDS = ('api_key', 'translation_api_key', 'vision_api_key')


def masked(cfg):
    public = cfg.model_copy(deep=True)
    for key in KEY_FIELDS:
        if getattr(public, key):
            setattr(public, key, '****')
    return public



def mask_config(config: LLMConfig) -> LLMConfig:
    masked = config.model_copy()
    for field in ("api_key", "translation_api_key", "vision_api_key"):
        if getattr(masked, field):
            setattr(masked, field, "****")
    return masked


@router.get("/preset/deepseek")
async def get_deepseek_preset() -> LLMConfig:
    return mask_config(service.deepseek_config())

@router.get('/config')
@router.get('/config/raw', deprecated=True)
async def get_config(user=Depends(current_user)):
    return masked(service.normalize_config(user_config(user['id'])))


def resolve(config, user):
    current = user_config(user['id'])
    cfg = (config or current).model_copy(deep=True)
    for key in KEY_FIELDS:
        if getattr(cfg, key) == '****':
            setattr(cfg, key, getattr(current, key))
    cfg = service.normalize_config(cfg)
    # Prevent reuse of the system key at a user-chosen endpoint.
    default_key = get_settings().default_qwen_api_key
    for effective in (cfg, cfg.effective_translation_config(), cfg.effective_vision_config()):
        if default_key and effective.api_key == default_key and effective.base_url.rstrip('/') != QWEN_URL:
            raise HTTPException(400, '切换服务地址后请填写该服务的个人 API Key，系统默认 Key 仅用于通义千问。')
    cfg.protected_terms = []
    return cfg


@router.put('/config')
async def save_config(config: LLMConfig, user=Depends(current_user)):
    cfg = resolve(config,user)
    save_user_config(user['id'], cfg)
    return masked(cfg)

@router.post('/test')
async def test_connection(config: LLMConfig | None = None, user=Depends(current_user)):
    return await service.test_connection(resolve(config, user))
