"""Conservative recognition of white presentation backdrops, never scanned pages."""
import fitz
import numpy as np


def presentation_backgrounds(page):
    if page.rotation:
        return [], []
    lines = [fitz.Rect(line['bbox']) for b in page.get_text('dict')['blocks'] if b['type'] == 0
             for line in b.get('lines', [])
             if any(s.get('text', '').strip() for s in line['spans'])
             and abs(line.get('dir', (1, 0))[1]) < .01
             and line['bbox'][1] >= page.rect.height * .10
             and line['bbox'][3] <= page.rect.height * .90]
    if not lines:
        return [], []
    backgrounds, artwork = [], []
    for info in page.get_image_info(xrefs=True):
        rect = fitz.Rect(info['bbox'])
        if not info['xref'] or any(abs(a-b) > .5 for a,b in zip(rect, page.rect)):
            continue
        transform = info.get('transform', ())
        if len(transform) != 6 or abs(transform[1]) > .01 or abs(transform[2]) > .01 or transform[0] <= 0 or transform[3] <= 0:
            continue
        pix = fitz.Pixmap(page.parent, info['xref'])
        if pix.colorspace is None:
            continue
        if pix.colorspace.n != 3:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
        white = np.all(pixels >= 245, axis=2)
        if white.mean() < .80:
            continue
        sx, sy = pix.width / rect.width, pix.height / rect.height
        eligible = 0
        for line in lines:
            r = line & rect
            x0,x1 = max(0,int((r.x0-rect.x0)*sx)), min(pix.width,int(np.ceil((r.x1-rect.x0)*sx)))
            y0,y1 = max(0,int((r.y0-rect.y0)*sy)), min(pix.height,int(np.ceil((r.y1-rect.y0)*sy)))
            region = white[y0:y1,x0:x1]
            if region.size and region.mean() >= .98:
                eligible += 1
        # Edge watermarks can cross colored frames; only interior prose is relevant.
        if not eligible or eligible / len(lines) < .6:
            continue
        backgrounds.append(rect)
        for y in range(0,pix.height,16):
            for x in range(0,pix.width,16):
                tile = white[y:y+16,x:x+16]
                if 1-tile.mean() > .02:
                    # Tile bounds include blank margins around thin frames. Only
                    # lock the actual colored pixels, not nearby native text.
                    ys, xs = np.where(~tile)
                    artwork.append(fitz.Rect(rect.x0+(x+xs.min())/sx,rect.y0+(y+ys.min())/sy,
                        rect.x0+(x+xs.max()+1)/sx,rect.y0+(y+ys.max()+1)/sy))
    return backgrounds, artwork
