import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.logging_setup import _ATTR_CONFIGURED, setup_logging


def _reset_app_logger() -> logging.Logger:
    app_logger = logging.getLogger("app")
    for handler in list(app_logger.handlers):
        app_logger.removeHandler(handler)
        handler.close()
    if hasattr(app_logger, _ATTR_CONFIGURED):
        delattr(app_logger, _ATTR_CONFIGURED)
    return app_logger


class LoggingSetupTests(unittest.TestCase):
    def tearDown(self):
        _reset_app_logger()

    def test_environment_log_path_and_explicit_override_are_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            ci_path = Path(directory) / 'ci-output' / 'backend-test.log'
            explicit_path = Path(directory) / 'isolated-test.log'
            _reset_app_logger()
            try:
                with patch.dict(os.environ, {'BACKEND_LOG': str(ci_path)}):
                    self.assertEqual(setup_logging(), ci_path)
                    logging.getLogger('app').info('CI log marker')
                    _reset_app_logger()
                    self.assertEqual(setup_logging(explicit_path), explicit_path)
                    logging.getLogger('app').info('isolated log marker')
                    _reset_app_logger()
                self.assertIn('CI log marker', ci_path.read_text(encoding='utf-8'))
                self.assertNotIn('isolated log marker', ci_path.read_text(encoding='utf-8'))
                self.assertIn('isolated log marker', explicit_path.read_text(encoding='utf-8'))
            finally:
                _reset_app_logger()

    def test_writes_app_info_to_backend_log(self):
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "backend.log"
            app_logger = _reset_app_logger()
            try:
                setup_logging(log_path)
                logging.getLogger("app.services.pdf_composer").info(
                    "排版判定 page=1 id=test element=toc | 策略=单元测试"
                )
                for handler in app_logger.handlers:
                    handler.flush()
                text = log_path.read_text(encoding="utf-8")
                self.assertIn("应用日志已写入", text)
                self.assertIn("排版判定 page=1", text)
                self.assertIn("element=toc", text)
                self.assertRegex(
                    text,
                    r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \| test_logging_setup\.py \| \d+ \[INFO\] : 排版判定 page=1",
                )
            finally:
                _reset_app_logger()

    def test_locked_log_file_does_not_crash_startup(self):
        """Shell redirect locking backend.log must not kill uvicorn --reload children."""
        with tempfile.TemporaryDirectory() as directory:
            log_path = Path(directory) / "backend.log"
            app_logger = _reset_app_logger()
            try:
                with patch(
                    "app.core.logging_setup.RotatingFileHandler",
                    side_effect=PermissionError(
                        13, "Permission denied", str(log_path)
                    ),
                ):
                    # Must not raise — previously crashed SpawnProcess on import.
                    setup_logging(log_path)
                logging.getLogger("app.services.pdf_composer").info(
                    "排版判定 page=2 id=locked element=toc"
                )
                self.assertTrue(getattr(app_logger, _ATTR_CONFIGURED, False))
                self.assertTrue(
                    any(
                        isinstance(h, logging.StreamHandler)
                        and not isinstance(h, logging.FileHandler)
                        for h in app_logger.handlers
                    )
                )
                self.assertFalse(
                    any(isinstance(h, logging.FileHandler) for h in app_logger.handlers)
                )
            finally:
                _reset_app_logger()


if __name__ == "__main__":
    unittest.main()
