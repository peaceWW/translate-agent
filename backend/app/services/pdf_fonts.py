"""Shared CJK body font for insert_htmlbox — Microsoft YaHei (微软雅黑).

Using one explicit @font-face avoids MuPDF Story picking ad-hoc serif/CJK
substitutes per box (which balloons exported PDFs when pages are assembled).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import logging
import os
import sys

import fitz

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# Logical family name referenced by all composer CSS.
CJK_FONT_FAMILY = "TranslateCJK"
_REGULAR_NAME = "yahei-regular.ttf"
_BOLD_NAME = "yahei-bold.ttf"


def _windows_font_dir() -> Path:
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
    return Path(windir) / "Fonts"


def _candidate_regular() -> list[Path]:
    fonts = _windows_font_dir()
    return [
        fonts / "msyh.ttc",
        fonts / "msyh.ttf",
        fonts / "msyhl.ttc",
        fonts / "simhei.ttf",
        fonts / "simsun.ttc",
    ]


def _candidate_bold() -> list[Path]:
    fonts = _windows_font_dir()
    return [
        fonts / "msyhbd.ttc",
        fonts / "msyhbd.ttf",
        fonts / "simhei.ttf",
    ]


def _extract_ttc_face(src: Path, dest: Path, face_index: int = 0) -> None:
    """Write one face from a TTC as a standalone TTF for MuPDF Archive."""
    from fontTools.ttLib import TTCollection

    collection = TTCollection(str(src))
    if face_index >= len(collection.fonts):
        face_index = 0
    font = collection.fonts[face_index]
    dest.parent.mkdir(parents=True, exist_ok=True)
    font.save(str(dest))


def _materialize_face(src: Path, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 1000:
        return dest
    suffix = src.suffix.lower()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".ttc":
        _extract_ttc_face(src, dest, 0)
    else:
        dest.write_bytes(src.read_bytes())
    return dest


@lru_cache(maxsize=1)
def resolve_cjk_font_files() -> tuple[Path, Path | None]:
    """Return (regular_ttf, bold_ttf_or_None) under the app font-cache."""
    cache = get_settings().data_dir / "font-cache" / "cjk"
    cache.mkdir(parents=True, exist_ok=True)
    regular_src = next((p for p in _candidate_regular() if p.exists()), None)
    if regular_src is None:
        raise FileNotFoundError(
            "未找到微软雅黑/黑体字体（msyh.ttc）。请确认 Windows Fonts 目录可用。"
        )
    regular = _materialize_face(regular_src, cache / _REGULAR_NAME)
    bold_src = next((p for p in _candidate_bold() if p.exists()), None)
    bold: Path | None = None
    if bold_src is not None:
        try:
            bold = _materialize_face(bold_src, cache / _BOLD_NAME)
        except Exception as exc:  # noqa: BLE001
            logger.warning("bold CJK font extract failed: %s", exc)
            bold = None
    logger.info("CJK compose font regular=%s bold=%s", regular, bold)
    return regular, bold


def cjk_font_face_css() -> str:
    """@font-face rules for regular (+ bold when available)."""
    regular, bold = resolve_cjk_font_files()
    css = (
        f"@font-face{{font-family:{CJK_FONT_FAMILY};src:url({_REGULAR_NAME});"
        f"font-weight:normal;font-style:normal}}"
    )
    if bold is not None:
        css += (
            f"@font-face{{font-family:{CJK_FONT_FAMILY};src:url({_BOLD_NAME});"
            f"font-weight:bold;font-style:normal}}"
        )
    return css


def cjk_font_archive() -> fitz.Archive:
    """Archive containing YaHei faces for insert_htmlbox."""
    regular, bold = resolve_cjk_font_files()
    archive = fitz.Archive()
    archive.add(regular.read_bytes(), _REGULAR_NAME)
    if bold is not None and bold.exists():
        archive.add(bold.read_bytes(), _BOLD_NAME)
    return archive


def merge_archives(*archives: fitz.Archive | None) -> fitz.Archive:
    """Combine CJK fonts with per-block formula SVG archives."""
    merged = cjk_font_archive()
    seen = {_REGULAR_NAME, _BOLD_NAME}
    for archive in archives:
        if archive is None:
            continue
        names: list[str] = []
        try:
            for group in archive.entry_list:
                if isinstance(group, dict):
                    names.extend(str(n) for n in (group.get("entries") or []))
                elif isinstance(group, (list, tuple)) and group:
                    names.append(str(group[0]))
                elif isinstance(group, str):
                    names.append(group)
        except Exception:  # noqa: BLE001
            continue
        for name in names:
            if not name or name in seen:
                continue
            try:
                data = archive.read_entry(name)
            except Exception:  # noqa: BLE001
                continue
            if data:
                merged.add(data, name)
                seen.add(name)
    return merged


def base_text_css(font_size_pt: float, *, line_height: float, bold: bool, align: str) -> str:
    """Shared body CSS: always YaHei, never generic serif."""
    weight = "bold" if bold else "normal"
    return (
        f"{cjk_font_face_css()}"
        f"* {{margin:0;padding:0}} "
        f"body {{font-family:{CJK_FONT_FAMILY},sans-serif;font-size:{font_size_pt:.1f}pt;"
        f"line-height:{line_height:.2f};color:#000}} "
        f"div {{text-align:{align};font-weight:{weight}}} "
        f"table {{width:100%;border-collapse:collapse}} "
        f"td {{padding:0}}"
    )


def optimize_pdf_fonts(doc: fitz.Document) -> None:
    """Subset embedded fonts in-place to shrink export size."""
    try:
        doc.subset_fonts()
    except Exception as exc:  # noqa: BLE001
        logger.warning("subset_fonts skipped: %s", exc)
