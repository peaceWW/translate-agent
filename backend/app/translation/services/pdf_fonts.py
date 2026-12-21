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
import hashlib
import unicodedata

import fitz

from app.system.config import get_settings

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


def _extract_ttc_face(src: Path, dest: Path, face_index: int | None = None) -> None:
    """Write one face from a TTC as a standalone TTF for MuPDF Archive."""
    from fontTools.ttLib import TTCollection

    collection = TTCollection(str(src), lazy=True)
    try:
        if face_index is None:
            face_index = next((i for i, font in enumerate(collection.fonts)
                               if 'cjksc' in (font['name'].getDebugName(6) or '').lower()), 0)
        if face_index >= len(collection.fonts):
            face_index = 0
        font = collection.fonts[face_index]
        cmap = font.getBestCmap()
        # Noto's localized digit alternates have no Unicode cmap entries.
        # MuPDF otherwise emits private-use characters when copying field values.
        if 'GSUB' in font:
            gsub = font['GSUB'].table
            digits = {cmap.get(ord(c)) for c in '0123456789'}
            mapped = set(cmap.values())
            for feature in gsub.FeatureList.FeatureRecord:
                if feature.FeatureTag != 'locl':
                    continue
                for index in feature.Feature.LookupListIndex:
                    for subtable in gsub.LookupList.Lookup[index].SubTable:
                        mapping = getattr(subtable, 'mapping', {})
                        for glyph in digits & mapping.keys():
                            if mapping[glyph] not in mapped:
                                del mapping[glyph]
        # Duplicate CJK compatibility mappings can make MuPDF's ToUnicode map
        # prefer e.g. U+F9CA over the source U+6D41. Keep the canonical mapping.
        for table in font['cmap'].tables:
            if not table.isUnicode():
                continue
            for code, glyph in list(table.cmap.items()):
                if code in (0xAD, 0x2011) and table.cmap.get(ord('-')) == glyph:
                    del table.cmap[code]
                    continue
                if not (0xF900 <= code <= 0xFAFF or 0x2F800 <= code <= 0x2FA1F):
                    continue
                canonical = unicodedata.normalize('NFKC', chr(code))
                if len(canonical) == 1 and ord(canonical) != code and table.cmap.get(ord(canonical)) == glyph:
                    del table.cmap[code]
        dest.parent.mkdir(parents=True, exist_ok=True)
        font.save(str(dest))
    finally:
        collection.close()


def _materialize_face(src: Path, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 1000:
        return dest
    suffix = src.suffix.lower()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".ttc":
        _extract_ttc_face(src, dest)
    else:
        dest.write_bytes(src.read_bytes())
    return dest


@lru_cache(maxsize=2)
def resolve_cjk_font_files(profile: str = "yahei") -> tuple[Path, Path | None]:
    """Return (regular_ttf, bold_ttf_or_None) under the app font-cache."""
    # Deployment can supply portable font files without Windows Fonts.
    prefix = 'CJK_SERIF' if profile == 'simsun' else 'CJK_SANS'
    settings = get_settings()
    configured = getattr(settings, (prefix + '_REGULAR').lower())
    if configured:
        regular = settings.config_path(configured)
        bold = settings.config_path(getattr(settings, (prefix + '_BOLD').lower()) or configured)
        if not regular.is_file() or not bold.is_file():
            raise FileNotFoundError(f'{prefix} font files are missing')
        def materialize_configured(path: Path) -> Path:
            if path.suffix.lower() != '.ttc':
                return path
            stat = path.stat()
            key = hashlib.sha256(f'sc-v2:{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}'.encode()).hexdigest()[:20]
            cache = get_settings().data_dir / 'font-cache' / 'cjk' / f'{key}.ttf'
            return _materialize_face(path, cache)
        regular, bold = materialize_configured(regular), materialize_configured(bold)
        return regular, bold
    cache = get_settings().data_dir / "font-cache" / "cjk"
    cache.mkdir(parents=True, exist_ok=True)
    if profile not in {"yahei", "simsun"}:
        raise ValueError("不支持的排版字体")
    if profile == 'simsun':
        src = _windows_font_dir() / 'simsun.ttc'
        if not src.exists():
            raise FileNotFoundError('未找到宋体 simsun.ttc')
        # SimSun has no native bold face. Keep emphasis explicit and measurable.
        return _materialize_face(src, cache / 'simsun-regular.ttf'), resolve_cjk_font_files('yahei')[1]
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


def cjk_font_face_css(profile: str = "yahei") -> str:
    """@font-face rules for regular (+ bold when available)."""
    regular, bold = resolve_cjk_font_files(profile)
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


@lru_cache(maxsize=4)
def _font_bytes(path: Path) -> bytes:
    # Immutable bytes are reusable; each PDF operation still gets its own archive.
    return path.read_bytes()


def cjk_font_archive(profile: str = "yahei") -> fitz.Archive:
    """Archive containing YaHei faces for insert_htmlbox."""
    regular, bold = resolve_cjk_font_files(profile)
    archive = fitz.Archive()
    archive.add(_font_bytes(regular), _REGULAR_NAME)
    if bold is not None and bold.exists():
        archive.add(_font_bytes(bold), _BOLD_NAME)
    return archive


def merge_archives(*archives: fitz.Archive | None, profile: str = "yahei") -> fitz.Archive:
    """Combine CJK fonts with per-block formula SVG archives."""
    merged = cjk_font_archive(profile)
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


def base_text_css(font_size_pt: float, *, line_height: float, bold: bool, align: str, profile: str = "yahei") -> str:
    """Shared body CSS: always YaHei, never generic serif."""
    weight = "bold" if bold else "normal"
    return (
        f"{cjk_font_face_css(profile)}"
        f"* {{margin:0;padding:0}} "
        f"body {{font-family:{CJK_FONT_FAMILY},sans-serif;font-size:{font_size_pt:.1f}pt;"
        f"line-height:{line_height:.2f};color:#000}} "
        f"div {{text-align:{align};font-weight:{weight}}} "
        f"table {{width:100%;border-collapse:collapse}} "
        f"td {{padding:0}}"
    )


@lru_cache(maxsize=4)
def _measurement_font(bold: bool, profile: str = "yahei") -> fitz.Font:
    regular, bold_path = resolve_cjk_font_files(profile)
    return fitz.Font(fontfile=str(bold_path if bold and bold_path else regular))


def measured_text_width(text: str, size: float, *, bold: bool = False, profile: str = "yahei") -> float:
    """Measure the same font that Story uses, including its Latin glyphs."""
    font = _measurement_font(bold, profile)
    return max((font.text_length(line, fontsize=size) for line in text.splitlines()), default=0) + 4


def optimize_pdf_fonts(doc: fitz.Document) -> None:
    """Subset embedded fonts in-place to shrink export size."""
    try:
        doc.subset_fonts()
    except Exception as exc:  # noqa: BLE001
        logger.warning("subset_fonts skipped: %s", exc)
