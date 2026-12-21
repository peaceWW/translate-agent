from __future__ import annotations
from functools import lru_cache
from html import escape
from io import BytesIO
from pathlib import Path
from threading import Lock
import re
import os
import fitz
from app.translation.services.protection import QUANTITY_PATTERN, RASTER_QUANTITY

_MATH = re.compile(r'\$\$(.+?)\$\$|\$(.+?)\$|\\\((.+?)\\\)', re.S)
_ICON_MARK = re.compile(r'\[\[ICON:(\d+)\]\]')
_EMPTY_PAREN = re.compile(r'[(（]\s*[)）]')
_LOCK = Lock()

# Placeholder markers for sub/sup tags that must survive html.escape()
_SUB_OPEN = '\x01sub\x02'
_SUB_CLOSE = '\x01/sub\x02'
_SUP_OPEN = '\x01sup\x02'
_SUP_CLOSE = '\x01/sup\x02'

# TOC entry: title + leader dots/ellipsis + page number (e.g. Purpose..... 4)
_TOC_LINE = re.compile(
    r'^(?P<title>.+?)\s*'
    r'(?P<leader>(?:\.{3,}|·{3,}|\u2026+|\.(?:\s*\.){2,}))\s*'
    r'(?P<page>\d{1,4})\s*$'
)


def visible_prose(text: str) -> str:
    """Only supported formatting tags disappear when HTML is rendered."""
    return re.sub(r'</?(?:sub|sup)>', '', text)


def is_toc_line(line: str) -> bool:
    """True if a single line looks like a table-of-contents entry with leaders."""
    return bool(_TOC_LINE.match((line or '').strip()))


def is_toc_text(text: str) -> bool:
    """Detect TOC blocks that must keep line structure (not flow as justified prose)."""
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip()]
    if not lines:
        return False
    hits = sum(1 for ln in lines if is_toc_line(ln))
    if hits >= 2:
        return True
    if len(lines) == 1 and hits == 1 and len(lines[0]) >= 24:
        return True
    return len(lines) >= 3 and hits >= (len(lines) + 1) // 2


def format_toc_html(text: str) -> tuple[str, str]:
    """Render TOC as full-width rows: title | leader dots | page number.

    Uses ``table-layout:fixed;width:100%`` so short CJK titles (e.g. 目的) still
    span the placement box — otherwise auto tables shrink and look “centered”.
    Leaders are restored in the middle column so page numbers stay right-aligned.
    """
    rows: list[str] = []
    prose_parts: list[str] = []
    # Enough dots for typical TOC column; overflow is clipped by the middle cell.
    leader = '.' * 80
    for line in (text or '').splitlines():
        raw = line.strip()
        if not raw:
            continue
        match = _TOC_LINE.match(raw)
        if match:
            title = match.group('title').strip()
            page = match.group('page')
            prose_parts.append(title)
            prose_parts.append(page)
            rows.append(
                '<tr>'
                f'<td class="toc-title">{escape(title)}</td>'
                f'<td class="toc-leader">{leader}</td>'
                f'<td class="toc-page">{escape(page)}</td>'
                '</tr>'
            )
        else:
            prose_parts.append(raw)
            rows.append(
                f'<tr><td class="toc-title" colspan="3">{escape(raw)}</td></tr>'
            )
    html = (
        '<table class="toc-table">'
        + ''.join(rows)
        + '</table>'
    )
    return html, ''.join(prose_parts)


# CSS applied together with insert_htmlbox for TOC blocks (full-width leaders).
TOC_CSS_RULES = (
    'table.toc-table{width:100%;table-layout:fixed;border-collapse:collapse}'
    'td.toc-title{text-align:left;vertical-align:baseline;white-space:nowrap;'
    'overflow:hidden;width:auto}'
    'td.toc-leader{text-align:left;vertical-align:baseline;white-space:nowrap;'
    'overflow:hidden;letter-spacing:1pt;color:#333;width:99%}'
    'td.toc-page{text-align:right;vertical-align:baseline;white-space:nowrap;'
    'padding-left:6pt;width:1%}'
)


def keeps_line_breaks(text: str) -> bool:
    """True when newlines are semantic (cover fields / short labels), not PDF soft wraps.

    Soft-wrapped body prose usually has long lines or mid-paragraph periods; cover
    titles and ``Key: value`` stacks are short lines without early sentence breaks.
    """
    from app.translation.services.document_structure import field_rows
    if field_rows(text or ''):
        return True
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip()]
    if len(lines) < 2 or len(lines) > 6:
        return False
    if any(len(ln) > 72 for ln in lines):
        return False
    # Explicit field stacks: Product Version / Technology, 产品版本 / 技术
    if sum(1 for ln in lines if re.search(r'[:：]', ln)) >= 2:
        return True
    if len(lines) <= 4 and all(len(ln) <= 48 for ln in lines):
        total = sum(len(ln) for ln in lines)
        if total > 120:
            return False
        # Soft-wrapped sentences often end early lines with '.' / '。'
        early_stop = sum(1 for ln in lines[:-1] if ln.endswith(('.', '。', ';', '；')))
        if early_stop == 0:
            return True
        if any(re.search(r'[:：]', ln) for ln in lines):
            return True
    return False


def is_short_label(text: str) -> bool:
    """Single-line short labels (dates, badges) that must not mid-break CJK."""
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip()]
    if len(lines) != 1:
        return False
    compact = re.sub(r'\s+', '', lines[0])
    return 0 < len(compact) <= 24


def estimate_line_width_pt(text: str, size: float) -> float:
    """Rough advance width for one visual line at ``size`` pt."""
    width = 0.0
    for ch in text or '':
        if ch.isspace():
            width += size * 0.33
        elif ord(ch) > 0x2E80:
            width += size * 1.05
        else:
            width += size * 0.55
    return width + 6.0


def estimate_block_width_pt(text: str, size: float) -> float:
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip()] or [text or '']
    return max(estimate_line_width_pt(ln, size) for ln in lines)


@lru_cache(maxsize=256)
def _formula_svg(expression: str, size: float):
    from app.system.config import get_settings
    cache = get_settings().data_dir / "font-cache"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache.resolve()))
    from matplotlib.mathtext import math_to_image
    from matplotlib.font_manager import FontProperties
    stream = BytesIO()
    with _LOCK:
        math_to_image('$' + expression.strip() + '$', stream,
                      prop=FontProperties(size=size, math_fontfamily='stix'), format='svg')
    data = stream.getvalue()
    with fitz.open(stream=data, filetype='svg') as doc:
        width, height = doc[0].rect.width, doc[0].rect.height
    return data, width, height


def ensure_icon_markers(source: str, translated: str) -> str:
    """Put back ``[[ICON:n]]`` if the model dropped the inline-icon slot."""
    marks = _ICON_MARK.findall(source or "")
    if not marks:
        return translated or ""
    out = translated or ""
    for mid in marks:
        token = f"[[ICON:{mid}]]"
        if token in out:
            continue
        paren = _EMPTY_PAREN.search(out)
        if paren:
            out = out[: paren.start() + 1] + token + out[paren.end() - 1 :]
            continue
        # Prefer the same relative offset as in the source when lengths are close.
        src_at = (source or "").find(token)
        if src_at >= 0 and source:
            ratio = src_at / max(len(source), 1)
            pos = int(round(ratio * len(out)))
            pos = max(0, min(len(out), pos))
            out = out[:pos] + token + out[pos:]
        else:
            out = out + token
    return out


def _splice_inline_icons(html: str, archive: fitz.Archive, icons: list[dict] | None):
    if "[[ICON:" not in html:
        return html
    if re.search(r'\[\[ICON:(?!\d+\]\])', html):
        raise ValueError('图标占位符编号无效')
    if not icons:
        raise ValueError('图标占位符没有对应的图片资源')

    def repl(match: re.Match) -> str:
        idx = int(match.group(1))
        icon = next((item for item in icons if int(item.get("id", -1)) == idx), None)
        if not icon:
            raise ValueError(f'缺少图标 {idx} 的元数据')
        path = icon.get("image_path") or ""
        if not path or not os.path.exists(path):
            raise ValueError(f'图标 {idx} 的图片资源不存在')
        data = Path(path).read_bytes()
        name = f"inline-icon-{idx}.png"
        archive.add(data, name)
        width = float(icon.get("width") or 12)
        height = float(icon.get("height") or 12)
        return (
            f'<img src="{name}" style="width:{width:.1f}pt;height:{height:.1f}pt;'
            f'vertical-align:middle"/>'
        )

    return _ICON_MARK.sub(repl, html)


def translated_html(
    text: str,
    size: float,
    *,
    toc: bool = False,
    terms: bool = False,
    keep_breaks: bool | None = None,
    nowrap: bool | None = None,
    inline_icons: list[dict] | None = None,
    inline_styles: list[dict] | None = None,
):
    """Escape prose; shape inline math locally (no model, network, or executable TeX).

    TOC / terms use dedicated tables. Cover/short fields keep ``\\n`` as ``<br/>``.
    """
    if toc or is_toc_text(text):
        html, prose = format_toc_html(text)
        return html, prose, fitz.Archive()

    if terms:
        from app.translation.services.terms_layout import format_terms_html
        html, prose = format_terms_html(text)
        return html, prose, fitz.Archive()

    if keep_breaks is None:
        keep_breaks = keeps_line_breaks(text)
    if nowrap is None:
        nowrap = is_short_label(text) or keep_breaks

    archive = fitz.Archive()
    prose = []
    html = []
    offset = 0
    for index, match in enumerate(_MATH.finditer(text)):
        before = text[offset:match.start()]
        prose.append(before)
        html.append(_prose(before, keep_breaks=keep_breaks, nowrap=False))
        expression = next(x for x in match.groups() if x is not None)
        data, width, height = _formula_svg(expression, size)
        name = f'formula-{index}.svg'
        archive.add(data, name)
        html.append(f'<img src="{name}" style="width:{width}pt;height:{height}pt;vertical-align:middle"/>')
        offset = match.end()
    rest = text[offset:]
    prose.append(rest)
    # Apply nowrap on the final assembly when there is no inline math split.
    if offset == 0:
        html.append(_prose(rest, keep_breaks=keep_breaks, nowrap=nowrap))
    else:
        html.append(_prose(rest, keep_breaks=keep_breaks, nowrap=False))
        if nowrap and keep_breaks:
            joined = ''.join(html)
            html = [_nowrap_break_lines(joined)]
        elif nowrap and not keep_breaks:
            html = [f'<span style="white-space:nowrap">{"".join(html)}</span>']
    html_out = _splice_inline_icons(apply_inline_styles(''.join(html), inline_styles), archive, inline_icons)
    return html_out, _ICON_MARK.sub('', visible_prose(''.join(prose))), archive


def _nowrap_break_lines(html: str) -> str:
    parts = html.split('<br/>')
    return '<br/>'.join(
        f'<span style="white-space:nowrap">{part}</span>' if part else ''
        for part in parts
    )


def _prose(text, *, keep_breaks: bool = False, nowrap: bool = False):
    superscripts = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾', '0123456789+−=()')
    subscripts = str.maketrans('₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎', '0123456789+-=()')

    # Protect <sub>...</sub> and <sup>...</sup> from html.escape()
    text = text.replace('<sub>', _SUB_OPEN).replace('</sub>', _SUB_CLOSE)
    text = text.replace('<sup>', _SUP_OPEN).replace('</sup>', _SUP_CLOSE)

    text = escape(text)
    if keep_breaks:
        # Semantic line breaks (cover title / field stacks).
        text = text.replace('\n', '<br/>')
    else:
        # Body prose: keep blank-line paragraph breaks; collapse soft wraps.
        text = re.sub(r'\n[ \t\u00a0]*\n+', '\n\n', text)
        text = re.sub(r'\n\n+', '<br/><br/>', text).replace('\n', ' ')

    # Restore sub/sup tags
    text = text.replace(_SUB_OPEN, '<sub>').replace(_SUB_CLOSE, '</sub>')
    text = text.replace(_SUP_OPEN, '<sup>').replace(_SUP_CLOSE, '</sup>')

    # Unicode subscript characters → <sub>
    text = re.sub('[₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎]+', lambda m: '<sub>' + m.group().translate(subscripts) + '</sub>', text)
    # Unicode superscript characters → <sup>
    text = re.sub('[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾]+', lambda m: '<sup>' + m.group().translate(superscripts) + '</sup>', text)

    # Justification stretches ordinary spaces. A quantity is a single inline
    # unit with fixed nonbreaking spacing, never a number on one line and its
    # unit on another. Preserve whether the source used a separator at all.
    text = RASTER_QUANTITY.sub(
        lambda m: f'<span style="white-space:nowrap">{m[1]}&#160;[[ICON:{m[2]}]]{m[3]}</span>', text)
    text = QUANTITY_PATTERN.sub(
        lambda m: '<span style="white-space:nowrap">' +
        re.sub(r'[ \t\u00a0\u202f]+', '&#160;', m.group()) + '</span>', text)

    if nowrap:
        if keep_breaks and '<br/>' in text:
            text = _nowrap_break_lines(text)
        else:
            text = f'<span style="white-space:nowrap">{text}</span>'

    return text


def apply_inline_styles(markup: str, styles: list[dict] | None) -> str:
    """Restore semantic emphasis without aligning English and Chinese by offsets."""
    for style in styles or []:
        text = str(style.get('text') or '').strip()
        if not text or '<' in text or '>' in text:
            continue
        action = re.fullmatch(r'Action\s+(\d+)\s*:', text, re.I)
        pattern = (r'(?:Action|操作|步骤)\s*' + action.group(1) + r'\s*[:：]' if action
                   else r'(?<![A-Za-z0-9])' + re.escape(escape(text)) + r'(?![A-Za-z0-9])')
        color = int(style.get('color', 0)) & 0xffffff
        css = f"color:#{color:06x};font-weight:{'bold' if style.get('bold') else 'normal'}"
        parts = re.split(r'(<[^>]+>)', markup)
        for i in range(0, len(parts), 2):
            parts[i] = re.sub(pattern, lambda m: f'<span style="{css}">{m.group()}</span>', parts[i])
        markup = ''.join(parts)
    return markup
