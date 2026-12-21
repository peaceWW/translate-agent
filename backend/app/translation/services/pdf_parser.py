from __future__ import annotations

import re
from pathlib import Path
from typing import Optional
from uuid import uuid4

import fitz  # PyMuPDF

from app.translation.services.inline_glyphs import join_inline_glyphs, bind_inline_glyphs, restore_drop_caps
from app.translation.services.pdf_runtime import serialized_pdf
from app.translation.schemas import BBox, BlockType, LayoutBlock
from app.translation.services.protection import looks_like_formula, should_translate, SCIENTIFIC_SYMBOL_PATTERN
from app.translation.services.pdf_text import font_control_maps, line_text, infer_text_align
from app.translation.services.math_layout import is_toc_text, visible_prose
from app.translation.services.pdf_artwork import visible_vector_regions
from app.translation.services.layout_strategy import is_terms_abbrev_key, is_terms_heading
from app.translation.services.pdf_regions import RegionRules, page_separators, segment_text_blocks
from app.translation.services.pdf_background import presentation_backgrounds


SECTION_RE = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s+|[IVXLC]+\.\s+)[A-Z].+")
CAPTION_RE = re.compile(r"^(?:Fig\.?|Figure|Table)\s*\.?\s*\d+", re.I)

# Inter-line gap larger than this × typical soft-wrap gap ⇒ paragraph break.
_PARA_GAP_VS_WRAP = 2.8
# Absolute floor: gap must also exceed this fraction of line height.
_PARA_GAP_VS_HEIGHT = 0.65


def _insert_icon_marker(
    line: str,
    marker: str,
    cx: float,
    x0: float,
    x1: float,
    *,
    beside_right: bool = False,
    beside_left: bool = False,
) -> str:
    """Place an icon token inside empty parens, or at the glyph's x ratio."""
    if beside_right:
        return line + marker
    if beside_left:
        return marker + line
    paren = re.search(r"[(（]\s*[)）]", line)
    if paren:
        return line[: paren.start() + 1] + marker + line[paren.end() - 1 :]
    span = max(x1 - x0, 1.0)
    ratio = min(max((cx - x0) / span, 0.0), 1.0)
    pos = int(round(ratio * len(line)))
    pos = max(0, min(len(line), pos))
    return line[:pos] + marker + line[pos:]


def _line_records(raw_block: dict, control_maps) -> list[dict]:
    """Preserve empty/whitespace lines — they mark visual paragraph breaks."""
    records: list[dict] = []
    for line in raw_block.get("lines", []):
        span_text = line_text(line, control_maps)
        bbox = line.get("bbox") or [0, 0, 0, 0]
        stripped = (span_text or "").strip()
        width = float(bbox[2]) - float(bbox[0])
        # MuPDF sometimes leaves a 1–3pt “ghost” line in the paragraph gap.
        marker = bool(re.fullmatch(r'[•●▪■\uf06c\uf06e]', stripped))
        ghost = bool(stripped) and width < 10 and len(stripped) <= 3 and not marker
        records.append({
            "text": span_text,
            "bbox": bbox,
            "empty": (not stripped) or ghost,
            "has_sup": "<sup>" in span_text,
            "has_sub": "<sub>" in span_text,
            "spans": line.get("spans", []),
            "source_refs": line.get("source_refs", []),
        })
    return records


def _split_line_records_into_paragraphs(records: list[dict]) -> list[list[dict]]:
    """Split one MuPDF text block into visual paragraphs.

    MuPDF often packs multiple prose paragraphs into a single block. We re-split
    on blank lines, large vertical gaps, and a new indented prose sentence.
    """
    if not records:
        return []
    nonempty = [r for r in records if not r["empty"]]
    if len(nonempty) <= 1:
        return [nonempty] if nonempty else []

    heights = [max(1.0, r["bbox"][3] - r["bbox"][1]) for r in nonempty]
    heights_sorted = sorted(heights)
    median_h = heights_sorted[len(heights_sorted) // 2]

    wrap_gaps: list[float] = []
    for a, b in zip(nonempty, nonempty[1:]):
        gap = b["bbox"][1] - a["bbox"][3]
        if 0 <= gap <= median_h * 0.55:
            wrap_gaps.append(gap)
    median_wrap = (
        sorted(wrap_gaps)[len(wrap_gaps) // 2] if wrap_gaps else median_h * 0.15
    )
    gap_threshold = max(median_h * _PARA_GAP_VS_HEIGHT, median_wrap * _PARA_GAP_VS_WRAP, 6.0)
    # IEEE-style columns separate paragraphs by first-line indentation, often
    # with exactly the same leading as a wrapped line. Require a repeated left
    # edge and a return to it, so centered equations / hanging lists do not split.
    left = min(float(r['bbox'][0]) for r in nonempty)
    aligned = sum(abs(r['bbox'][0] - left) <= 2 for r in nonempty)
    positions = {id(r): i for i, r in enumerate(nonempty)}

    def starts_indented_paragraph(rec, previous):
        i = positions[id(rec)]
        following = nonempty[i + 1] if i + 1 < len(nonempty) else None
        indent = rec['bbox'][0] - left
        previous_text = visible_prose(previous['text']).rstrip()
        text = visible_prose(rec['text']).lstrip()
        return bool(aligned >= 2 and following
            and .6 * median_h <= indent <= 2.2 * median_h
            and abs(previous['bbox'][0] - left) <= 2
            and abs(following['bbox'][0] - left) <= 2
            and 0 <= rec['bbox'][1] - previous['bbox'][3] < gap_threshold
            and 0 <= following['bbox'][1] - rec['bbox'][3] < gap_threshold
            and re.search(r'[.!?。！？]["\u201d\u2019)\]]?$', previous_text)
            and re.match(r'[A-Z\u3400-\u9fff]', text)
            and len(re.findall(r'[A-Za-z]{2,}', text)) >= 3)

    groups: list[list[dict]] = []
    current: list[dict] = []
    last_nonempty: dict | None = None
    blank_before = False

    def flush() -> None:
        nonlocal current
        kept = [r for r in current if not r["empty"]]
        if kept:
            groups.append(kept)
        current = []

    for rec in records:
        if rec["empty"]:
            # Blank line always ends the current paragraph.
            if current:
                flush()
            blank_before = True
            continue
        if blank_before:
            rec['paragraph_break_before'] = 'blank'
            blank_before = False
        if last_nonempty is not None:
            gap = rec["bbox"][1] - last_nonempty["bbox"][3]
            indented = starts_indented_paragraph(rec, last_nonempty)
            if (gap >= gap_threshold or indented) and current:
                if indented:
                    rec['paragraph_break_before'] = 'indent'
                else:
                    rec['paragraph_break_before'] = 'gap'
                flush()
        current.append(rec)
        last_nonempty = rec
    flush()
    return groups or ([nonempty] if nonempty else [])


class PDFParserService:
    """Parse PDF into a layout tree of blocks with bbox and translate flags."""

    def __init__(self, region_rules: RegionRules | None = None):
        self.region_rules = region_rules or RegionRules()

    @serialized_pdf
    def parse(self, pdf_path: Path, asset_dir: Optional[Path] = None,
              *, pages: Optional[list[int]] = None) -> list[LayoutBlock]:
        fitz.TOOLS.set_small_glyph_heights(True)
        doc = fitz.open(pdf_path)
        if doc.needs_pass:
            doc.close()
            raise ValueError('PDF 需要打开密码，请上传已解锁且有翻译权限的副本')
        if pages is not None and any(type(p) is not int or not 1 <= p <= len(doc) for p in pages):
            doc.close()
            raise ValueError('页码必须是 PDF 范围内的正整数')
        blocks: list[LayoutBlock] = []
        asset_dir = asset_dir or pdf_path.parent / f"{pdf_path.stem}_assets"
        asset_dir.mkdir(parents=True, exist_ok=True)

        for page_index in (sorted({p - 1 for p in pages}) if pages is not None else range(len(doc))):
            page = doc[page_index]
            page_dict = page.get_text("dict")
            control_maps = font_control_maps(page)
            page_height = page.rect.height
            image_rects = [fitz.Rect(info["bbox"]) for info in page.get_image_info()]
            backgrounds, _ = presentation_backgrounds(page)
            image_rects = [r for r in image_rects if r not in backgrounds]
            vector_rects = visible_vector_regions(page)

            if not page.rotation:
                restore_drop_caps(page_dict["blocks"])
            claimed = join_inline_glyphs(page, page_dict['blocks'], image_rects, asset_dir)
            extracted = set()
            for img_i, img in enumerate(page.get_images(full=True)):
                xref = img[0]
                if xref in extracted:
                    continue
                extracted.add(xref)
                try:
                    pix = fitz.Pixmap(doc, xref)
                    if pix.n >= 5:
                        pix = fitz.Pixmap(fitz.csRGB, pix)
                    img_name = f"p{page_index + 1}_img{img_i + 1}.png"
                    img_path = asset_dir / img_name
                    pix.save(str(img_path))
                    for occurrence, r in enumerate(page.get_image_rects(xref)):
                        if tuple(r) in claimed:
                            continue
                        suffix = f"_{occurrence}" if occurrence else ""
                        blocks.append(
                            LayoutBlock(
                                source_id=f"fig_{page_index + 1}_{img_i + 1}{suffix}",
                                page=page_index + 1,
                                type=BlockType.FIGURE,
                                bbox=BBox(x0=r.x0, y0=r.y0, x1=r.x1, y1=r.y1),
                                text="",
                                translate=False,
                                protected=True,
                                image_path=str(img_path),
                            )
                        )
                except Exception:  # noqa: BLE001
                    continue

            raw_blocks = segment_text_blocks(
                page_dict.get("blocks", []),
                obstacles=[r for r in page_separators(page) if tuple(r) not in claimed]
                if self.region_rules.enabled else (),
                rules=self.region_rules,
            )
            for bi, raw in enumerate(raw_blocks):
                if raw.get("type") != 0:
                    continue  # skip image blocks here (handled above)
                line_recs = _line_records(raw, control_maps)
                # TOC / dense leader lists stay one block (row structure matters).
                preview = "\n".join(r["text"] for r in line_recs if not r["empty"]).strip()
                if preview and is_toc_text(visible_prose(preview)):
                    para_groups = [[r for r in line_recs if not r["empty"]]]
                else:
                    para_groups = _split_line_records_into_paragraphs(line_recs)

                # A right-aligned page number is an independent anchor, even
                # when MuPDF groups it with copyright text on the same baseline.
                separated = []
                for group in para_groups:
                    numbers = [r for r in group if r['bbox'][1] > page_height * .88
                               and re.fullmatch(r'(?:Page\s+)?\d+', r['text'].strip(), re.I)]
                    body = [r for r in group if r not in numbers]
                    if body:
                        separated.append(body)
                    separated.extend([[r] for r in numbers])
                para_groups = separated

                for part_i, group in enumerate(para_groups):
                    glyphs = bind_inline_glyphs(group)
                    lines = [r["text"] for r in group]
                    text = "\n".join(lines).strip()
                    if not text:
                        continue
                    has_subscript = any(r["has_sub"] for r in group)
                    has_superscript = any(r["has_sup"] for r in group)
                    xs0 = [r["bbox"][0] for r in group]
                    ys0 = [r["bbox"][1] for r in group]
                    xs1 = [r["bbox"][2] for r in group]
                    ys1 = [r["bbox"][3] for r in group]
                    bbox = [min(xs0), min(ys0), max(xs1), max(ys1)]
                    plain_text = visible_prose(text)
                    block_type = self._classify(plain_text, bbox, page_height)
                    if group[0].get('paragraph_break_before') == 'indent':
                        # "Fig. 2 gives ..." is a prose paragraph, not a caption.
                        block_type = BlockType.PARAGRAPH
                    translate = should_translate(block_type.value) and not looks_like_formula(plain_text)
                    if block_type != BlockType.CAPTION and looks_like_formula(plain_text):
                        block_type = BlockType.FORMULA
                        translate = False

                    spans = [s for record in group for s in record.get("spans", [])]
                    # Prefer spans that fall inside this paragraph's vertical band.
                    y0, y1 = bbox[1], bbox[3]
                    local_spans = [
                        s for s in spans
                        if y0 - 1 <= (s.get("bbox") or [0, 0, 0, 0])[1] <= y1 + 1
                        and bbox[0] - 1 <= (s.get('bbox') or [0, 0, 0, 0])[0] < bbox[2]
                        and (s.get('text') or '').strip()
                    ] or spans
                    rect = fitz.Rect(bbox)
                    # Labels inside diagrams must stay attached to the original artwork.
                    # Images are hard locks. Vector clusters alone are soft: they often
                    # wrap cover titles / body prose (rules, underlines, page frames).
                    # Only lock via vectors when the text is short/non-prose.
                    alpha_n = sum(c.isalpha() for c in text)
                    prose_like = alpha_n >= 8 or len(plain_text) > 24
                    inside_image = any(
                        r.contains(rect) and r.get_area() < rect.get_area() * 8
                        for r in image_rects
                    )
                    inside_vector = any(
                        r.contains(rect) and r.get_area() < rect.get_area() * 8
                        for r in vector_rects
                    )
                    # Cover / title pages: never kill substantial prose for a vector frame.
                    inside_art = inside_image or (
                        inside_vector and not prose_like and block_type != BlockType.TITLE
                    )
                    math_chars = sum(
                        len(s.get("text", ""))
                        for s in local_spans
                        if any(k in s.get("font", "").lower() for k in ("symbol", "cmmi", "cmsy", "math"))
                    )
                    if (
                        (inside_art and block_type != BlockType.CAPTION)
                        or not any(c.isalpha() for c in text)
                        or (
                            block_type != BlockType.CAPTION
                            and math_chars > 0
                            and len(text) < 80
                            and math_chars / max(len(text), 1) > .30
                        )
                    ):
                        translate = False
                        block_type = BlockType.FIGURE if inside_art else BlockType.FORMULA
                    font_size = self._avg_font_size_from_spans(local_spans) or self._avg_font_size(raw)
                    if page_index == 0 and bbox[1] < page_height * .25 and font_size > 17:
                        block_type = BlockType.TITLE
                    if (is_terms_heading(plain_text) or (
                        font_size >= 16 and len(plain_text) < 120
                        and '\n' not in plain_text
                        and not plain_text.rstrip().endswith(('.', ';'))
                        and any('bold' in s.get('font', '').lower() for s in local_spans)
                    )) and block_type not in {BlockType.HEADER, BlockType.FOOTER, BlockType.PAGE_NUMBER}:
                        block_type = BlockType.SECTION
                    toc = is_toc_text(plain_text)
                    if raw.get('region_kind') == 'rotated_text':
                        # Composition currently inserts horizontal text only.
                        # Keep the source object rather than flatten its transform.
                        translate = False
                    # Build a synthetic raw dict for align inference on this slice.
                    slice_raw = {
                        "bbox": bbox,
                        "lines": [
                            {"bbox": r["bbox"], "spans": [{"text": r["text"], "bbox": r["bbox"], "size": font_size}]}
                            for r in group
                        ],
                    }
                    align = infer_text_align(slice_raw, rect, page.rect)
                    sid_suffix = uuid4().hex[:6]
                    if len(para_groups) == 1:
                        source_id = f"b_{page_index + 1}_{bi + 1}_{sid_suffix}"
                    else:
                        source_id = f"b_{page_index + 1}_{bi + 1}p{part_i + 1}_{sid_suffix}"
                    blocks.append(
                        LayoutBlock(
                            source_id=source_id,
                            page=page_index + 1,
                            type=block_type,
                            bbox=BBox(x0=bbox[0], y0=bbox[1], x1=bbox[2], y1=bbox[3]),
                            text=text,
                            translate=translate,
                            protected=not translate,
                            meta={
                                "font_size_hint": font_size,
                                "source_font_size": font_size,
                                "bold": bool(local_spans) and all(
                                    'bold' in s.get('font', '').lower() for s in local_spans),
                                "inline_styles": [
                                    {"text": span.get('text', '').strip(),
                                     "bold": 'bold' in span.get('font', '').lower(),
                                     "color": int(span.get('color', 0))}
                                    for span in local_spans if (span.get('text') or '').strip()
                                    and ('bold' in span.get('font', '').lower() or span.get('color', 0))
                                ],
                                "align": align,
                                "centered": align == "center",
                                "line_rects": [list(r["bbox"]) for r in group],
                                "page_width": page.rect.width,
                                "page_height": page.rect.height,
                                "has_subscript": has_subscript,
                                "has_superscript": has_superscript,
                                "toc": toc,
                                "paragraph_part": part_i + 1 if len(para_groups) > 1 else None,
                                "paragraph_of": len(para_groups) if len(para_groups) > 1 else None,
                                "paragraph_break_before": group[0].get('paragraph_break_before'),
                                **glyphs,
                                "first_line_indent": max(0.0, float(group[0]['bbox'][0]) - bbox[0]),
                                **({
                                    "region_id": f"p{page_index + 1}_{raw['region_id']}",
                                    "region_version": raw['region_version'],
                                    "region_kind": raw['region_kind'],
                                    "region_boundary_before": raw['region_boundary_before'],
                                    "region_source_lines": [ref for r in group for ref in r['source_refs']],
                                    "text_direction": list(raw['lines'][0].get('dir', (1., 0.))),
                                } if raw.get('region_version') else {}),
                            },
                        )
                    )

        doc.close()
        from app.translation.services.document_structure import is_shell_block
        for block in blocks:
            if is_shell_block(block.text):
                block.translate = False
                block.protected = True
                block.meta['literal_kind'] = 'shell_command'
        self._attach_inline_icons(blocks)
        self._protect_formula_fragments(blocks)
        self._lock_display_equations(blocks)
        self._tag_inline_math(blocks)
        # Reading order: page, then top-to-bottom, left-to-right
        blocks.sort(key=lambda b: (b.page, b.bbox.y0, b.bbox.x0))
        return blocks

    @staticmethod
    def _attach_inline_icons(blocks: list[LayoutBlock]) -> None:
        """Mark small glyphs sitting inside a text line as inline icons.

        Inject ``[[ICON:n]]`` into the host paragraph so translation keeps a
        slot and the composer can reflow the picture with the sentence.
        """
        for fig in blocks:
            if fig.type != BlockType.FIGURE or not fig.image_path:
                continue
            w = fig.bbox.x1 - fig.bbox.x0
            h = fig.bbox.y1 - fig.bbox.y0
            if w > 40 or h > 32 or w < 3 or h < 3:
                continue
            cx = (fig.bbox.x0 + fig.bbox.x1) / 2
            cy = (fig.bbox.y0 + fig.bbox.y1) / 2
            host = None
            host_line = None
            host_i = 0
            best_gap = 1e9
            for tb in blocks:
                if tb.page != fig.page or not tb.translate or not (tb.text or "").strip():
                    continue
                lines = tb.meta.get("line_rects") or [[
                    tb.bbox.x0, tb.bbox.y0, tb.bbox.x1, tb.bbox.y1,
                ]]
                for i, line in enumerate(lines):
                    x0, y0, x1, y1 = (float(v) for v in line[:4])
                    if cy < y0 - 4 or cy > y1 + 4:
                        continue
                    inside = (x0 - 2) <= cx <= (x1 + 2)
                    gap_right = 0 <= fig.bbox.x0 - x1 <= 28
                    gap_left = 0 <= x0 - fig.bbox.x1 <= 28
                    if not (inside or gap_right or gap_left):
                        continue
                    gap = 0.0 if inside else min(abs(fig.bbox.x0 - x1), abs(x0 - fig.bbox.x1))
                    if gap < best_gap:
                        best_gap = gap
                        host, host_line, host_i = tb, (x0, y0, x1, y1), i
            if host is None:
                # Wrapped icon: "... icon (" followed by a small image and ").".
                # Require both an open parenthesis and a nearby closing fragment.
                candidates = [b for b in blocks if b.page == fig.page and b.translate
                              and b.text.rstrip().endswith(('(', '（'))
                              and -1 <= fig.bbox.y0 - b.bbox.y1 <= 16
                              and abs(fig.bbox.x0 - b.bbox.x0) <= 8]
                tails = [b for b in blocks if b.page == fig.page
                         and re.fullmatch(r'[)）][.。]?', b.text.strip())
                         and -2 <= b.bbox.x0 - fig.bbox.x1 <= 16
                         and abs((b.bbox.y0 + b.bbox.y1) / 2 - cy) <= 10]
                if candidates and tails:
                    host = min(candidates, key=lambda b: abs(fig.bbox.y0-b.bbox.y1))
                    tail = min(tails, key=lambda b: abs(b.bbox.x0-fig.bbox.x1))
                    idx = len(host.meta.get('inline_icons') or [])
                    host.text += f'[[ICON:{idx}]]' + tail.text.strip()
                    host.meta.setdefault('line_rects', []).extend(tail.meta.get('line_rects') or [])
                    host.bbox.y1 = max(host.bbox.y1, tail.bbox.y1, fig.bbox.y1)
                    tail.translate = False
                    tail.protected = False
                    tail.meta.update(merge_into=host.source_id, layout_absorb=True, inline_math=True)
                    host.meta.setdefault('inline_icons', []).append({
                        'id': idx, 'image_path': fig.image_path,
                        'bbox': [fig.bbox.x0, fig.bbox.y0, fig.bbox.x1, fig.bbox.y1],
                        'width': round(w, 2), 'height': round(h, 2),
                    })
                    fig.meta['inline_image'] = True
                    fig.protected = False
                continue
            if host_line is None:
                continue
            fig.meta["inline_image"] = True
            fig.protected = False
            icons = host.meta.setdefault("inline_icons", [])
            idx = len(icons)
            icons.append({
                "id": idx,
                "image_path": fig.image_path,
                "bbox": [fig.bbox.x0, fig.bbox.y0, fig.bbox.x1, fig.bbox.y1],
                "width": round(w, 2),
                "height": round(h, 2),
            })
            marker = f"[[ICON:{idx}]]"
            parts = host.text.split("\n")
            target = host_i if host_i < len(parts) else max(len(parts) - 1, 0)
            x0, _, x1, _ = host_line
            beside_right = fig.bbox.x0 >= x1 - 1
            beside_left = fig.bbox.x1 <= x0 + 1
            if beside_left:
                host.meta.update(align="left", centered=False)
            if not parts:
                parts = [marker]
            else:
                parts[target] = _insert_icon_marker(
                    parts[target], marker, cx, x0, x1,
                    beside_right=beside_right, beside_left=beside_left,
                )
            host.text = "\n".join(parts)

    @staticmethod
    def _mark_formula(block: LayoutBlock) -> None:
        block.type = BlockType.FORMULA
        block.translate = False
        block.protected = True

    @staticmethod
    def _is_display_formula(block: LayoutBlock) -> bool:
        """Independent display equations stay LOCK; must not be treated as inline."""
        plain = visible_prose(block.text)
        if not plain:
            return False
        compact = re.sub(r'\s+', ' ', plain).strip()
        if re.search(r'\(\d{1,3}[a-z]?\)\s*$', compact):
            return True
        width = block.bbox.x1 - block.bbox.x0
        height = block.bbox.y1 - block.bbox.y0
        page_w = float(block.meta.get('page_width') or 612)
        if height > 28 and len(plain) > 16:
            return True
        if width > max(140.0, page_w * 0.28) and len(plain) > 24 and looks_like_formula(plain):
            return True
        if plain.count('\n') >= 2 and looks_like_formula(plain):
            return True
        return False

    @staticmethod
    def _is_inline_math_scrap(block: LayoutBlock) -> bool:
        """Short baseline math fragments that belong inside a sentence."""
        plain = visible_prose(block.text)
        if not plain:
            return False
        height = block.bbox.y1 - block.bbox.y0
        if height >= 36 or len(plain) >= 96:
            return False
        if re.search(r'\(\d{1,3}[a-z]?\)\s*$', re.sub(r'\s+', ' ', plain).strip()):
            return False
        if SCIENTIFIC_SYMBOL_PATTERN.search(plain) or re.search(r'[=+−×÷/√∝≈∑∫≤≥±]', plain):
            return True
        if looks_like_formula(plain) and len(plain) < 64 and height < 28:
            return True
        return False

    @classmethod
    def _tag_inline_math(cls, blocks: list[LayoutBlock]) -> None:
        """Step A: split FORMULA blocks into display LOCK vs inline (non-LOCK).

        Inline scraps keep type=formula / translate=False so they are not
        independently translated, but ``meta.inline_math`` tells the composer
        not to treat their bbox as a hard protection rectangle.
        """
        for block in blocks:
            if block.type != BlockType.FORMULA:
                continue
            if cls._is_display_formula(block):
                block.meta['inline_math'] = False
                block.meta['display_math'] = True
            elif cls._is_inline_math_scrap(block):
                block.meta['inline_math'] = True
                block.meta['display_math'] = False
            else:
                # Ambiguous mid-size formula: prefer display LOCK (safer for artwork).
                block.meta['inline_math'] = False
                block.meta['display_math'] = True

        # Promote inline scraps that abut a display equation (LHS / numerator pieces).
        for block in blocks:
            if not block.meta.get('inline_math'):
                continue
            r = block.bbox
            near_display = any(
                other.page == block.page
                and other.meta.get('display_math')
                and min(r.y1, other.bbox.y1) - max(r.y0, other.bbox.y0) > -6
                and (max(r.x0, other.bbox.x0) - min(r.x1, other.bbox.x1)) < 48
                for other in blocks
            )
            if near_display:
                block.meta['inline_math'] = False
                block.meta['display_math'] = True
    @classmethod
    def _lock_display_equations(cls, blocks: list[LayoutBlock]) -> None:
        """Force display-equation pieces off the translation path.

        PDF often splits ``kT/CIN = …`` and ``(6)`` into paragraphs that still
        carry translate=True; composing them then collides with formula locks.
        """
        for block in blocks:
            if block.type == BlockType.CAPTION:
                continue
            plain = visible_prose(block.text)
            compact = re.sub(r'\s+', ' ', plain).strip()
            if looks_like_formula(plain) or re.fullmatch(r'\(\d+[a-z]?\)', compact):
                cls._mark_formula(block)
                continue
            # Math fragments that end with an equation number, e.g. "... Q_total (5)".
            if re.search(r'\(\d{1,3}[a-z]?\)\s*$', compact) and (
                re.search(r'[=+−×/]', plain)
                or '<sub>' in block.text
                or '<sup>' in block.text
                or SCIENTIFIC_SYMBOL_PATTERN.search(plain)
            ):
                cls._mark_formula(block)

        # Equation numbers / short scraps near an existing formula → lock.
        changed = True
        while changed:
            changed = False
            for block in blocks:
                if not block.translate or block.type == BlockType.CAPTION:
                    continue
                plain = visible_prose(block.text)
                r = block.bbox
                near = any(
                    other.page == block.page and other.type == BlockType.FORMULA and not other.translate
                    and not other.meta.get('inline_math')
                    and min(r.y1, other.bbox.y1) - max(r.y0, other.bbox.y0) > -4
                    and (max(r.x0, other.bbox.x0) - min(r.x1, other.bbox.x1)) < 48
                    # Reject clear other-column display eqs (e.g. right-column (14)).
                    and not (
                        other.bbox.x0 >= r.x1 + 24
                        and other.bbox.x0 - r.x0 > 100
                    )
                    for other in blocks
                )
                if not near:
                    continue
                if (
                    re.fullmatch(r'\(\d+[a-z]?\)', plain.strip())
                    or looks_like_formula(plain)
                    or (len(plain) < 48 and SCIENTIFIC_SYMBOL_PATTERN.search(plain) and not re.search(r'[A-Za-z]{5,}', plain))
                ):
                    cls._mark_formula(block)
                    changed = True

    @staticmethod
    def _protect_formula_fragments(blocks: list[LayoutBlock]) -> None:
        # PDF equations are often split into numerator, denominator and number.
        # Only compact, variable-only fragments may join an existing equation;
        # prose such as "where I_pd is ..." must remain translatable.
        candidates = []
        for block in blocks:
            plain = visible_prose(block.text)
            words = re.findall(r'[A-Za-z]+', plain)
            unit_label = bool(re.fullmatch(r'[A-Za-z ]{1,32}\((?:dBm|dB|W|V|A|Hz)\)[ .]*', plain.strip()))
            numbered_tail = bool(re.match(r'^[\d(\[+−-]', plain) and re.search(r'\(\d+[a-z]?\)\s*$', plain))
            # Greek/math scraps like "ω" have no Latin words, so the old heuristic
            # skipped them and left translate=True → composer retained English on top.
            math_scrap = (
                len(plain) < 24
                and not re.search(r'[A-Za-z]{4,}', plain)
                and bool(SCIENTIFIC_SYMBOL_PATTERN.search(plain) or re.search(r'[=+−×÷/√∝]', plain))
            )
            wordy_fragment = bool(words) and (
                unit_label or numbered_tail
                or all(len(w) <= 2 or w.isupper() and len(w) <= 5
                       or re.fullmatch(r'[a-z][A-Z]{1,5}', w)
                       or re.fullmatch(r'[A-Za-z]{0,3}(?:pd|total|max|min|sin|cos|log|exp)', w)
                       for w in words)
            )
            # Glossary keys (AB / RA / QoR) look like "wordy fragments" but are prose.
            if is_terms_abbrev_key(plain):
                continue
            if (block.translate and block.type != BlockType.CAPTION
                    and block.bbox.y1 - block.bbox.y0 < 40 and len(plain) < 100
                    and (math_scrap or wordy_fragment or looks_like_formula(plain))):
                candidates.append(block)
        changed = True
        while changed:
            changed = False
            for block in candidates:
                if not block.translate:
                    continue
                r = block.bbox
                plain = visible_prose(block.text)
                near_formula = any(
                    other.page == block.page and other.type == BlockType.FORMULA
                    and not other.meta.get('inline_math')
                    and min(r.y1, other.bbox.y1) - max(r.y0, other.bbox.y0) > 0
                    and (max(r.x0, other.bbox.x0) - min(r.x1, other.bbox.x1)) < 40
                    and not (
                        other.bbox.x0 >= r.x1 + 24
                        and other.bbox.x0 - r.x0 > 100
                    )
                    for other in blocks
                )
                if near_formula or (
                    # Compact math with relation symbols — not mid-sentence prose like "Since gm ∝".
                    re.search(r'[=+−∝]', plain)
                    and not re.search(r'[A-Za-z]{5,}', plain)
                ) or (
                    len(plain) < 8 and SCIENTIFIC_SYMBOL_PATTERN.search(block.text)
                ):
                    block.type = BlockType.FORMULA
                    block.translate = False
                    block.protected = True
                    changed = True

    @serialized_pdf
    def page_count(self, pdf_path: Path) -> int:
        doc = fitz.open(pdf_path)
        if doc.needs_pass:
            doc.close()
            raise ValueError('PDF 需要打开密码，请上传已解锁且有翻译权限的副本')
        n = len(doc)
        doc.close()
        return n

    def _avg_font_size(self, raw_block: dict) -> float:
        sizes: list[float] = []
        for line in raw_block.get("lines", []):
            for span in line.get("spans", []):
                if "size" in span:
                    sizes.append(float(span["size"]))
        return sum(sizes) / len(sizes) if sizes else 0.0

    @staticmethod
    def _avg_font_size_from_spans(spans: list[dict]) -> float:
        # Whitespace in a larger face must not inflate a paragraph's size.
        sizes: dict[float, int] = {}
        for span in spans:
            weight = len((span.get('text') or '').strip())
            if weight and 'size' in span:
                size = round(float(span['size']), 2)
                sizes[size] = sizes.get(size, 0) + weight
        return max(sizes, key=sizes.get) if sizes else 0.0

    def _classify(self, text: str, bbox: list[float], page_height: float) -> BlockType:
        y0, y1 = bbox[1], bbox[3]
        if y0 > page_height * .88 and re.fullmatch(r'(?:Page\s+)?\d+', text.strip(), re.I):
            return BlockType.PAGE_NUMBER
        # Captions can be at the top/bottom of a page; do not discard them as
        # running headers or footers merely because of their position.
        if CAPTION_RE.match(text.strip()):
            return BlockType.CAPTION
        if y1 < page_height * 0.06:
            return BlockType.HEADER
        if y0 > page_height * 0.94:
            if text.strip().isdigit():
                return BlockType.PAGE_NUMBER
            return BlockType.FOOTER
        if CAPTION_RE.match(text.strip()):
            return BlockType.CAPTION
        if SECTION_RE.match(text.strip()) and len(text) < 120:
            return BlockType.SECTION
        if text.lower().startswith("abstract"):
            return BlockType.ABSTRACT
        if text.lower().startswith("references") or text.lower().startswith("bibliography"):
            return BlockType.REFERENCE
        if looks_like_formula(text):
            return BlockType.FORMULA
        # Title heuristic: near top, short, not a sentence/caption
        if (
            y0 < page_height * 0.12
            and len(text) < 180
            and "\n" not in text
            and not text.rstrip().endswith((".", ";", ":"))
            and not any(k in text for k in ("Fig.", "Table", "see ", "See "))
        ):
            return BlockType.TITLE
        return BlockType.PARAGRAPH
