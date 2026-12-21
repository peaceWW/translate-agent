"""Deterministic PDF region analysis, inspired by measured WPS geometry.

Only the .4 overlap / 1.0 height gap tests are recovered branch rules. Other
guards are our conservative policy, not a reproduction of WPS internals.
See ADR-0003. Input spans remain intact for font/script recovery downstream.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re


REGION_VERSION = "geometry-v1"
_LIST = re.compile(r"^\s*(?:[•●▪■\uf06c\uf06e]|[-–]\s|\(?\d{1,3}[.)]\s|[a-zA-Z][.)]\s)")
_MARKER_ONLY = re.compile(r"^\s*[•●▪■\uf06c\uf06e]\s*$")
_END = re.compile(r'[.!?。！？:：;；]["\u201d\u2019)\]]?$')
_HARD_BREAKS = {"style", "list", "column", "separator", "rotation", "blank", "gap", "indent"}


@dataclass(frozen=True)
class RegionRules:
    enabled: bool = True
    min_line_overlap: float = .4
    max_inline_gap: float = 1.0
    min_font_ratio: float = .77
    max_wrap_gap: float = .65
    direction_tolerance: float = .035

    def __post_init__(self):
        for value in (self.min_line_overlap, self.min_font_ratio):
            if not math.isfinite(value) or not 0 < value <= 1:
                raise ValueError("Overlap and font ratios must be in (0, 1]")
        for value in (self.max_inline_gap, self.max_wrap_gap, self.direction_tolerance):
            if not math.isfinite(value) or value < 0:
                raise ValueError("Geometry tolerances must be finite and non-negative")


def _union(rects):
    return [min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects)]


def _height(rect):
    return max(.01, rect[3] - rect[1])


def _text(line):
    return ''.join(s.get('text', '') for s in line.get('spans', []))


def _style(line):
    spans = [s for s in line.get('spans', []) if s.get('text', '').strip()]
    if not spans:
        return 0., False, 0
    weights = Counter()
    for s in spans:
        # Dominant face prevents a subscript or hyperlink from changing a row.
        key = (round(float(s.get('size', 0)), 1),
               bool(s.get('flags', 0) & 16 or 'bold' in s.get('font', '').lower()),
               int(s.get('color', 0)))
        weights[key] += len(s['text'].strip())
    return weights.most_common(1)[0][0]


def _upright(line, rules):
    dx, dy = line.get('dir', (1., 0.))
    return abs(dx - 1) <= rules.direction_tolerance and abs(dy) <= rules.direction_tolerance


def _same_style(a, b, rules, *, paragraph=False):
    sa, sb = _style(a), _style(b)
    ratio = min(sa[0], sb[0]) / max(sa[0], sb[0], .01)
    if not paragraph and _MARKER_ONLY.fullmatch(_text(a)):
        return True  # Bullets commonly use a different symbol font and size.
    return ratio >= rules.min_font_ratio and (not paragraph or sa[1] == sb[1])


def _blocked(a, b, obstacles):
    # Test the open corridor between text, not the union containing backgrounds.
    if b[1] >= a[3] - .5:
        corridor = [max(a[0], b[0]), a[3], min(a[2], b[2]), b[1]]
    else:
        corridor = [a[2], max(a[1], b[1]), b[0], min(a[3], b[3])]
    if corridor[2] <= corridor[0] or corridor[3] < corridor[1]:
        return False
    return any(min(corridor[2], r[2]) > max(corridor[0], r[0])
               and min(corridor[3] + .1, r[3]) > max(corridor[1] - .1, r[1])
               for r in obstacles)


def page_separators(page):
    """Standalone images and straight rules; enclosing frames are not barriers."""
    result = []
    for info in page.get_image_info():
        r = info['bbox']
        if (r[2] - r[0]) * (r[3] - r[1]) < page.rect.get_area() * .6:
            result.append(list(r))
    for d in page.get_drawings():
        if not d.get('stroke_opacity'):
            continue
        for item in d.get('items', []):
            if item[0] != 'l':
                continue
            p, q = item[1:3]
            # Diagonal artwork is not a column or paragraph separator.
            if min(abs(p.x-q.x), abs(p.y-q.y)) > 1:
                continue
            if max(abs(p.x-q.x), abs(p.y-q.y)) < 12:
                continue
            pad = max(.25, float(d.get('width') or 0) / 2)
            result.append([min(p.x,q.x)-pad, min(p.y,q.y)-pad,
                           max(p.x,q.x)+pad, max(p.y,q.y)+pad])
    return result


def _join_inline(a, b):
    spans = list(a['spans'])
    gap = b['bbox'][0] - a['bbox'][2]
    needs_space = gap > .15 * min(_style(a)[0], _style(b)[0]) or _MARKER_ONLY.fullmatch(_text(a))
    if needs_space and _text(a) and _text(b) and not _text(a)[-1].isspace() and not _text(b)[0].isspace():
        # Add a separator as a distinct zero-width span; never mutate source spans.
        end = a['bbox'][2]
        space = dict(spans[-1], text=' ', bbox=[end, a['bbox'][1], end, a['bbox'][3]])
        spans.append(space)
    return dict(a, spans=spans + list(b['spans']), bbox=_union([a['bbox'], b['bbox']]),
                source_refs=a['source_refs'] + b['source_refs'])


def segment_text_blocks(raw_blocks, *, obstacles=(), rules=None):
    """Return synthetic raw blocks with stable provenance and boundary reasons.

    Same-row fragments are joined first, then compatible rows form regions.
    Original block membership is a hint, not a hard region boundary. Tables,
    headings, lists and rotated text must not be glued into a prose paragraph.
    """
    rules = rules or RegionRules()
    if not rules.enabled:
        return raw_blocks
    lines, rotated, blanks = [], [], set()
    for bi, raw in enumerate(raw_blocks):
        if raw.get('type') != 0:
            continue
        for li, line in enumerate(raw.get('lines', [])):
            node = dict(line, source_refs=[[bi, li]])
            if not _text(node).strip():
                blanks.add((bi, li))
                continue
            if not _upright(node, rules):
                rotated.append(node)
            else:
                lines.append(node)
    lines.sort(key=lambda l: (l['bbox'][1], l['bbox'][0]))

    # A repeated gutter is evidence of columns/table cells even if each gap is
    # small enough to pass the inline test. Bucket repeated left edges first.
    starts = Counter(round(l['bbox'][0] / 3) for l in lines)
    rows = []
    active = []
    for line in lines:
        b = line['bbox']
        active = [i for i in active if rows[i]['bbox'][3] >= b[1]]
        best = None
        for i in active:
            left, right = sorted((rows[i], line), key=lambda l: l['bbox'][0])
            a, rb = left['bbox'], right['bbox']
            overlap = min(a[3], rb[3]) - max(a[1], rb[1])
            gap = rb[0] - a[2]
            height = max(_height(a), _height(rb))
            marker = bool(_MARKER_ONLY.fullmatch(_text(left)))
            repeated_gutter = (starts[round(rb[0]/3)] >= 3 and starts[round(a[0]/3)] >= 3
                               and gap > .6 * height and not marker)
            if (gap >= -.1 and gap <= rules.max_inline_gap * height
                    and overlap / min(_height(a), _height(rb)) >= rules.min_line_overlap
                    and (marker or abs(a[3]-rb[3]) <= height * .3)
                    and _same_style(left, right, rules)
                    and not repeated_gutter and not _blocked(a, rb, obstacles)):
                if best is None or gap < best[0]:
                    best = (gap, i, left, right)
        if best is not None:
            i = best[1]
            rows[i] = _join_inline(best[2], best[3])
        else:
            active.append(len(rows))
            rows.append(line)

    groups = []
    active_groups = []
    for line in sorted(rows, key=lambda l: (l['bbox'][1], l['bbox'][0])):
        b = line['bbox']
        candidates = []
        reasons = []
        nearby_gaps = []
        active_groups = [g for g in active_groups
                         if b[1] - g['lines'][-1]['bbox'][3]
                         <= max(6., _height(g['lines'][-1]['bbox']) * rules.max_wrap_gap * 3)]
        for g in active_groups:
            prev = g['lines'][-1]
            a = prev['bbox']
            height = max(_height(a), _height(b))
            gap = b[1] - a[3]
            overlap = min(a[2], b[2]) - max(a[0], b[0])
            if gap < -height * .2 or overlap <= 0:
                continue
            nearby_gaps.append(abs(gap))
            same_source = bool({r[0] for r in prev['source_refs']} & {r[0] for r in line['source_refs']})
            reason = None
            if any(bi == bj and any((bi, k) in blanks for k in range(li+1, lj))
                   for bi, li in prev['source_refs'] for bj, lj in line['source_refs']):
                reason = 'blank'
            elif _blocked(a, b, obstacles):
                reason = 'separator'
            elif gap > max(6., height * rules.max_wrap_gap):
                reason = 'gap'
            elif not _same_style(prev, line, rules, paragraph=True):
                reason = 'style'
            elif _LIST.match(_text(line)):
                reason = 'list'
            elif abs(a[0]-b[0]) > height * 2.2:
                reason = 'column'
            if reason:
                reasons.append((abs(gap), reason))
                continue
            previous, following = _text(prev).strip(), _text(line).strip()
            continuation = (not _END.search(previous) and len(previous.split()) >= 3
                            and bool(re.match(r'[a-z\u3400-\u9fff]', following))
                            and abs(a[0]-b[0]) <= height * .6)
            if same_source or continuation:
                candidates.append((-abs(gap), 2 if same_source else 1, g))
        # Never jump over a closer incompatible heading / list / text region.
        if nearby_gaps:
            candidates = [c for c in candidates if -c[0] <= min(nearby_gaps) + 1]
        if candidates:
            g = max(candidates, key=lambda c: c[:2])[2]
            g['lines'].append(line)
        else:
            reason = min(reasons)[1] if reasons else 'source_block'
            g = {'lines': [line], 'region_boundary_before': reason}
            groups.append(g)
            active_groups.append(g)
    # Retain rotated content as protected independent objects, never huge body boxes.
    groups.extend({'lines': [l], 'region_boundary_before': 'rotation'} for l in rotated)
    result = []
    for g in groups:
        refs = [r for l in g['lines'] for r in l['source_refs']]
        key = min(refs)
        result.append(dict(g, type=0, bbox=_union([l['bbox'] for l in g['lines']]),
                           region_id=f'r{key[0]}_{key[1]}', region_version=REGION_VERSION,
                           region_source_lines=refs,
                           region_kind='rotated_text' if g['region_boundary_before']=='rotation'
                           else 'list_item' if _LIST.match(_text(g['lines'][0])) else 'text'))
    result.sort(key=lambda g: min(g['region_source_lines']))
    return result


def regions_allow_merge(a, b):
    """Shared guard for later layout and semantic repair; legacy blocks still work."""
    if b.meta.get('paragraph_break_before') in _HARD_BREAKS:
        return False
    if a.meta.get('region_kind') == 'rotated_text' or b.meta.get('region_kind') == 'rotated_text':
        return False
    if (a.meta.get('region_id') != b.meta.get('region_id')
            and b.meta.get('region_boundary_before') in _HARD_BREAKS):
        return False
    return True
