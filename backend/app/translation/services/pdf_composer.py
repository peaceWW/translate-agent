from __future__ import annotations
from app.translation.schemas import LayoutBlock, TranslatedBlock
from app.translation.services.compose_strategies import (
    prepare_page_plans,
    TermsContent,
    _insert_layout_html,
    _parse_absorb_target,
    _fit_toc_group_sizes,
    _anchored_icon_ids,
    _reflow_icons,
    _block_line_rects,
    _filter_decorative_vectors,
    _page_unified_font_sizes,
    _significant_overlap,
    _shrink_away_from_locks,
    _body_line_right_limit,
    _expand_rect_horizontally,
    _shrink_prepared_pair,
    _preview_text,
    _record_layout_decision,
    _probe_layout,
)
from app.translation.services.document_structure import is_shell_block, is_script_symbol
from app.translation.services.layout_strategy import StrategyId, is_terms_abbrev_key, resolve_compose_plan
from app.translation.services.pdf_artwork import visible_vector_regions
from app.translation.services.pdf_background import presentation_backgrounds
from app.translation.services.pdf_fonts import optimize_pdf_fonts
from app.translation.services.pdf_runtime import serialized_pdf, yield_pdf_thread
from app.translation.services.pdf_text import font_control_maps
from app.translation.services.pdf_validation import _check_protected_pixels
from app.translation.services.translation_validation import translation_issue, is_literal
from collections import Counter
from pathlib import Path
import fitz
import logging
import re
import unicodedata

LAYOUT_VERSION = 33
logger = logging.getLogger(__name__)

# Overlap thresholds — relative to block area to avoid false positives from
# tiny edge overlaps that are common in PDF bbox reporting.
_MIN_OVERLAP_AREA = 5.0        # Minimum overlap area (sq pt) to consider significant
_OVERLAP_RATIO_INITIAL = 0.10  # 10% of block area — initial protected-region check
_OVERLAP_RATIO_PREPARED = 0.15 # 15% of block area — second-pass & prepared-vs-prepared check

_ABSORB_RE = re.compile(r'^\[MERGED_INTO:(.+?)\]$')


def _close_column_gaps(safe, decisions, obstacles):
    """Move adjacent body paragraphs into verified blank space, at most four lines."""
    preceding = []
    for block, rect, html, _, _, _, _, floating in sorted(safe, key=lambda entry: entry[1].y0):
        info = decisions[block.source_id]
        body = (info['element'] == 'paragraph' and info['strategy_id'] == StrategyId.BODY_FLOW.value
                and not block.meta.get('inline_icons') and not floating and isinstance(html, str) and '<img' not in html)
        above = [item for item in preceding if item[0].x0 < rect.x1 and item[0].x1 > rect.x0]
        if body and above:
            previous, prior, eligible = max(above, key=lambda item: item[0].y1)
            line = info['font_size_used'] * info['line_height']
            if (eligible and abs(previous.x0 - rect.x0) <= line * 2
                    and abs(previous.x1 - rect.x1) <= line
                    and 0 <= rect.y0 - previous.y1 - prior.get('shift_up_pt', 0) <= line
                    and abs(prior['font_size_used'] - info['font_size_used']) < .5):
                shift = min(4 * line, prior['spare_height'] - .5 * line)
                strip = fitz.Rect(rect.x0, rect.y0 - shift, rect.x1, rect.y0)
                if shift > 1 and not any(strip.intersects(r) for r in obstacles):
                    rect.y0 -= shift
                    rect.y1 -= shift
                    info['bbox'] = tuple(rect)
                    info['shift_up_pt'] = shift
        preceding.append((rect, info, body))


def _assert_image_inventory(source: fitz.Page, target: fitz.Page) -> None:
    def inventory(page):
        return Counter((item['digest'], tuple(round(v, 2) for v in item['bbox']))
                       for item in page.get_image_info(hashes=True))
    if inventory(source) - inventory(target):
        raise ValueError('原图对象或位置丢失，已阻止发布译文 PDF')


def _glyph_redaction_rects(line_rects, raw_blocks):
    """Hit intended glyph interiors, not the overlapping font boxes of next rows.

    A font's bounding box can extend beyond visible ink (especially large titles).
    Redacting an entire line box therefore also deletes retained neighbouring
    letters. Use narrow bands through each source glyph's centre, including the
    separate centres of superscripts/subscripts. Keep gaps between native lines.
    """
    bands = {}
    for raw in raw_blocks:
        for line in raw.get('lines', []):
            direction = line.get('dir', (1, 0))
            if abs(direction[0] - 1) > .035 or abs(direction[1]) > .035:
                continue
            box = fitz.Rect(line['bbox'])
            if box.is_empty:
                continue
            # Parser slices contain whole native rows (sometimes several same-row
            # fragments). A partial intersection with a neighbouring title is not
            # evidence that the title belongs to this translated block.
            owners = [fitz.Rect(r) for r in line_rects
                      if (box & fitz.Rect(r)).width >= box.width * .95
                      and fitz.Rect(r).y0 - .5 <= (box.y0+box.y1)/2 <= fitz.Rect(r).y1 + .5]
            if not owners:
                continue
            for span in line.get('spans', []):
                for char in span.get('chars', []):
                    if not char.get('c', '').strip():
                        continue
                    r = fitz.Rect(char['bbox'])
                    if r.is_empty:
                        continue
                    cy = (r.y0 + r.y1) / 2
                    half = min(.25, r.height / 4)
                    key = (round(cy-half, 4), round(cy+half, 4))
                    bands.setdefault(key, []).append((r.x0, r.x1))
    result = []
    for (y0, y1), intervals in bands.items():
        merged = []
        for x0, x1 in sorted(intervals):
            if merged and x0 <= merged[-1][1] + .1:
                merged[-1][1] = max(merged[-1][1], x1)
            else:
                merged.append([x0, x1])
        result.extend(fitz.Rect(x0, y0, x1, y1) for x0, x1 in merged)
    return result


def _is_inline_icon_rect(rect: fitz.Rect, originals: list[LayoutBlock]) -> bool:
    """True when ``rect`` is a small in-line icon already claimed by a text block."""
    if rect.is_empty or rect.get_area() < 1:
        return False
    for block in originals:
        if not block.translate:
            continue
        for icon in [*_reflow_icons(block), *block.meta.get('inline_signs', [])]:
            for box in icon.get('parts') or [icon.get('bbox')]:
                if box and len(box) == 4 and max(abs(a - b) for a, b in zip(rect, box)) <= .1:
                    return True
    return False


class PDFComposerService:
    """Replace text only after successful layout; keep original artwork and page geometry.

    Every page is redacted once, before adding any translations. Unplaceable blocks
    remain in the source language and are explicitly reported, never silently erased.
    """

    @serialized_pdf
    def copy_page(self, source_pdf: Path, output_pdf: Path, page_number: int) -> Path:
        """Copy an existing page without reflow, redaction or model work."""
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        temporary = output_pdf.with_suffix('.copying.pdf')
        try:
            with fitz.open(source_pdf) as source, fitz.open() as target:
                target.insert_pdf(source, from_page=page_number - 1, to_page=page_number - 1)
                target.save(temporary)
            temporary.replace(output_pdf)
            return output_pdf
        finally:
            temporary.unlink(missing_ok=True)

    @serialized_pdf
    def compose_page(self, source_pdf: Path, output_pdf: Path, page_number: int,
                     layout_blocks: list[LayoutBlock], translated: list[TranslatedBlock],
                     *, report: dict) -> Path:
        """Publish a single checked page without composing unfinished pages."""
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        page_source = output_pdf.with_suffix('.source.pdf')
        try:
            with fitz.open(source_pdf) as source, fitz.open() as page_doc:
                if not 1 <= page_number <= len(source):
                    raise ValueError('页码不存在')
                page_doc.insert_pdf(source, from_page=page_number - 1, to_page=page_number - 1)
                page_doc.save(page_source)
            blocks = [b.model_copy(update={'page': 1}) for b in layout_blocks if b.page == page_number]
            results = [b.model_copy(update={'page': 1}) for b in translated if b.page == page_number]
            self.compose(page_source, output_pdf, blocks, results, report=report)
            for entry in report.get('retained_blocks', []):
                entry['page'] = page_number
            for key in ('layout_decisions', 'style_warnings', 'block_outcomes'):
                for entry in report.get(key, []):
                    entry['page'] = page_number
            report['pixel_warnings'] = [re.sub(r'第 1 页', f'第 {page_number} 页', warning)
                                        for warning in report.get('pixel_warnings', [])]
            report['details'] = [f"第 {page_number} 页：{entry['reason']}" for entry in report.get('retained_blocks', [])]
            return output_pdf
        except ValueError as exc:
            message = re.sub(r'第 1 页', f'第 {page_number} 页', str(exc))
            raise ValueError(f'第 {page_number} 页：{message}') from exc
        finally:
            page_source.unlink(missing_ok=True)

    @serialized_pdf
    def assemble_pages(self, source_pdf: Path, output_pdf: Path, page_files: list[Path | None]) -> Path:
        """Assemble checked translations; None explicitly preserves an unselected source page."""
        temporary = output_pdf.with_suffix('.building.pdf')
        try:
            with fitz.open(source_pdf) as source, fitz.open() as combined:
                if len(page_files) != len(source):
                    raise ValueError('页面未全部完成，无法组装全文')
                for index, path in enumerate(page_files):
                    yield_pdf_thread()
                    if path is None:
                        combined.insert_pdf(source, from_page=index, to_page=index)
                        continue
                    with fitz.open(path) as page_doc:
                        if len(page_doc) != 1 or page_doc[0].rect != source[index].rect:
                            raise ValueError(f'第 {index + 1} 页尺寸检查失败')
                        _assert_image_inventory(source[index], page_doc[0])
                        combined.insert_pdf(page_doc)
                combined.set_metadata(source.metadata)
                combined.set_toc(source.get_toc())
                optimize_pdf_fonts(combined)
                combined.save(temporary, garbage=4, deflate=True)
            with fitz.open(source_pdf) as source, fitz.open(temporary) as checked:
                for source_page, checked_page in zip(source, checked):
                    _assert_image_inventory(source_page, checked_page)
            temporary.replace(output_pdf)
            return output_pdf
        finally:
            temporary.unlink(missing_ok=True)

    @serialized_pdf
    def compose(self, source_pdf: Path, output_pdf: Path, layout_blocks: list[LayoutBlock],
                translated: list[TranslatedBlock], *, report: dict | None = None) -> Path:
        report = report if report is not None else {}
        # Cached layouts must use the same text metrics as freshly parsed PDFs.
        fitz.TOOLS.set_small_glyph_heights(True)
        report.update(version=LAYOUT_VERSION, status="passed", translated_blocks=0,
                      retained_blocks=[], details=[], page_count=0, protected_regions_checked=0,
                      pixel_warnings=[], style_warnings=[], layout_decisions=[], block_outcomes=[])
        protected_pages = {}
        background_pages = {}
        translation_map = {t.source_id: t for t in translated}
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        temporary = output_pdf.with_suffix('.building.pdf')
        try:
            with fitz.open(source_pdf) as source, fitz.open(source_pdf) as doc:
                report['page_count'] = len(source)
                for page_index, page in enumerate(doc):
                    control_maps = font_control_maps(source[page_index])
                    originals = [b for b in layout_blocks if b.page == page_index + 1]
                    # Defend against stale annotations that re-enabled formulas
                    # as footers or expanded standalone variables into prose.
                    for b in originals:
                        if b.type.value == 'formula' or is_script_symbol(b.text):
                            b.translate = False
                            b.protected = True
                            b.meta.pop('chrome', None)
                    raw_blocks = [b for b in source[page_index].get_text('dict')['blocks'] if b['type'] == 0]
                    # Display formulas are LOCK; inline_math scraps are not (Step A).
                    def _is_display_lock(b: LayoutBlock) -> bool:
                        return (
                            b.type.value == 'formula'
                            and not b.translate
                            and not b.meta.get('inline_math')
                            and not b.meta.get('merge_into')
                        )

                    # Hard LOCK: display formulas + real images + non-translate figures
                    # that are not glossary-key false positives.
                    formula_rects = [
                        fitz.Rect(b.bbox.x0, b.bbox.y0, b.bbox.x1, b.bbox.y1)
                        for b in originals if _is_display_lock(b)
                    ]
                    number_rects = [fitz.Rect(b.bbox.x0, b.bbox.y0, b.bbox.x1, b.bbox.y1)
                                    for b in originals if b.type.value == 'page_number'
                                    and abs((b.meta.get('text_direction') or [1, 0])[1]) < .01]
                    backgrounds, background_art = presentation_backgrounds(source[page_index])
                    image_rects = [
                        r for r in (fitz.Rect(i['bbox']) for i in source[page_index].get_image_info())
                        if not _is_inline_icon_rect(r, originals) and r not in backgrounds
                    ]
                    figure_rects = [
                        fitz.Rect(b.bbox.x0, b.bbox.y0, b.bbox.x1, b.bbox.y1)
                        for b in originals
                        if (
                            not b.translate
                            and not b.meta.get('inline_math')
                            and not b.meta.get('inline_image')
                            and b.type.value in {'figure', 'table'}
                            and not is_terms_abbrev_key(b.text or '')
                            and fitz.Rect(b.bbox.x0,b.bbox.y0,b.bbox.x1,b.bbox.y1) not in backgrounds
                        )
                    ]
                    vector_rects = _filter_decorative_vectors(
                        visible_vector_regions(source[page_index]),
                        page.rect,
                    )
                    # Soft LOCK (vectors): used for body flow only — short labels /
                    # terms keys ignore them so decorative rules don't retain AB/RA.
                    hard_locks = list(formula_rects) + image_rects + figure_rects + number_rects + background_art
                    soft_locks = [r for r in vector_rects if r not in hard_locks]
                    # Pixel QA still watches formulas + images + figures (not thin rules).
                    protected = list(formula_rects) + image_rects + figure_rects + number_rects
                    unified_sizes = _page_unified_font_sizes(originals, translation_map)
                    toc_sizes = _fit_toc_group_sizes(originals, translation_map)
                    prepared, absorb_redacts = prepare_page_plans(
                        originals=originals,
                        translation_map=translation_map,
                        raw_blocks=raw_blocks,
                        report=report,
                        image_rects=image_rects,
                        hard_locks=hard_locks,
                        soft_locks=soft_locks,
                        page=page,
                        unified_sizes=unified_sizes,
                        toc_sizes=toc_sizes,
                        control_maps=control_maps,
                        background_art=background_art,
                        backgrounds=backgrounds,
                        retain=self._retain)
                    decisions = {d['source_id']: d for d in report['layout_decisions']}
                    # Resolve geometry before the single pre-redaction check.
                    overlaps_small = set()
                    for i in range(len(prepared)):
                        for j in range(i + 1, len(prepared)):
                            item, other = prepared[i], prepared[j]
                            if not _significant_overlap(item[1], other[1], _OVERLAP_RATIO_PREPARED):
                                continue
                            pair = _shrink_prepared_pair(item[1], other[1])
                            if pair is None:
                                overlaps_small.update((item[0].source_id, other[0].source_id))
                                continue
                            for index, box in zip((i, j), pair):
                                entry = prepared[index]
                                prepared[index] = (entry[0], box, *entry[2:])
                                decisions[entry[0].source_id]['bbox_adjust'] = 'separate overlapping regions'
                    safe = []
                    for item in prepared:
                        yield_pdf_thread()
                        block, rect, html, css, floor, line_rects, archive, floating, prose = item
                        if block.source_id in overlaps_small:
                            self._retain(report, block, '与相邻译文区域重叠且无法安全分隔，已保留原文')
                            continue
                        # Second pass: shrink again vs HARD locks only (formulas/images/figures).
                        # Soft vector rules already ignored for terms/short labels above.
                        adjusted = fitz.Rect(rect)
                        source_box = fitz.Rect(block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1)
                        second_locks = [r for r in hard_locks
                                        if r not in background_art or not r.intersects(source_box)]
                        plan_again = resolve_compose_plan(block, text=block.text, source_text=block.text)
                        if (
                            plan_again.strategy_id == StrategyId.BODY_FLOW.value
                            and not is_terms_abbrev_key(block.text or '')
                        ):
                            second_locks = second_locks + soft_locks
                        if not _shrink_away_from_locks(adjusted, second_locks, fitz.Rect(
                            block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1,
                        )):
                            self._retain(report, block, '与公式或图形保护区相交，已保留原文')
                            continue
                        decision = decisions[block.source_id]
                        decision['bbox'] = tuple(adjusted)
                        status, spare = _probe_layout(page, adjusted, html, css, archive, prose, self._contains_text)
                        if status != 'ok':
                            reason = {'missing': '译文字形完整性检查未通过', 'clip': '译文超出栏宽',
                                      'overflow': '译文超出可用高度'}[status]
                            decision['result'] = '保留原文:' + reason
                            self._retain(report, block, reason + '，已保留原文')
                            continue
                        decision['spare_height'] = spare
                        decision['result'] = '采用'
                        safe.append((block, adjusted, html, css, floor, line_rects, archive, floating))
                    raw_glyphs = source[page_index].get_text(
                        'rawdict', flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)['blocks']
                    verified_safe = []
                    for item in safe:
                        safe_block,_,_,_,_,line_rects,_,_ = item
                        source_rects = [*line_rects, *absorb_redacts.get(safe_block.source_id, [])]
                        if safe_block.meta.get('drop_cap_bbox'):
                            source_rects.append(fitz.Rect(safe_block.meta['drop_cap_bbox']))
                        removals = _glyph_redaction_rects(source_rects, raw_glyphs)
                        if not removals:
                            self._retain(report, safe_block, '无法确定原文字形清除范围，已保留原文')
                            continue
                        if any(removal.intersects(image) for removal in removals for image in image_rects):
                            self._retain(report, safe_block, '原文字形位于受保护原图内，清除会改变原图显示，已保留原文')
                            continue
                        verified_safe.append(item)
                        for removal in removals:
                            page.add_redact_annot(removal, fill=False, cross_out=False)
                    safe = verified_safe
                    safe_ids = {item[0].source_id for item in safe}
                    if safe:
                        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                                              graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                                              text=fitz.PDF_REDACT_TEXT_REMOVE)
                        remaining = [fitz.Rect(w[:4]) for w in page.get_text('words')]
                        _close_column_gaps(safe, decisions, hard_locks + soft_locks + remaining)
                    # Never redact image objects: native redaction can remove a different
                    # image in nested PDF content streams. Mask only the old icon footprint.
                    # Source artwork remains embedded; protected-region QA checks visibility.
                    icon_rects = []
                    for block, *_rest in safe:
                        for icon in [*_reflow_icons(block), *block.meta.get("inline_signs", [])]:
                            bb = icon.get('bbox')
                            if bb and len(bb) >= 4:
                                icon_rects.append(fitz.Rect(bb))
                    if icon_rects:
                        for icon_rect in icon_rects:
                            mask = fitz.Rect(icon_rect.x0-.4, icon_rect.y0-.4,
                                             icon_rect.x1+.4, icon_rect.y1+.4)
                            page.draw_rect(mask, color=None, fill=(1, 1, 1), overlay=True)
                    for block,rect,html,css,floor,_,archive,_ in safe:
                        spare,scale = _insert_layout_html(page,rect,html,css=css,scale_low=floor,archive=archive)
                        if spare < 0:
                            raise ValueError(f'第 {block.page} 页排版回填失败，已停止生成 PDF')
                        report['translated_blocks'] += 1
                    retained = {entry['source_id']: entry['reason'] for entry in report['retained_blocks']}
                    for sid, reason in retained.items():
                        if sid in decisions:
                            decisions[sid]['result'] = '保留原文:' + reason
                    for block in originals:
                        tb = translation_map.get(block.source_id)
                        target = block.meta.get('merge_into') or (_parse_absorb_target(tb.translated_text) if tb else None)
                        reason = retained.get(block.source_id)
                        if target:
                            translation_status = 'merged'
                            layout_status = 'absorbed' if target in safe_ids else 'original_retained'
                            reason = None if target in safe_ids else '合并主块未成功回填，保留原文'
                        elif not block.translate or is_shell_block(block.text) or (tb and is_literal(block.text) and tb.translated_text.strip() == block.text.strip()):
                            translation_status, layout_status = 'protected', 'source_preserved'
                        else:
                            issue = translation_issue(tb.source_text, tb.translated_text, tb.qa.get('target_lang', 'zh')) if tb else '缺少译文'
                            translation_status = (
                                'unchanged_suspected' if issue and '疑似漏译' in issue else
                                (tb.qa.get('translation_status', 'failed') if tb else 'failed') if not tb or tb.translated_text.startswith('[翻译失败:') else 'failed' if issue else 'translated')
                            layout_status = 'inserted' if block.source_id in safe_ids else 'original_retained'
                        report['block_outcomes'].append({
                            'source_id': block.source_id, 'page': block.page,
                            'translation_status': translation_status, 'layout_status': layout_status,
                            'reason': reason, 'source_preview': _preview_text(block.text),
                            'translate_required': block.translate,
                            'recognition_source': block.meta.get('layout_source', 'parser'),
                            'style_code': block.meta.get('style_code'),
                        })
                    protected_pages[page_index] = protected
                    background_pages[page_index] = (backgrounds, [r for item in safe for r in [item[1], *item[5]]])
                if report['retained_blocks'] or report.get('pixel_warnings') or report.get('style_warnings'):
                    report['status'] = 'needs_review'
                if report.get('pixel_warnings'):
                    report.setdefault('details', []).extend(report['pixel_warnings'])
                report['coverage_counts'] = dict(Counter(f"{x['translation_status']}/{x['layout_status']}" for x in report['block_outcomes']))
                optimize_pdf_fonts(doc)
                doc.save(temporary, garbage=4, deflate=True)
            with fitz.open(temporary) as checked, fitz.open(source_pdf) as original:
                if len(checked) != len(original) or any(a.rect != b.rect for a,b in zip(checked,original)):
                    raise ValueError('页数或页面尺寸发生变化，已停止生成 PDF')
                for index, (original_page, checked_page) in enumerate(zip(original, checked)):
                    _assert_image_inventory(original_page, checked_page)
                    _check_protected_pixels(original_page, checked_page, protected_pages[index], report, index + 1)
                    backgrounds, allowed = background_pages[index]
                    _check_protected_pixels(original_page, checked_page, backgrounds, report, index + 1, allowed=allowed)
                    retained_ids = {entry['source_id'] for entry in report['retained_blocks']}
                    for block in layout_blocks:
                        if block.page != index + 1:
                            continue
                        if not (is_shell_block(block.text) or
                                block.source_id in retained_ids and resolve_compose_plan(block).toc):
                            continue
                        clip = fitz.Rect(block.bbox.x0, block.bbox.y0, block.bbox.x1, block.bbox.y1)
                        expected = original_page.get_text(clip=clip)
                        actual = checked_page.get_text(clip=clip)
                        if expected.strip() and not self._contains_text(expected, actual):
                            raise ValueError(f'第 {index+1} 页保留原文内容受损：{block.source_id}，已阻止发布')
            temporary.replace(output_pdf)
            return output_pdf
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _contains_text(expected: str, actual: str) -> bool:
        def normalize(s):
            return ''.join(c for c in unicodedata.normalize('NFKC',s) if not c.isspace() and c != '\u00ad')
        # PDF extraction may reorder positioned glyph runs, so compare multiplicities.
        return not (Counter(normalize(expected)) - Counter(normalize(actual)))

    @staticmethod
    def _retain(report, block, reason):
        report['retained_blocks'].append({'page':block.page,'source_id':block.source_id,'reason':reason})
        report['details'].append(f'第 {block.page} 页：{reason}')
