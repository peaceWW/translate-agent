"""Application logging for ``app.*`` (incl. 排版判定).

Start scripts redirect uvicorn stderr to ``.runtime/backend.log``. Opening that
same path with ``RotatingFileHandler`` fails on Windows (Permission denied)
while the redirect holds the file — and crashes uvicorn ``--reload`` workers.

Strategy:
1. Always attach a stderr ``StreamHandler`` (captured into backend.log by scripts).
2. Best-effort ``RotatingFileHandler`` on the same path; skip quietly if locked.
"""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

_ATTR_CONFIGURED = "_academic_translate_logging_configured"


def default_log_path() -> Path:
    """``<repo>/.runtime/backend.log`` — matches ``scripts/common.ps1`` Get-LogFile backend."""
    # backend/app/core/logging_setup.py → parents[3] = repo root
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / ".runtime" / "backend.log"


def setup_logging(log_path: Path | None = None) -> Path:
    """Attach app handlers; an explicit path overrides the environment default."""
    path = Path(log_path or os.environ.get("BACKEND_LOG", "") or default_log_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    resolved = str(path.resolve())

    app_logger = logging.getLogger("app")
    if getattr(app_logger, _ATTR_CONFIGURED, False):
        return path

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # stderr first — under scripts/start this is redirected to backend.log.
    has_stream = any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in app_logger.handlers
    )
    if not has_stream:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(logging.INFO)
        stream_handler.setFormatter(formatter)
        app_logger.addHandler(stream_handler)

    file_error: OSError | None = None
    has_file = any(
        isinstance(h, logging.FileHandler)
        and getattr(h, "baseFilename", None) == resolved
        for h in app_logger.handlers
    )
    if not has_file:
        try:
            file_handler = RotatingFileHandler(
                path,
                maxBytes=10 * 1024 * 1024,
                backupCount=5,
                encoding="utf-8",
                delay=True,
            )
            # Force-open once so PermissionError surfaces here, not on first log.
            file_handler.stream = file_handler._open()
            file_handler.setLevel(logging.INFO)
            file_handler.setFormatter(formatter)
            app_logger.addHandler(file_handler)
        except OSError as exc:
            file_error = exc

    app_logger.setLevel(logging.INFO)
    # Keep records on the ``app`` tree — uvicorn has its own handlers.
    app_logger.propagate = False
    setattr(app_logger, _ATTR_CONFIGURED, True)

    if file_error is None and any(isinstance(h, logging.FileHandler) for h in app_logger.handlers):
        app_logger.info("应用日志已写入 %s（同时输出到 stderr）", resolved)
    else:
        app_logger.info(
            "应用日志经 stderr 输出；若用 scripts 启动会进入 %s"
            "（未独占打开该文件%s）",
            resolved,
            f": {file_error}" if file_error else "",
        )
    return path
