from __future__ import annotations

import logging
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.system.config import get_settings

_ATTR_CONFIGURED = "_academic_translate_logging_configured"
LOG_FORMAT = "%(asctime)s | %(filename)s | %(lineno)d [%(levelname)s] : %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
_PROCESS_LOG_PATH: Path | None = None


def build_formatter() -> logging.Formatter:
    """``时间戳 | 文件 | 行号 [LEVEL] : 消息``"""
    return logging.Formatter(fmt=LOG_FORMAT, datefmt=DATE_FORMAT)


def apply_log_format(formatter: logging.Formatter | None = None) -> None:
    """Restyle uvicorn handlers that already exist so they match application logs."""
    formatter = formatter or build_formatter()
    for name in _UVICORN_LOGGERS:
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)


def default_log_path() -> Path:
    """Return the file used by this process when file logging is enabled."""
    global _PROCESS_LOG_PATH
    if _PROCESS_LOG_PATH is None:
        settings = get_settings()
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        directory = settings.config_path(settings.log_dir or "../logs")
        _PROCESS_LOG_PATH = (
            settings.config_path(settings.backend_log)
            if settings.backend_log else directory / f"{settings.log_project_name}-{stamp}.log"
        )
    return _PROCESS_LOG_PATH


def setup_logging(log_path: Path | None = None) -> Path | None:
    """Configure stderr and the optional rotating application log."""
    settings = get_settings()
    path = (log_path or default_log_path()).resolve() if settings.log_file_enabled else None
    app_logger = logging.getLogger("app")
    formatter = build_formatter()
    apply_log_format(formatter)
    if getattr(app_logger, _ATTR_CONFIGURED, False):
        return path

    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
               for h in app_logger.handlers):
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        app_logger.addHandler(stream)

    app_logger.setLevel(settings.log_level)
    app_logger.propagate = False
    setattr(app_logger, _ATTR_CONFIGURED, True)
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                path, maxBytes=settings.log_max_bytes, backupCount=settings.log_backup_count,
                encoding="utf-8",
            )
            handler.setFormatter(formatter)
            app_logger.addHandler(handler)
        except OSError as exc:
            app_logger.warning("无法打开应用日志 %s，继续输出到 stderr（%s）", path, exc)
        else:
            app_logger.info("应用日志已写入 %s", path)
    return path
