"""Rendered PDF publication guard; thresholds unchanged."""
import fitz

def _check_protected_pixels(source_page, target_page, protected, report, page_number, allowed=()):
    """Validate the saved artifact, not MuPDF's transient mutated-page render cache."""
    for ri, rect in enumerate(protected):
        inset = fitz.Rect(rect.x0 + 1, rect.y0 + 1, rect.x1 - 1, rect.y1 - 1)
        clip = inset & target_page.rect
        if clip.is_empty or clip.width < 2 or clip.height < 2:
            report['protected_regions_checked'] += 1
            continue
        a = source_page.get_pixmap(matrix=fitz.Matrix(1,1),clip=clip,alpha=False)
        b = target_page.get_pixmap(matrix=fitz.Matrix(1,1),clip=clip,alpha=False)
        if a.samples != b.samples:
            import numpy as np
            aa = np.frombuffer(a.samples,dtype=np.uint8).astype(int)
            bb = np.frombuffer(b.samples,dtype=np.uint8).astype(int)
            if aa.shape == bb.shape and allowed:
                changed = (np.abs(aa-bb)>12).reshape(a.height,a.width,a.n)
                watched = np.ones((a.height,a.width), dtype=bool)
                for text_rect in allowed:
                    r = fitz.Rect(text_rect) & clip
                    if not r.is_empty:
                        x0,x1 = max(0,int(np.floor(r.x0-a.x))), min(a.width,int(np.ceil(r.x1-a.x)))
                        y0,y1 = max(0,int(np.floor(r.y0-a.y))), min(a.height,int(np.ceil(r.y1-a.y)))
                        watched[y0:y1,x0:x1] = False
                diff_ratio = float(changed[watched].mean()) if watched.any() else 0
            else:
                diff_ratio = float(np.mean(np.abs(aa-bb)>12)) if aa.shape == bb.shape else 1.0
            # Small regions are more sensitive to edge effects; use higher tolerance.
            area = clip.width * clip.height
            threshold = 0.05 if area < 2500 else 0.002
            if aa.shape != bb.shape or diff_ratio > threshold:
                message = (
                    f'第 {page_number} 页保护区#{ri} '
                    f'({rect.x0:.0f},{rect.y0:.0f},{rect.x1:.0f},{rect.y1:.0f}) '
                    f'差异={diff_ratio:.4f} 阈值={threshold:.4f}'
                )
                report.setdefault('pixel_warnings', []).append(message)
                raise ValueError(message + '：原文保护区发生变化，已阻止发布译文 PDF')
        report['protected_regions_checked'] += 1
