"""Regression checks for environment configuration and the reorganized application."""
import ast
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import fitz
import yaml

from app.system.config import get_settings
from app.system.db.database import _engine
from app.system.storage.provider import LocalObjectStore
from app.system.yaml_config import BACKEND_DIR, YAML_FIELDS, config_file_path, save_llm_yaml
from app.translation.services.compose_strategies import _canonical_glyph_text
from app.translation.services.pdf_composer import PDFComposerService


class ProjectBoundaryTests(unittest.TestCase):
    def test_system_modules_do_not_depend_on_translation(self):
        system = BACKEND_DIR / "app" / "system"
        for path in system.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    self.assertFalse((node.module or "").startswith("app.translation"), str(path))
                elif isinstance(node, ast.Import):
                    for imported in node.names:
                        self.assertFalse(imported.name.startswith("app.translation"), str(path))

    def test_public_defaults_list_all_fields_without_credentials(self):
        defaults = BACKEND_DIR / "application.defaults.yml"
        config = yaml.safe_load(defaults.read_text(encoding="utf-8"))
        for section, field in YAML_FIELDS:
            self.assertIn(field, config[section])
        self.assertEqual(config["profile"], "local")
        self.assertEqual(config["server"]["port"], 9010)
        self.assertEqual(config["database"]["url"], "")
        self.assertEqual(config["oidc"]["client_secret"], "")
        self.assertEqual(config["llm"]["api_key"], "")
        self.assertEqual(config["s3"]["access_key"], "")
        self.assertEqual(config["s3"]["secret_key"], "")

    def test_shared_defaults_are_used_only_for_missing_local_yaml(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            defaults = directory / "application.defaults.yml"
            defaults.write_text("profile: local\n", encoding="utf-8")
            with patch("app.system.yaml_config.BACKEND_DIR", directory):
                with patch.dict(os.environ, {"APP_PROFILE": "local", "APP_CONFIG_FILE": str(defaults)}, clear=True):
                    self.assertEqual(config_file_path(), defaults)
                    self.assertEqual(save_llm_yaml({"model": "sample"}), directory / "application-local.yml")
                    self.assertEqual(config_file_path(), directory / "application-local.yml")
                    self.assertEqual(defaults.read_text(encoding="utf-8"), "profile: local\n")
                for profile in ("uat", "prd"):
                    with self.subTest(profile=profile), patch.dict(os.environ, APP_PROFILE=profile):
                        with self.assertRaisesRegex(FileNotFoundError, f"application-{profile}.yml"):
                            config_file_path()

    def test_deployed_yaml_wins_without_mutating_process_environment(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            config = directory / "application-uat.yml"
            config.write_text(
                "profile: uat\napp: {auth_mode: sso}\nserver: {port: 9011, data_dir: sample}\n"
                "log: {file_enabled: false, level: WARNING}\ndatabase: {url: 'sqlite://'}\n",
                encoding="utf-8",
            )
            with patch("app.system.yaml_config.BACKEND_DIR", directory), patch.dict(
                os.environ, APP_PROFILE="uat", APP_CONFIG_FILE=str(directory / "other.yml"),
                AUTH_MODE="local", PORT="9999", DATABASE_URL="ignored"
            ):
                get_settings.cache_clear()
                self.addCleanup(get_settings.cache_clear)
                settings = get_settings()
                self.assertEqual((settings.auth_mode, settings.port), ("sso", 9011))
                self.assertEqual(settings.database_url, "sqlite://")
                self.assertEqual(settings.data_dir, directory / "sample")
                self.assertFalse(settings.log_file_enabled)
                self.assertEqual(settings.log_level, "WARNING")
                self.assertTrue(settings.system_prompt)
                self.assertEqual(os.environ["DATABASE_URL"], "ignored")

    def test_local_storage_can_upload_only_an_optional_translation_copy(self):
        with patch("app.system.storage.provider.ObjectFiles") as storage:
            store = LocalObjectStore(Mock())
            self.assertFalse(store.enabled)
            with self.assertRaises(ValueError):
                store.put("doc", "owner", "source.pdf", b"source")
            store.put("doc", "owner", "translated.pdf", b"result", kind="translated")
            storage.return_value.put.assert_called_once_with(
                "doc", "owner", "translated.pdf", b"result", kind="translated"
            )

    def test_model_yaml_update_preserves_comments_and_multiline_values(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "application-local.yml"
            config.write_text(
                "# profile note\nprofile: local\nllm:\n  # prompt note\n  system_prompt: |\n"
                "    previous text\n  max_tokens: 32\npdf: {region_analysis: true}\n",
                encoding="utf-8",
            )
            prompt = 'Include "quotes", a path \\ and a newline\nHere.'
            save_llm_yaml({"system_prompt": prompt, "model": "openai-compatible"}, config)
            text = config.read_text(encoding="utf-8")
            self.assertIn("# profile note", text)
            self.assertIn("# prompt note", text)
            self.assertEqual(yaml.safe_load(text)["llm"],
                             {"system_prompt": prompt, "model": "openai-compatible", "max_tokens": 32})
        self.assertTrue(yaml.safe_load(text)["pdf"]["region_analysis"])


class SingleMachineModeTests(unittest.TestCase):
    """auth_mode=none keeps the tool usable without accounts or OSS."""

    def test_single_machine_mode_skips_login_and_ownership(self):
        with TemporaryDirectory() as tmp:
            location = Path(tmp)
            config = location / "application-local.yml"
            config.write_text(
                "profile: local\napp: {auth_mode: none, storage_backend: local}\n"
                "server: {data_dir: data}\nlog: {file_enabled: false}\n"
                "database: {url: ''}\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"APP_PROFILE": "local", "APP_CONFIG_FILE": str(config)}, clear=True):
                get_settings.cache_clear()
                _engine.cache_clear()
                try:
                    from app.main import app

                    with TestClient(app) as client:
                        bootstrap = client.get("/api/auth/config").json()
                        self.assertEqual(bootstrap["mode"], "none")
                        self.assertFalse(bootstrap["oss_enabled"])
                        user = client.get("/api/auth/me").json()
                        self.assertEqual((user["id"], user["role"]), ("local", "admin"))
                        self.assertEqual(
                            client.post("/api/auth/login",
                                        json={"username": "alice", "password": "test-password-alice"}).status_code,
                            403,
                        )
                        self.assertEqual(client.get("/api/admin/diagnostics").status_code, 200)
                        self.assertEqual(client.post("/api/terminology", json={"term": "Example"}).status_code, 200)

                        with fitz.open() as pdf:
                            pdf.new_page().insert_text((72, 72), "Example")
                            uploaded = client.post("/api/documents/upload",
                                                   files={"file": ("sample.pdf", pdf.tobytes(), "application/pdf")})
                        self.assertEqual(uploaded.status_code, 200, uploaded.text)
                        doc_id = uploaded.json()["doc_id"]

                        # A record left by an earlier account-based run stays readable.
                        from app.system.db.database import engine
                        from app.translation.services.user_documents import UserDocumentsRepository
                        repository = UserDocumentsRepository(engine)
                        repository.forget_owner(doc_id)
                        repository.add_owner(doc_id, "someone-else")

                        self.assertEqual([meta["doc_id"] for meta in client.get("/api/documents").json()], [doc_id])
                        self.assertEqual(client.get(f"/api/documents/{doc_id}").status_code, 200)
                        self.assertEqual(
                            client.get(f"/api/documents/{doc_id}/pages/1.png", params={"kind": "source"}).status_code,
                            200,
                        )
                finally:
                    if _engine.cache_info().currsize:
                        _engine().dispose()
                    _engine.cache_clear()
                    get_settings.cache_clear()


class TranslationEntryPointTests(unittest.TestCase):
    def test_spa_and_authenticated_document_ownership(self):
        with TemporaryDirectory() as tmp:
            location = Path(tmp)
            config = location / "application-local.yml"
            dist = location / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<title>Test workspace</title>", encoding="utf-8")
            config.write_text(
                "profile: local\napp: {auth_mode: local, storage_backend: local}\n"
                "server: {data_dir: data, frontend_dist: dist}\nlog: {file_enabled: false}\n"
                "database: {url: ''}\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"APP_PROFILE": "local", "APP_CONFIG_FILE": str(config)}, clear=True):
                get_settings.cache_clear()
                _engine.cache_clear()
                try:
                    from app.web import app

                    with TestClient(app) as client:
                        self.assertEqual(client.get("/api/health").json()["status"], "ok")
                        self.assertIn("Test workspace", client.get("/translate/article").text)
                        self.assertEqual(client.get("/api/does-not-exist").status_code, 404)
                        self.assertEqual(client.get("/assets/does-not-exist.js").status_code, 404)
                        self.assertEqual(client.get("/api/documents").status_code, 401)

                        alice = {"username": "alice", "password": "test-password-alice"}
                        bob = {"username": "bob", "password": "test-password-bob"}
                        self.assertEqual(client.post("/api/auth/register", json=alice).status_code, 200)
                        self.assertEqual(client.get("/api/admin/diagnostics").status_code, 403)
                        self.assertEqual(client.post("/api/terminology", json={"term": "Example"}).status_code, 200)
                        with fitz.open() as pdf:
                            pdf.new_page().insert_text((72, 72), "Example")
                            uploaded = client.post("/api/documents/upload",
                                                   files={"file": ("sample.pdf", pdf.tobytes(), "application/pdf")})
                        self.assertEqual(uploaded.status_code, 200, uploaded.text)
                        doc_id = uploaded.json()["doc_id"]
                        self.assertEqual(client.get(f"/api/documents/{doc_id}").status_code, 200)
                        document_url = f"/api/documents/{doc_id}"
                        paths = client.get("/openapi.json").json()["paths"]
                        for filename in ("source.pdf", "translated.pdf"):
                            self.assertNotIn(f"/api/documents/{{doc_id}}/{filename}", paths)
                            self.assertEqual(client.get(f"{document_url}/{filename}").status_code, 404)
                        for kind in ("source", "target"):
                            preview = client.get(f"{document_url}/pages/1.png", params={"kind": kind})
                            self.assertEqual(preview.status_code, 200, preview.text if not preview.is_success else "")
                            self.assertEqual(preview.headers["content-type"], "image/png")
                        self.assertEqual(client.post("/api/auth/logout").status_code, 200)
                        self.assertEqual(client.post("/api/auth/register", json=bob).status_code, 200)
                        self.assertEqual(client.get("/api/documents").json(), [])
                        self.assertEqual(client.get("/api/terminology").json(), [])
                        self.assertEqual(client.get(f"/api/documents/{doc_id}").status_code, 404)
                        self.assertEqual(client.get(f"{document_url}/pages/1.png").status_code, 404)
                finally:
                    if _engine.cache_info().currsize:
                        _engine().dispose()
                    _engine.cache_clear()
                    get_settings.cache_clear()


class ComposeGlyphEquivalenceTests(unittest.TestCase):
    def test_two_em_dash_ligature_matches_translation_dashes(self):
        expected = "摘要——本文介绍接收机。"
        extracted = "摘要⸺本文介绍接收机。"
        self.assertFalse(PDFComposerService._contains_text(expected, extracted))
        self.assertTrue(
            PDFComposerService._contains_text(
                _canonical_glyph_text(expected),
                _canonical_glyph_text(extracted),
            )
        )

    def test_three_em_dash_ligature_matches_translation_dashes(self):
        expected = "说明———补充"
        extracted = "说明⸻补充"
        self.assertTrue(
            PDFComposerService._contains_text(
                _canonical_glyph_text(expected),
                _canonical_glyph_text(extracted),
            )
        )

    def test_missing_dash_still_fails(self):
        expected = "摘要——本文介绍接收机。"
        extracted = "摘要本文介绍接收机。"
        self.assertFalse(
            PDFComposerService._contains_text(
                _canonical_glyph_text(expected),
                _canonical_glyph_text(extracted),
            )
        )


class ListRefreshRuntimeTests(unittest.TestCase):
    def test_pdf_work_runs_on_dedicated_thread(self):
        import asyncio
        from threading import current_thread
        from app.translation.services.pdf_runtime import run_pdf, yield_pdf_thread

        yield_pdf_thread()
        name = asyncio.run(run_pdf(current_thread))
        self.assertTrue(name.name.startswith("pdf-runtime"), name.name)

    def test_list_and_preview_routes_are_async(self):
        source = (BACKEND_DIR / "app" / "translation" / "api" / "documents.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertIsInstance(functions["list_documents"], ast.AsyncFunctionDef)
        self.assertIsInstance(functions["preview_page"], ast.AsyncFunctionDef)
        preview = ast.get_source_segment(source, functions["preview_page"]) or ""
        self.assertIn("await run_pdf(_render_page", preview)
