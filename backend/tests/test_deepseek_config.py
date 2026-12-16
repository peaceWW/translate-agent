import json
import tempfile
import unittest
from pathlib import Path

from app.api.llm import mask_config
from app.core.config import Settings
from app.models.schemas import LLMConfig
from app.services.llm import LLMService


class DeepseekConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = LLMService()
        self.service.settings = Settings(_env_file=None, data_dir=Path(self.temp.name),
                                         deepseek_api_key="test-fixed-key")

    def test_defaults_and_read_only_roles(self):
        cfg = self.service.load_config()
        for prefix in ("", "translation_", "vision_"):
            self.assertEqual(getattr(cfg, prefix + "model"), "deepseek-flash")
            self.assertEqual(getattr(cfg, prefix + "api_key"), "test-fixed-key")
        self.assertEqual(cfg.max_tokens, 16384)
        self.assertTrue(cfg.has_vision_model())
        cfg.max_tokens = 4096
        cfg.model = "tampered"
        cfg.api_key = "tampered"
        cfg.base_url = "https://example.org"
        cfg.translation_api_key = "tampered"
        cfg.vision_base_url = "https://example.org"
        saved = self.service.save_config(cfg)
        self.assertEqual(saved.max_tokens, 16384)
        self.assertEqual(saved.model, "deepseek-flash")
        self.assertEqual(saved.api_key, "test-fixed-key")
        self.assertEqual(saved.translation_api_key, "test-fixed-key")
        self.assertEqual(saved.vision_base_url, "https://api.deepseek.com/v1")

    def test_other_models_are_forced_to_deepseek_and_reload(self):
        cfg = LLMConfig(provider="custom", model="text-model", api_key="other-key",
                        base_url="https://example.org/v1", translation_model="translator",
                        vision_model="vision-model")
        self.assertEqual(self.service.save_config(cfg), self.service.deepseek_config())
        self.assertEqual(self.service.load_config(), self.service.deepseek_config())

    def test_deepseek_role_on_other_provider_is_locked(self):
        cfg = LLMConfig(provider="custom", model="other", base_url="https://example.org",
                        translation_model="deepseek-chat", translation_api_key="tampered")
        result = self.service.normalize_config(cfg)
        self.assertEqual(result.model, "deepseek-flash")
        self.assertEqual(result.translation_model, "deepseek-flash")
        self.assertEqual(result.translation_api_key, "test-fixed-key")

    def test_legacy_deepseek_config_is_normalized(self):
        self.service.settings.config_path.write_text(json.dumps({"provider": "deepseek",
                    "model": "deepseek-chat", "api_key": "old-key"}), encoding="utf-8")
        cfg = self.service.load_config()
        self.assertEqual(cfg.model, "deepseek-flash")
        self.assertEqual(cfg.api_key, "test-fixed-key")

    def test_preset_follows_environment_settings(self):
        self.service.settings = Settings(_env_file=None, deepseek_api_key="test-fixed-key",
                                         llm_base_url="http://192.168.21.199:8008/v1",
                                         llm_model="DeepSeek-V4.1-Flash-1017", llm_api_key="local")
        cfg = self.service.normalize_config(LLMConfig(provider="custom", model="tampered",
                                         base_url="https://example.org", api_key="tampered"))
        for prefix in ("", "translation_", "vision_"):
            self.assertEqual(getattr(cfg, prefix + "model"), "DeepSeek-V4.1-Flash-1017")
            self.assertEqual(getattr(cfg, prefix + "base_url"), "http://192.168.21.199:8008/v1")
            self.assertEqual(getattr(cfg, prefix + "api_key"), "local")

    def test_all_api_keys_are_masked(self):
        cfg = self.service.deepseek_config()
        masked = mask_config(cfg)
        for field in ("api_key", "translation_api_key", "vision_api_key"):
            self.assertEqual(getattr(masked, field), "****")
        self.assertEqual(cfg.api_key, "test-fixed-key")
