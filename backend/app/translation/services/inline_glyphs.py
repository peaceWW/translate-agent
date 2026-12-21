"""Reconstruct raster math embedded between ordinary PDF text runs."""
from pathlib import Path
import re

import fitz

from app.translation.services.protection import QUANTITY_PATTERN


def _text(line):
    return ''.join(s['text'] for s in line['spans']).strip()


def restore_drop_caps(blocks):
    """Normalize a raised capital only when wrapped prose returns to its left edge."""
    text_blocks = [block for block in blocks if block['type'] == 0 and block['lines']]
    for block in text_blocks:
        lines = block['lines']
        for i in range(len(lines) - 1, -1, -1):
            cap = lines[i]
            if not re.fullmatch(r'[A-Z]', _text(cap)):
                continue
            wrapped = lines[i+1:i+4]
            if len(lines) == 1:
                # Some writers emit the large initial in a separate PDF text object.
                adjacent = [other['lines'][:3] for other in text_blocks if len(other['lines']) >= 3
                            and abs(other['lines'][0]['bbox'][0] - cap['bbox'][2]) < 6
                            and abs(other['lines'][0]['bbox'][1] - cap['bbox'][1]) < 8]
                if len(adjacent) == 1:
                    wrapped = adjacent[0]
            if len(wrapped) < 3:
                continue
            first, second, following = wrapped
            if not re.match(r'[A-Za-z]{3,}\b\s+[A-Za-z]', _text(first)):
                continue
            if any(line.get('dir', (1, 0))[0] < .999 for line in (cap, first, second, following)):
                continue
            big, a, b, c = [fitz.Rect(line['bbox']) for line in (cap, first, second, following)]
            em = a.height
            if not (em > 0 and 1.8 * em <= big.height <= 3.8 * em
                    and abs(big.y0 - a.y0) <= .6 * em and big.y1 >= b.y0 + .4 * em
                    and -.15 * em <= a.x0 - big.x1 <= .55 * em
                    and abs(a.x0 - b.x0) <= .25 * em and abs(c.x0 - big.x0) <= .3 * em
                    and min(a.width, b.width) >= 6 * em
                    and all(.8 * em <= r.height <= 1.2 * em for r in (b, c))
                    and all(.8 * em <= gap <= 1.65 * em for gap in (b.y0 - a.y0, c.y0 - b.y0))):
                continue
            # Inherit the body style, retaining the source capital's actual redaction box.
            first['spans'][0] = dict(first['spans'][0], drop_cap_bbox=list(big),
                                     text=_text(cap) + first['spans'][0]['text'].lstrip())
            a.x0 = b.x0 = big.x0
            first['bbox'], second['bbox'] = tuple(a), tuple(b)
            del lines[i]


def join_inline_glyphs(page, blocks, images, asset_dir: Path):
    """Join only tightly bracketed runs or a baseline-aligned variable at EOL."""
    if not images or page.rotation:
        return set()
    lines = [line for block in blocks if block['type'] == 0 for line in block['lines']
             if line.get('dir', (1, 0))[0] > .999 and _text(line)]
    if any('[[RASTER_MATH]]' in _text(line) for line in lines):
        return set()
    lines.sort(key=lambda line: line['bbox'][0])
    used = set()
    removed = set()
    for left in lines:
        if id(left) in removed:
            continue
        box = fitz.Rect(left['bbox'])
        em = box.height
        if not 6 <= em <= 24 or not re.search(r'[A-Za-z]{2}', _text(left)):
            continue
        row = [line for line in lines if id(line) not in removed
               and line['bbox'][0] >= box.x1 - .1 and abs(line['bbox'][1] - box.y0) < .18 * em]
        for right in [*row, None]:
            if right and right['bbox'][0] > box.x1 + 3 * em:
                # The next run belongs to another column. Check the line end only.
                right = None
            end = right['bbox'][0] if right else box.x1 + 3 * em
            parts = sorted((r for r in images if tuple(r) not in used
                            and box.x1 - .1 <= r.x0 < end and r.x1 <= end + .1
                            and box.y0 - .1 * em <= r.y0 and r.y1 <= box.y1 + .2 * em
                            and 0 < r.width <= em and r.height > 0), key=lambda r: r.x0)
            if not parts or len(parts) > 6:
                break
            clip = fitz.Rect(parts[0])
            for part in parts[1:]:
                clip |= part
            if (clip.width > 2.6 * em or clip.x0 - box.x1 > .55 * em
                    or (right and end - clip.x1 > .55 * em)
                    or any(not -.2 <= b.x0 - a.x1 <= .2 * em for a, b in zip(parts, parts[1:]))):
                break
            # A minus is a thin centred stroke immediately preceding a measured value.
            minus = (len(parts) == 1 and right and .4 * em < clip.width < em
                     and clip.height < .14 * em and .35 < (clip.y0 - box.y0) / em < .65
                     and end - clip.x1 < .25 * em
                     and _text(right)[0].isdigit() and QUANTITY_PATTERN.match(_text(right)))
            # Compound variables have a base glyph and a lower, smaller subscript.
            variable = any(a.height >= .55 * em and b.y0 > a.y0 + .18 * em
                           and b.height < a.height for a, b in zip(parts, parts[1:]))
            # Preserve the actual raster prefix (e.g. µ) without guessing its Unicode value.
            prefix = (len(parts) == 1 and right and .25 * em < clip.width < .95 * em
                      and .35 * em < clip.height <= em and end - clip.x1 < .2 * em
                      and re.search(r'\d$', _text(left))
                      and re.match(r'(?:Hz|[mAsVWFH])\b', _text(right)))
            if not minus and not variable and not prefix:
                break
            # Do not absorb artwork or copy native lettering into the raster.
            if any(r.intersects(clip) and r not in parts for r in images):
                break
            if any(fitz.Rect(line['bbox']).intersects(clip) for line in lines
                   if line is not left and line is not right and id(line) not in removed):
                break
            data = dict(bbox=list(clip), parts=[list(r) for r in parts])
            if minus:
                data['quantity'] = minus.group()
                marker = ' −'
            else:
                path = asset_dir / f'p{page.number + 1}_math_{len(used)}.png'
                page.get_pixmap(matrix=fitz.Matrix(6, 6), clip=clip, alpha=True).save(str(path))
                data.update(image_path=str(path), width=clip.width, height=clip.height)
                marker = ' [[RASTER_MATH]]' if prefix else ' [[RASTER_MATH]] '
            used.update(tuple(r) for r in parts)
            left['spans'].append(dict(left['spans'][-1], bbox=tuple(clip), text=marker, raster_math=data))
            box.x1 = clip.x1
            if right:
                left['spans'].extend(right['spans'])
                box.x1 = right['bbox'][2]
                removed.add(id(right))
            left['bbox'] = tuple(box)
            if not right:
                break
    for block in blocks:
        if block['type'] == 0:
            block['lines'] = [line for line in block['lines'] if id(line) not in removed]
    return used


def bind_inline_glyphs(group):
    icons, signs = [], []
    for row in group:
        for span in row['spans']:
            data = span.get('raster_math')
            if not data:
                continue
            if 'quantity' in data:
                signs.append(data)
            else:
                icons.append(dict(data, id=len(icons)))
    meta = {}
    for row in group:
        for span in row['spans']:
            if 'drop_cap_bbox' in span:
                meta['drop_cap_bbox'] = span['drop_cap_bbox']
    if icons:
        ids = iter(range(len(icons)))
        for row in group:
            row['text'] = re.sub(r'\[\[RASTER_MATH\]\]', lambda _: f'[[ICON:{next(ids)}]]', row['text'])
        meta['inline_icons'] = icons
    if signs:
        meta['inline_signs'] = signs
    return meta
