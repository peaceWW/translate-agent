"""Position directory rows using source indentation and an explicit page-number edge."""
from dataclasses import dataclass
from html import escape
import re

import fitz

from app.translation.services.pdf_fonts import measured_text_width
from app.translation.services.document_structure import restore_toc_numbers


@dataclass(frozen=True)
class TocContent:
    rows: list[tuple[str, str, float]]
    profile: str = 'yahei'
    right_edge: float | None = None


def toc_content(text, block):
    text = restore_toc_numbers(block.text, text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    source_lines = block.meta.get('line_rects') or []
    rows = []
    for i, line in enumerate(lines):
        match = re.fullmatch(r'(.+?)(?:\s*[.．·…]{2,}\s*|\s+)(\d+)\s*', line)
        if not match:
            raise ValueError('目录条目缺少页码或分隔符')
        indent = max(0, source_lines[i][0] - block.bbox.x0) if i < len(source_lines) else 0
        rows.append((match.group(1).strip(), match.group(2), indent))
    source_numbers = re.findall(r'(?:[.．·…]{2,}|\s)\s*(\d+)\s*$', block.text, re.M)
    if source_numbers and source_numbers != [number for _, number, _ in rows]:
        raise ValueError('目录条目数量或页码与原文不一致')
    style = block.meta.get('style', {})
    return TocContent(rows, style.get('font_profile', 'yahei'), style.get('toc_right_edge'))


def insert_toc(page, rect, content, *, css, archive):
    rect = fitz.Rect(rect)
    if content.right_edge is not None:
        rect.x1 = min(rect.x1, content.right_edge)
    if not content.rows:
        return -1, 1
    size = float(re.search(r'font-size:([\d.]+)pt', css).group(1))
    height = rect.height / len(content.rows)
    number_width = max(measured_text_width(n, size, profile=content.profile)
                       for _, n, _ in content.rows)
    number_x = rect.x1 - number_width
    for i, (title, number, indent) in enumerate(content.rows):
        y = rect.y0 + i * height
        title_x = rect.x0 + indent
        width = measured_text_width(title, size, profile=content.profile)
        if title_x + width > number_x - 8:
            return -1, 1
        title_rect = fitz.Rect(title_x, y, number_x - 8, y + height)
        spare, _ = page.insert_htmlbox(title_rect,
            '<div><span style="white-space:nowrap">' + escape(title) + '</span></div>',
            css=css, scale_low=1, archive=archive)
        if spare < 0:
            return -1, 1
        spans = [s for b in page.get_text('dict')['blocks'] if b['type'] == 0
                 for line in b['lines'] for s in line['spans']]
        baseline = spans[-1]['origin'][1]
        spare, _ = page.insert_htmlbox(fitz.Rect(number_x, y, rect.x1, y + height),
            '<div style="text-align:right">' + escape(number) + '</div>',
            css=css, scale_low=1, archive=archive)
        if spare < 0:
            return -1, 1
        start = title_x + width + 2
        if start < number_x - 4:
            page.draw_line((start, baseline), (number_x - 4, baseline),
                           color=(.25, .25, .25), width=.5, dashes='[0.5 1.5]')
    return 0, 1
