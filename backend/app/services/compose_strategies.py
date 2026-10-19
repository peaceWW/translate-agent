from __future__ import annotations
from app.models.schemas import LayoutBlock, TranslatedBlock
from app.services.document_structure import field_rows, is_shell_block, restore_toc_numbers
from app.services.layout_strategy import TERMS_CSS_RULES, StrategyId, is_terms_abbrev_key
from app.services.layout_strategy import resolve_compose_plan
from app.services.math_layout import (
    TOC_CSS_RULES,
    ensure_icon_markers,
    estimate_block_width_pt,
    translated_html,
)
from app.services.pdf_fonts import base_text_css, merge_archives
from app.services.pdf_fonts import measured_text_width
from app.services.pdf_text import infer_text_align, repair_cached_controls, repair_legacy_prose_scripts
from app.services.toc_layout import TocContent, toc_content, insert_toc
from app.services.translation_validation import translation_issue, is_literal
from collections import Counter
from dataclasses import dataclass
from html import escape
import fitz
import logging
import re

logger = logging.getLogger(__name__)
_ABSORB_RE = re.compile(r"^\[MERGED_INTO:(.+?)\]$")
_MIN_OVERLAP_AREA = 5.0
_OVERLAP_RATIO_INITIAL = 0.10
_OVERLAP_RATIO_PREPARED = 0.15

@dataclass(frozen=True)
class TermsContent:
    entries: list[tuple[str, str]]
    key_width: float


def _insert_layout_html(page, rect, html, *, css, scale_low, archive):
    """Use actual PDF rectangles for glossary columns, not unsupported table widths."""
    if isinstance(html, TocContent):
        return insert_toc(page, rect, html, css=css, archive=archive)
    if not isinstance(html, TermsContent):
        return page.insert_htmlbox(rect, html, css=css, scale_low=scale_low, archive=archive)
    y = rect.y0
    split = rect.x0 + html.key_width
    if split <= rect.x0 or split >= rect.x1:
        return -1, 1
    for key, value in html.entries:
        remaining = rect.y1 - y
        if remaining <= 0:
            return -1, 1
        heights = []
        for text, left, right in [(key, rect.x0, split - 6), (value, split, rect.x1)]:
            if right <= left:
                return -1, 1
            spare, scale = page.insert_htmlbox(
                fitz.Rect(left, y, right, rect.y1), '<div>' + escape(text) + '</div>',
                css=css, scale_low=1, archive=archive,
            )
            if spare < 0:
                return -1, 1
            heights.append(remaining - spare)
        y += max(heights)
    return max(0, rect.y1 - y), 1


def _parse_absorb_target(text: str) -> str | None:
    match = _ABSORB_RE.match((text or '').strip())
    return match.group(1) if match else None


def _fit_toc_group_sizes(blocks, translations):
    """Choose one tested size per measured directory style on the page."""
    groups = {}
    for block in blocks:
        style = block.meta.get('style') or {}
        translated = translations.get(block.source_id)
        if style.get('strategy_id') != 'toc_table' or not translated or not block.translate:
            continue
        if translated.translated_text.startswith('[翻译失败:'):
            continue
        key = (style.get('font_profile', 'yahei'), float(style['font_size']), round(block.bbox.x0 / 12))
        groups.setdefault(key, []).append((block, translated))
    sizes = {}
    for (profile, base, _), members in groups.items():
        right_edge = min(b.bbox.x1 for b, _ in members)
        for block, _ in members:
            block.meta['style']['toc_right_edge'] = right_edge
        chosen = base
        for scale in (1, .95, 11/12, .875, .85):
            candidate = max(7, base * scale)
            fits = True
            for block, translated in members:
                rect = fitz.Rect(block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1)
                try:
                    content = toc_content(translated.translated_text, block)
                    with fitz.open() as trial:
                        page = trial.new_page(width=float(block.meta.get('page_width') or 612),
                                              height=float(block.meta.get('page_height') or 792))
                        spare, _ = insert_toc(page, rect, content,
                            css=base_text_css(candidate, line_height=1, bold=False, align='left', profile=profile),
                            archive=merge_archives(profile=profile))
                        if spare < 0:
                            fits = False
                except ValueError:
                    fits = False
            chosen = candidate
            if fits:
                break
        sizes.update({b.source_id: chosen for b, _ in members})
    return sizes


def _anchored_icon_ids(block: LayoutBlock) -> set[int]:
    """List-leading artwork belongs to the source column, not translated text flow."""
    prefix = re.match(r'^\s*(?:\[\[ICON:\d+\]\]\s*)+', block.text or '')
    if not prefix:
        return set()
    ids = {int(x) for x in re.findall(r'\[\[ICON:(\d+)\]\]', prefix.group())}
    return {int(icon['id']) for icon in block.meta.get('inline_icons') or []
            if int(icon['id']) in ids and len(icon.get('bbox') or []) == 4
            and float(icon['bbox'][2]) <= block.bbox.x0 + 2}


def _reflow_icons(block: LayoutBlock) -> list[dict]:
    anchored = _anchored_icon_ids(block)
    return [icon for icon in block.meta.get('inline_icons') or [] if int(icon['id']) not in anchored]


def _block_line_rects(
    block: LayoutBlock,
    rect: fitz.Rect,
    raw_blocks: list[dict],
) -> list[fitz.Rect]:
    """Prefer parser-stored line boxes; fall back to nearest MuPDF text block."""
    meta_lines = block.meta.get('line_rects') or []
    if meta_lines:
        rects = [fitz.Rect(line) for line in meta_lines if line and len(line) >= 4]
        if rects:
            return rects
    raw = min(
        raw_blocks,
        key=lambda b: sum(abs(a - c) for a, c in zip(b['bbox'], rect)),
        default=None,
    )
    line_rects = [fitz.Rect(line['bbox']) for line in (raw or {}).get('lines', [])]
    return line_rects or [fitz.Rect(rect)]


def _filter_decorative_vectors(
    vectors: list[fitz.Rect],
    page_rect: fitz.Rect,
) -> list[fitz.Rect]:
    """Drop thin rules / frames that falsely lock glossary keys and cover fields."""
    kept: list[fitz.Rect] = []
    for rect in vectors:
        if rect.height < 10 and rect.width > page_rect.width * 0.35:
            continue  # horizontal rule
        if rect.width < 10 and rect.height > page_rect.height * 0.25:
            continue  # vertical rule
        # Near-full-page frames must not swallow body text as LOCK.
        if rect.width > page_rect.width * 0.85 and rect.height > page_rect.height * 0.85:
            continue
        kept.append(rect)
    return kept


def _page_unified_font_sizes(
    originals: list[LayoutBlock],
    translation_map: dict[str, TranslatedBlock],
) -> dict[str, float]:
    """One font size per structural group (toc / terms) on the page."""
    buckets: dict[str, list[float]] = {'toc': [], 'terms': []}
    for block in originals:
        if not block.translate:
            continue
        tb = translation_map.get(block.source_id)
        sample = (tb.translated_text if tb and tb.translated_text else None) or block.text
        if sample and sample.startswith('[翻译失败:'):
            sample = block.text
        plan = resolve_compose_plan(block, text=sample, source_text=block.text)
        hint = float(block.meta.get('font_size_hint') or 10)
        hint = max(7.0, min(hint, 28.0))
        if plan.toc:
            buckets['toc'].append(hint)
        elif plan.terms or block.meta.get('layout_role') == 'terms' or bool(block.meta.get('terms')):
            buckets['terms'].append(min(hint, 12.0))
    unified: dict[str, float] = {}
    for key, sizes in buckets.items():
        if not sizes:
            continue
        sizes.sort()
        n = len(sizes)
        if n % 2:
            unified[key] = float(sizes[n // 2])
        else:
            unified[key] = float(sizes[n // 2 - 1] + sizes[n // 2]) / 2.0
    return unified


def _significant_overlap(a: fitz.Rect, b: fitz.Rect, ratio: float) -> bool:
    """True if the overlap between rects a and b is significant.

    Uses both an absolute floor (_MIN_OVERLAP_AREA) and a relative threshold
    (ratio × area of the smaller rect) to avoid false positives from tiny
    edge bleed common in PDF bounding boxes.
    """
    overlap = (a & b).get_area()
    if overlap < _MIN_OVERLAP_AREA:
        return False
    smaller = min(a.get_area(), b.get_area())
    if smaller < 1:
        return False
    return overlap > smaller * ratio


def _shrink_away_from_locks(rect: fitz.Rect, locks: list[fitz.Rect], original: fitz.Rect) -> bool:
    """Shrink ``rect`` to avoid significant overlap with LOCK regions.

    Returns True if the remaining box is still usable for text placement.
    Prefer pulling the expanded bottom edge back before abandoning the block.
    """
    for _ in range(4):
        hit = False
        for lock in locks:
            if not _significant_overlap(rect, lock, _OVERLAP_RATIO_INITIAL):
                continue
            hit = True
            # Lock below / overlapping bottom → pull y1 up.
            if lock.y0 + 1 < rect.y1 and lock.y0 >= original.y0 - 2:
                rect.y1 = min(rect.y1, max(original.y1, lock.y0 - 1))
            # Lock above → push y0 down.
            if lock.y1 - 1 > rect.y0 and lock.y1 <= original.y1 + 2:
                rect.y0 = max(rect.y0, min(original.y0, lock.y1 + 1))
            # Side overlap: shrink horizontally away from lock.
            inter = rect & lock
            if inter.get_area() >= _MIN_OVERLAP_AREA:
                if lock.x0 > rect.x0 and (rect.x1 - lock.x0) < (lock.x1 - rect.x0):
                    rect.x1 = min(rect.x1, lock.x0 - 1)
                elif lock.x1 < rect.x1:
                    rect.x0 = max(rect.x0, lock.x1 + 1)
        if not hit:
            break
    return (rect.x1 - rect.x0 >= 24 and rect.y1 - rect.y0 >= 8
            and not any(_significant_overlap(rect, lock, _OVERLAP_RATIO_INITIAL) for lock in locks))


def _body_line_right_limit(block: LayoutBlock, neighbours: list[LayoutBlock]) -> float:
    """Infer usable column width from nearby text with the same left anchor.

    Glyph bounds are not paragraph bounds. Never infer a page-wide column from
    the page edge alone, or grow across a neighbouring column's left edge.
    """
    box = block.bbox
    nearby = [b for b in neighbours if b.source_id != block.source_id and b.text.strip()
              and abs(b.bbox.y0 - box.y0) <= 100
              and b.type.value == 'paragraph']
    right = max([box.x1] + [b.bbox.x1 for b in nearby
                            if abs(b.bbox.x0 - box.x0) <= 3])
    for other in nearby:
        if other.bbox.x0 >= box.x1 + 3:
            right = min(right, other.bbox.x0 - 6)
    return max(box.x1, right)


def _expand_rect_horizontally(
    rect: fitz.Rect,
    needed_width: float,
    page_rect: fitz.Rect,
    obstacles: list[fitz.Rect],
    *,
    symmetric: bool = False,
    preserve_left: bool = False,
) -> fitz.Rect:
    """Grow ``rect`` sideways so short labels / field lines fit without mid-CJK wraps."""
    if rect.width >= needed_width - 1:
        return rect
    deficit = needed_width - rect.width
    margin = 12.0

    def _right_room() -> float:
        room = page_rect.x1 - margin - rect.x1
        for obs in obstacles:
            if obs.y1 <= rect.y0 + 1 or obs.y0 >= rect.y1 - 1:
                continue
            if obs.x0 >= rect.x1 - 1:
                room = min(room, obs.x0 - rect.x1 - 1)
        return max(0.0, room)

    def _left_room() -> float:
        room = rect.x0 - (page_rect.x0 + margin)
        for obs in obstacles:
            if obs.y1 <= rect.y0 + 1 or obs.y0 >= rect.y1 - 1:
                continue
            if obs.x1 <= rect.x0 + 1:
                room = min(room, rect.x0 - obs.x1 - 1)
        return max(0.0, room)

    if symmetric:
        half = deficit / 2
        take_left = min(_left_room(), half)
        take_right = min(_right_room(), deficit - take_left)
        # If one side was clipped, try to put remainder on the other side.
        remain = deficit - take_left - take_right
        if remain > 0:
            take_left += min(_left_room() - take_left, remain)
            remain = deficit - take_left - take_right
            if remain > 0:
                take_right += min(_right_room() - take_right, remain)
        rect.x0 -= take_left
        rect.x1 += take_right
        return rect

    take_right = min(_right_room(), deficit)
    rect.x1 += take_right
    deficit -= take_right
    if deficit > 0 and not preserve_left:
        take_left = min(_left_room(), deficit)
        rect.x0 -= take_left
    return rect


def _shrink_prepared_pair(a: fitz.Rect, b: fitz.Rect):
    """Separate vertically ordered boxes; caller must re-fit both contents."""
    a, b = fitz.Rect(a), fitz.Rect(b)
    if a.y0 == b.y0:
        return None
    upper, lower = (a, b) if a.y0 < b.y0 else (b, a)
    split = (lower.y0 + min(upper.y1, lower.y1)) / 2
    upper.y1 = split - .5
    lower.y0 = split + .5
    if upper.height < 8 or lower.height < 8:
        return None
    return a, b


def _preview_text(text: str, limit: int = 80) -> str:
    compact = re.sub(r'\s+', ' ', (text or '').strip())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + '…'


def _record_layout_decision(report: dict, entry: dict) -> None:
    """Append a human-readable layout decision for debugging typesetting."""
    report.setdefault('layout_decisions', []).append(entry)
    logger.info(
        "排版判定 page=%s id=%s element=%s type=%s | 译文=%s | 策略=%s sid=%s src=%s | align=%s "
        "font=%.1f→%.1f(scale=%.2f) lh=%.2f | bbox=(%.0f,%.0f,%.0f,%.0f) | result=%s",
        entry.get('page'),
        entry.get('source_id'),
        entry.get('element'),
        entry.get('block_type'),
        entry.get('text_preview'),
        entry.get('strategy'),
        entry.get('strategy_id'),
        entry.get('layout_source'),
        entry.get('align'),
        entry.get('font_size_src', 0),
        entry.get('font_size_used', 0),
        entry.get('font_scale', 1),
        entry.get('line_height', 0),
        entry.get('bbox', (0, 0, 0, 0))[0],
        entry.get('bbox', (0, 0, 0, 0))[1],
        entry.get('bbox', (0, 0, 0, 0))[2],
        entry.get('bbox', (0, 0, 0, 0))[3],
        entry.get('result'),
    )


BODY_FONT_REDUCE_PT = 1.0

def prepare_page_plans(*, originals, translation_map, raw_blocks, report, image_rects, hard_locks, soft_locks, page, unified_sizes, toc_sizes, control_maps, background_art, backgrounds, retain, contains_text):
    """Plan and trial-fit one page. Does not redact, save files or call models."""
    prepared = []
    absorb_redacts: dict[str, list[fitz.Rect]] = {}
    # Map primary -> absorbed layout blocks for FLOW bbox union.
    absorb_members: dict[str, list[LayoutBlock]] = {}
    for block in originals:
        tb = translation_map.get(block.source_id)
        if not tb:
            continue
        target = _parse_absorb_target(tb.translated_text)
        if target:
            absorb_members.setdefault(target, []).append(block)

    # Layout-time Terms merges (left key + right def) → redact def glyphs.
    for block in originals:
        target = block.meta.get('merge_into')
        if not target:
            continue
        absorb_members.setdefault(str(target), []).append(block)
        rect = fitz.Rect(block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1)
        absorb_redacts.setdefault(str(target), []).extend(_block_line_rects(block, rect, raw_blocks))
        report.setdefault('absorbed_blocks', 0)
        report['absorbed_blocks'] += 1

    # Absorbed members (incl. inline_math scraps) → redact glyphs only.
    for block in originals:
        tb = translation_map.get(block.source_id)
        if not tb or not _parse_absorb_target(tb.translated_text):
            continue
        rect = fitz.Rect(block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1)
        line_rects = _block_line_rects(block, rect, raw_blocks)
        target = _parse_absorb_target(tb.translated_text)
        absorb_redacts.setdefault(target, []).extend(line_rects)
        report.setdefault('absorbed_blocks', 0)
        report['absorbed_blocks'] += 1

    for block in originals:
        if not block.translate:
            continue
        if is_shell_block(block.text):
            continue  # Preserve executable commands, even from stale translated caches.
        if block.meta.get('merge_into'):
            continue
        rect = fitz.Rect(block.bbox.x0,block.bbox.y0,block.bbox.x1,block.bbox.y1)
        line_rects = _block_line_rects(block, rect, raw_blocks)
        floating = [r for r in image_rects if (rect & r).get_area() > .5
                    and abs(r.x0-rect.x0) < 2 and abs(r.y0-rect.y0) < 3
                    and r.width < rect.width*.5 and r.height < rect.height
                    and not any((r & line).get_area() > .5 for line in line_rects)]
        tb = translation_map.get(block.source_id)
        # Already handled as absorbed continuation / inline scrap.
        if tb and _parse_absorb_target(tb.translated_text):
            continue
        reason = None
        original_rect = fitz.Rect(block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1)
        # FLOW: union bbox with absorbed members so merged sentences have room.
        for member in absorb_members.get(block.source_id, []):
            original_rect.y1 = max(original_rect.y1, member.bbox.y1)
            original_rect.x0 = min(original_rect.x0, member.bbox.x0)
            original_rect.x1 = max(original_rect.x1, member.bbox.x1)
            member_rect = fitz.Rect(
                member.bbox.x0, member.bbox.y0, member.bbox.x1, member.bbox.y1,
            )
            line_rects.extend(_block_line_rects(member, member_rect, raw_blocks))
        # Prefer strategy early so short terms keys skip soft vector locks.
        preview_text = (
            tb.translated_text.strip()
            if tb and tb.translate and tb.translated_text.strip()
            and not tb.translated_text.startswith('[翻译失败:')
            else (block.text or '')
        )
        plan_preview = resolve_compose_plan(
            block, text=preview_text, source_text=block.text,
        )
        style = block.meta.get("style") if isinstance(block.meta.get("style"), dict) else {}
        anchored_icons = _anchored_icon_ids(block)
        if anchored_icons:
            style = {**style, 'align': 'left'}
        style_locked = bool(style.get("locked"))
        font_profile = style.get("font_profile", "yahei")
        chrome = (
            style.get("code") in {"header", "footer"}
            if style_locked
            else str(block.meta.get("chrome") or "") in {
                "header", "footer", "page_number",
            }
        )
        # One-line running titles must not grow a second line of
        # room — that is what drops "RAK" onto its own centered line.
        one_line_box = (
            "\n" not in (block.text or "").strip()
            and (original_rect.y1 - original_rect.y0) <= 28
        )
        if style_locked:
            keep_one_line = bool(style.get("single_line"))
        else:
            keep_one_line = chrome or (
                plan_preview.strategy_id == StrategyId.HEADING.value and one_line_box
            )
        soft_exempt = (
            plan_preview.strategy_id != StrategyId.BODY_FLOW.value
            or is_terms_abbrev_key(block.text or '')
            or is_terms_abbrev_key(preview_text)
        )
        # Native text can intentionally overlay a slide frame.
        # Preserve that source footprint; avoid new artwork only.
        block_locks = [r for r in hard_locks
                       if r not in background_art or not r.intersects(original_rect)]
        locks = block_locks if soft_exempt else block_locks + soft_locks
        if not tb or not tb.translate or not tb.translated_text.strip() or tb.translated_text.startswith('[翻译失败:'):
            detail = tb.qa.get('translation_reason') if tb else None
            reason = f'翻译未通过：{detail}，已保留原文' if detail else '没有有效译文，已保留原文'
        elif is_literal(block.text) and tb.translated_text.strip() == block.text.strip():
            continue  # Preserve command/path glyphs instead of re-typesetting them.
        elif translation_issue(tb.source_text, tb.translated_text, tb.qa.get('target_lang', 'zh')):
            reason = translation_issue(tb.source_text, tb.translated_text, tb.qa.get('target_lang', 'zh'))
        elif original_rect.is_empty or not page.rect.contains(original_rect):
            reason = '文字区域越界，已保留原文'
        if reason:
            retain(report, block, reason)
            continue
        # Anchor/Flow: expand into free space below within column, then shrink from LOCK.
        # Single-line headers stay one line high and use the page width.
        rect = fitz.Rect(original_rect)
        obstacles = (
            [fitz.Rect(b.bbox.x0, b.bbox.y0, b.bbox.x1, b.bbox.y1)
             for b in originals
             if b.source_id != block.source_id
             and abs((b.meta.get('text_direction') or [1, 0])[1]) < .01
             and fitz.Rect(b.bbox.x0, b.bbox.y0, b.bbox.x1, b.bbox.y1) not in backgrounds
             and b.source_id not in {m.source_id for m in absorb_members.get(block.source_id, [])}]
            + locks
        )
        if keep_one_line:
            # Preserve the source anchor. Extra width is allocated
            # below, after measuring the translation and neighbours.
            rect.y0 = max(page.rect.y0, original_rect.y0 - 1)
            rect.y1 = min(page.rect.y1, original_rect.y1 + 2)
        else:
            flow_budget = 36 if absorb_members.get(block.source_id) else 20
            # Measured budget: real free space below (clamped by
            # obstacles right after) may allow far more than the
            # fixed floor — dense translations must not retain the
            # original while half a column of whitespace remains.
            flow_budget = max(flow_budget,
                              min(original_rect.height * 0.6, 60))
            limit = min(page.rect.height - 12, original_rect.y1 + flow_budget)
            for obstacle in obstacles:
                if min(rect.x1, obstacle.x1) > max(rect.x0, obstacle.x0) and obstacle.y0 >= original_rect.y1 - .1:
                    limit = min(limit, obstacle.y0 - 1)
            rect.y1 = max(rect.y1, limit)
            if floating:
                rect.x0 = max(r.x1 for r in floating) + 5
        if not _shrink_away_from_locks(rect, locks, original_rect):
            retain(report, block, '与公式或图形保护区相交，已保留原文')
            continue
        raw = min(raw_blocks, key=lambda b: sum(abs(a-c) for a,c in zip(b['bbox'], (
            block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1))), default=None)
        spans = [s for line in (raw or {}).get('lines',[]) for s in line.get('spans',[])]
        # Prefer spans that fall inside this block's line_rects / bbox
        # so a nearby 18pt title does not inflate glossary defs.
        y0, y1 = block.bbox.y0, block.bbox.y1
        meta_lines = block.meta.get('line_rects') or []
        if meta_lines:
            y0 = min(float(r[1]) for r in meta_lines)
            y1 = max(float(r[3]) for r in meta_lines)
        local_spans = [
            s for s in spans
            if y0 - 2 <= (s.get('bbox') or [0, y0, 0, y1])[1] <= y1 + 2
        ] or spans
        sizes = Counter()
        for span in local_spans:
            sizes[round(span['size'],1)] += len(span.get('text',''))
        hint = block.meta.get('font_size_hint')
        try:
            hint_f = float(hint) if hint is not None else None
        except (TypeError, ValueError):
            hint_f = None
        if sizes:
            size = sizes.most_common(1)[0][0]
            # If matched spans disagree strongly with parser hint, trust hint.
            if hint_f and abs(size - hint_f) > 4:
                size = hint_f
        else:
            size = hint_f if hint_f else 10
        if block.meta.get('font_locked'):
            try:
                size = float(block.meta.get('font_size_hint') or size)
            except (TypeError, ValueError):
                pass
        size = max(7, min(float(size), 28))
        # Terms glossary: never inherit a title-sized face.
        if plan_preview.terms or block.meta.get('layout_role') == 'terms':
            size = min(size, float(hint_f or size), 12.0)
            size = max(8.0, size)
        # Page-level unify for TOC / terms so CJK entries share one size.
        if plan_preview.toc and 'toc' in unified_sizes:
            size = unified_sizes['toc']
        elif plan_preview.terms and 'terms' in unified_sizes:
            size = unified_sizes['terms']
        if style_locked and style.get("font_size"):
            size = max(7.0, min(28.0, float(style["font_size"])))
        source_size = float(block.meta.get('source_font_size') or size)
        if (
            plan_preview.strategy_id == StrategyId.BODY_FLOW.value
            and not plan_preview.toc
            and not plan_preview.terms
            and not chrome
        ):
            size = max(7.0, round(float(size) - BODY_FONT_REDUCE_PT, 1))
        if plan_preview.toc and block.source_id in toc_sizes:
            size = toc_sizes[block.source_id]
        bold = sum(len(s.get('text','')) for s in local_spans if 'bold' in s.get('font','').lower()) > sum(len(s.get('text','')) for s in local_spans)*.5
        if style_locked:
            bold = bool(style.get("bold"))
        # Align from source glyph positions only — never from title/section
        # type or "wide + near top" heuristics (those forced Purpose/body center).
        meta_align = block.meta.get('align')
        if anchored_icons:
            meta_align = 'left'
        if meta_align in {'left', 'center', 'right'}:
            source_align = meta_align
        else:
            source_align = infer_text_align(raw, original_rect, page.rect)
        centered = source_align == 'center'
        # Preserve semantic text, not the source PDF's arbitrary line wraps.
        text = repair_cached_controls(tb.translated_text.strip(), spans, control_maps)
        text = repair_legacy_prose_scripts(text, tb.source_text)
        icon_host = block.text if '[[ICON:' in (block.text or '') else (tb.source_text or '')
        text = ensure_icon_markers(icon_host, text)
        text = restore_toc_numbers(block.text, text)
        fields = field_rows(block.text)
        if fields:
            translated_fields = field_rows(text)
            if len(translated_fields) != len(fields):
                retain(report, block, '字段数量或换行结构不完整，已保留原文')
                continue
            text = '\n'.join(translated_fields)
        if anchored_icons:
            text = re.sub(r'\[\[ICON:(\d+)\]\]',
                lambda m: '' if int(m.group(1)) in anchored_icons else m.group(), text).strip()
        # Prefer strategy_id annotated at parse/LLM time; else heuristic.
        plan = resolve_compose_plan(
            block, text=text, source_text=tb.source_text,
        )
        toc = plan.toc
        terms = plan.terms
        keep_breaks = plan.keep_breaks
        short_label = plan.short_label
        element = plan.element
        strategy = plan.strategy_label
        if not style_locked and toc and 'toc' in unified_sizes:
            size = unified_sizes['toc']
        elif not style_locked and terms and 'terms' in unified_sizes:
            size = unified_sizes['terms']
        bbox_note = 'none'
        body_line = (plan.strategy_id == StrategyId.BODY_FLOW.value
                     and one_line_box and not fields and not floating
                     and not anchored_icons and source_align == 'left')
        if plan.widen or keep_one_line or body_line:
            needed = estimate_block_width_pt(text, size)
            if keep_one_line or body_line:
                needed = max(needed, measured_text_width(
                    re.sub(r'<[^>]+>', '', text), size, bold=bold, profile=font_profile,
                ))
            bounds = fitz.Rect(page.rect)
            if body_line:
                # Keep normal wrapping if the inferred column cannot
                # hold the line; do not force nowrap or shrink fonts.
                needed += 4
                bounds.x1 = min(bounds.x1, _body_line_right_limit(block, originals) + 12)
            before = fitz.Rect(rect)
            rect = _expand_rect_horizontally(
                rect, needed, bounds, obstacles, symmetric=centered,
                preserve_left=source_align != "center",
            )
            if abs(rect.width - before.width) > 0.5:
                bbox_note = f'widen {before.width:.0f}→{rect.width:.0f}pt'
            if not _shrink_away_from_locks(rect, locks, original_rect):
                _record_layout_decision(report, {
                    'page': block.page,
                    'source_id': block.source_id,
                    'block_type': block.type.value,
                    'element': element,
                    'text_preview': _preview_text(text),
                    'strategy': strategy,
                    'strategy_id': plan.strategy_id,
                    'layout_source': block.meta.get('layout_source'),
                    'align': 'n/a',
                    'font_size_src': source_size,
                    'font_size_used': size,
                    'font_scale': 1.0,
                    'line_height': 0,
                    'bbox': (rect.x0, rect.y0, rect.x1, rect.y1),
                    'bbox_adjust': bbox_note,
                    'result': '保留原文:与保护区相交',
                })
                retain(report, block, '与公式或图形保护区相交，已保留原文')
                continue
        try:
            markup, prose, archive = translated_html(
                text,
                size,
                toc=toc,
                terms=terms,
                keep_breaks=keep_breaks,
                nowrap=((short_label and '\n' not in block.text.strip())
                        or keep_breaks or keep_one_line) and not fields,
                inline_icons=_reflow_icons(block) or None,
                inline_styles=block.meta.get('inline_styles') or None,
            )
        except (ValueError, RuntimeError):
            _record_layout_decision(report, {
                'page': block.page,
                'source_id': block.source_id,
                'block_type': block.type.value,
                'element': element,
                'text_preview': _preview_text(text),
                'strategy': strategy,
                'strategy_id': plan.strategy_id,
                'layout_source': block.meta.get('layout_source'),
                'align': 'n/a',
                'font_size_src': source_size,
                'font_size_used': size,
                'font_scale': 1.0,
                'line_height': 0,
                'bbox': (rect.x0, rect.y0, rect.x1, rect.y1),
                'bbox_adjust': bbox_note,
                'result': '保留原文:行内公式无法排版',
            })
            retain(report,block,'行内公式无法可靠排版，已保留原文')
            continue
        indent = min(float(block.meta.get('first_line_indent') or 0), size * 2)
        indent_style = f' style="text-indent:{indent:.2f}pt"' if element == 'paragraph' and indent >= 3 and not toc and not terms else ''
        html = f'<div{indent_style}>' + markup + '</div>'
        if toc:
            try:
                html = toc_content(text, block)
            except ValueError as exc:
                retain(report, block, str(exc))
                continue
        if terms:
            from app.services.layout_strategy import parse_terms_entries
            entries = parse_terms_entries(text)
            if entries:
                html = TermsContent(entries, float(style.get("key_width") or 48))
        # ── Dynamic Scaling & Compression Algorithm ──
        # When translated text is longer than the original, systematically
        # try font-size reduction × line-height compression × scale_low
        # combinations.  Accept the first that fits; only retain original
        # text if even the most aggressive compression fails.
        #
        # Strategy priority (readability → space): original font/line-height
        # first, then progressively smaller × tighter down to 0.62× / 1.00
        # (absolute floor stays at min_font_size, default 7pt).
        # TOC / terms / font-locked fragments: freeze size (only tighten line-height)
        # so one paragraph cannot end up as two different faces.
        # Headers shrink until the whole title stays on one line.
        if keep_one_line:
            _COMPRESSION_LEVELS = [
                (1.00, 1.05, None),
                (0.92, 1.00, None),
                (0.85, 1.00, None),
                (0.78, 1.00, None),
                (0.70, 1.00, None),
                (0.62, 1.00, None),
            ]
        elif toc:
            _COMPRESSION_LEVELS = [(1.00, 1.00, None)]
        elif terms or block.meta.get("font_locked"):
            _COMPRESSION_LEVELS = [
                (1.00, 1.15, None), (1.00, 1.10, None),
                (1.00, 1.05, None), (1.00, 1.00, None),
                (0.95, 1.00, None), (11/12, 1.00, None),
                (0.875, 1.00, None), (0.85, 1.00, None),
            ]
        else:
            _COMPRESSION_LEVELS = [
                # (font_scale, line_height, scale_low_override)
                (1.00, 1.15, None),   # original — best readability
                (1.00, 1.10, None),   # compact line-height
                (0.95, 1.10, None),   # −5% font
                (0.95, 1.05, None),   # −5% font + tight lines
                (0.90, 1.05, None),   # −10% font + tight lines
                (0.90, 1.00, None),   # −10% font + min lines
                (0.85, 1.00, None),
                (0.78, 1.00, None),
                (0.70, 1.00, None),
                (0.62, 1.00, None),
            ]
        fitted = False
        missing_glyphs = False
        best_css = None
        best_floor = None
        best_font_scale = 1.0
        best_lh = 1.15
        best_adj_size = size
        # TOC / terms / body prose: never center. Center only for true
        # cover-style blocks (not plain paragraph strategy).
        if style_locked and style.get("align") in {"left", "center", "right", "justify"}:
            align = style["align"]
        elif keep_one_line and source_align in {'left', 'center', 'right'}:
            align = source_align
        elif toc or terms or plan.prefer_left:
            align = 'left'
        elif element == 'paragraph':
            # 正文压缩适配：通栏正文一律两端对齐（视觉靠左），禁止居中。
            align = 'right' if source_align == 'right' else 'justify'
        elif source_align == 'center':
            align = 'center'
        elif source_align == 'right':
            align = 'right'
        else:
            align = 'justify'
        tried = []
        fit_archive = merge_archives(archive, profile=font_profile)
        for font_scale, lh, sl_override in _COMPRESSION_LEVELS:
            adj_size = max(float(style.get("min_font_size") or 7), size * font_scale)
            floor = 1.0  # Explicit font steps only; no hidden renderer scaling.
            css = base_text_css(
                adj_size, line_height=lh, bold=bold, align=align, profile=font_profile,
            )
            if toc:
                css += TOC_CSS_RULES
            elif terms:
                css += TERMS_CSS_RULES
                if style.get("key_width"):
                    css += f"td.terms-key{{width:{float(style['key_width']):.1f}pt}}"
            with fitz.open() as trial:
                trial_page = trial.new_page(width=page.rect.width, height=page.rect.height)
                spare, scale = _insert_layout_html(
                    trial_page, rect, html, css=css, scale_low=floor, archive=fit_archive,
                )
                if spare < 0:
                    tried.append(f'scale={font_scale:.2f}/lh={lh:.2f}:溢出')
                    continue  # still doesn't fit — try next level
                words = trial_page.get_text('words')
                if any(w[0] < rect.x0 - .5 or w[2] > rect.x1 + .5 for w in words):
                    tried.append(f'scale={font_scale:.2f}/lh={lh:.2f}:水平裁切')
                    continue
                if not contains_text(prose, trial_page.get_text()):
                    missing_glyphs = True
                    tried.append(f'scale={font_scale:.2f}/lh={lh:.2f}:缺字')
                    continue
                fitted = True
                best_css = css
                best_floor = floor
                best_font_scale = adj_size * scale / float(style.get('font_size') or size)
                best_lh = lh
                best_adj_size = adj_size * scale
                tried.append(f'scale={font_scale:.2f}/lh={lh:.2f}:成功')
                break
        if not fitted:
            reason = ('译文字形完整性检查未通过，已保留原文' if missing_glyphs else
                      f'当前排版策略用尽（已试至 {adj_size:.2f}pt，可用 {rect.width:.1f}×{rect.height:.1f}pt），已保留原文')
            _record_layout_decision(report, {
                'page': block.page,
                'source_id': block.source_id,
                'block_type': block.type.value,
                'element': element,
                'text_preview': _preview_text(text),
                'strategy': strategy,
                'strategy_id': plan.strategy_id,
                'layout_source': block.meta.get('layout_source'),
                'align': align,
                'font_size_src': source_size,
                'font_size_used': best_adj_size,
                'font_scale': best_font_scale,
                'line_height': best_lh,
                'bbox': (rect.x0, rect.y0, rect.x1, rect.y1),
                'bbox_adjust': bbox_note,
                'compress_tried': tried,
                'min_font_size_tried': adj_size,
                'font_profile': font_profile,
                'result': f'保留原文:{reason}',
            })
            retain(report, block, reason)
            continue
        _record_layout_decision(report, {
            'page': block.page,
            'source_id': block.source_id,
            'block_type': block.type.value,
            'element': element,
            'text_preview': _preview_text(text),
            'strategy': strategy,
            'strategy_id': plan.strategy_id,
            'layout_source': block.meta.get('layout_source'),
            'align': align,
            'font_size_src': source_size,
            'font_size_used': best_adj_size,
            'font_scale': best_font_scale,
            'line_height': best_lh,
            'bbox': (rect.x0, rect.y0, rect.x1, rect.y1),
            'bbox_adjust': bbox_note,
            'compress_tried': tried,
            'min_font_size_tried': adj_size,
            'font_profile': font_profile,
            'result': '采用' if best_font_scale >= 0.999 and best_lh >= 1.14
                      else f'压缩适配 font×{best_font_scale:.2f} lh={best_lh:.2f}',
        })
        css = best_css
        floor = best_floor
        if best_adj_size < source_size * .85:
            report['style_warnings'].append({
                'source_id': block.source_id, 'page': block.page,
                'reason': '字号缩小超过 15%，需核对可读性',
            })
        prepared.append((block,rect,html,css,floor,line_rects,fit_archive,floating))
    return prepared, absorb_redacts
