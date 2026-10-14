"""Local region inspector. No translation, model calls, or source PDF changes."""
from __future__ import annotations

import argparse
import base64
from dataclasses import asdict
from html import escape
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz
from app.services.pdf_parser import PDFParserService
from app.services.pdf_regions import REGION_VERSION, RegionRules


def main():
    parser = argparse.ArgumentParser(description='划分 PDF 区域和段落，输出 JSON 与可视化报告（纯本地）')
    parser.add_argument('pdf', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--pages', type=int, nargs='+', help='只分析指定页码，从 1 开始')
    parser.add_argument('--legacy', action='store_true', help='使用原有分块方式，用于对照')
    parser.add_argument('--line-overlap', type=float, default=.4)
    parser.add_argument('--inline-gap', type=float, default=1.)
    args = parser.parse_args()
    rules = RegionRules(enabled=not args.legacy, min_line_overlap=args.line_overlap,
                        max_inline_gap=args.inline_gap)
    args.output.mkdir(parents=True, exist_ok=True)
    blocks = PDFParserService(rules).parse(args.pdf, args.output/'assets', pages=args.pages)
    payload = {'version': REGION_VERSION if rules.enabled else 'legacy', 'source': str(args.pdf.resolve()),
               'rules': asdict(rules), 'blocks': [b.model_dump(mode='json') for b in blocks]}
    (args.output/'regions.json').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf8')
    sections = []
    with fitz.open(args.pdf) as doc:
        for number in sorted(set(args.pages or range(1, len(doc)+1))):
            page = doc[number-1]
            image = base64.b64encode(page.get_pixmap(matrix=fitz.Matrix(1.5,1.5)).tobytes('png')).decode()
            boxes, rows = [], []
            for i, b in enumerate((b for b in blocks if b.page == number), 1):
                color = '#2176c1' if b.translate else '#8f6a42'
                r = b.bbox
                reason = b.meta.get('paragraph_break_before') or b.meta.get('region_boundary_before', '')
                label = f'{i} · {b.type.value} · {reason} · {b.text[:150]}'
                boxes.append(f'<rect x="{r.x0}" y="{r.y0}" width="{max(0,r.x1-r.x0)}" '
                             f'height="{max(0,r.y1-r.y0)}" fill="none" stroke="{color}" '
                             f'stroke-width=".7" stroke-dasharray="3 2"><title>{escape(label)}</title></rect>'
                             f'<text x="{r.x0}" y="{r.y0-1}" fill="{color}" font-size="7">{i}</text>')
                rows.append(f'<tr><td>{i}</td><td>{escape(b.type.value)}</td><td>{escape(reason)}</td>'
                            f'<td>{"待翻译" if b.translate else "保留原对象"}</td><td>{escape(b.text)}</td></tr>')
            sections.append(f'<section><h2>第 {number} 页</h2><div class="page">'
                            f'<img src="data:image/png;base64,{image}">'
                            f'<svg viewBox="0 0 {page.rect.width} {page.rect.height}">{"".join(boxes)}</svg></div>'
                            f'<table><tr><th>编号</th><th>类型</th><th>边界原因</th><th>处理</th><th>内容</th></tr>{"".join(rows)}</table></section>')
    title = '原有分块' if args.legacy else '几何区域与段落识别'
    html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>'+title+'''</title>
<style>body{font:15px/1.6 system-ui;margin:30px auto;max-width:1200px;padding:0 24px;color:#253548}
.page{position:relative}.page img{width:100%;display:block}.page svg{position:absolute;inset:0;width:100%;height:100%}
table{border-collapse:collapse;width:100%;margin:20px 0}td,th{border:1px solid #ddd;padding:8px;text-align:left}td:last-child{white-space:pre-wrap}
</style><h1>'''+title+'</h1><p>蓝框：待翻译文字；棕框：保留对象。悬停框线可查看信息。框线仅用于本报告，原 PDF 未修改。</p><p>边界原因：style 样式变化；list 新列表项；separator 分隔对象；column 横向位置变化；gap 行距；indent 首行缩进；blank 空行；rotation 旋转文字；source_block 原始块边界。</p>'+''.join(sections)+'</html>'
    (args.output/'regions.html').write_text(html, encoding='utf8')
    print(json.dumps({'blocks': len(blocks), 'report': str((args.output/'regions.html').resolve())}, ensure_ascii=False))


if __name__ == '__main__':
    main()
