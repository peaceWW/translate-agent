"""Tests for global Microsoft YaHei compose fonts."""
import tempfile
import unittest
from pathlib import Path

import fitz

from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock
from app.services.pdf_composer import PDFComposerService
from app.services.pdf_fonts import (
    CJK_FONT_FAMILY,
    base_text_css,
    cjk_font_face_css,
    merge_archives,
    resolve_cjk_font_files,
)


class PdfFontsTests(unittest.TestCase):
    def test_resolve_yahei_faces(self):
        regular, bold = resolve_cjk_font_files()
        self.assertTrue(regular.exists())
        self.assertGreater(regular.stat().st_size, 100_000)
        self.assertIn("@font-face", cjk_font_face_css())
        css = base_text_css(12, line_height=1.15, bold=False, align="left")
        self.assertIn(CJK_FONT_FAMILY, css)
        self.assertNotIn("font-family:serif", css)

    def test_merge_keeps_formula_svg(self):
        formula = fitz.Archive()
        formula.add(b"<svg xmlns='http://www.w3.org/2000/svg'/>", "formula-0.svg")
        merged = merge_archives(formula)
        self.assertTrue(merged.has_entry("yahei-regular.ttf"))
        self.assertTrue(merged.has_entry("formula-0.svg"))

    def test_compose_uses_yahei_not_generic_serif(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=300)
                page.insert_textbox(fitz.Rect(40, 60, 360, 160), "Hello routing flow.", fontsize=12)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id="p", page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=60, x1=360, y1=160),
                    text="Hello routing flow.",
                    meta={"font_size_hint": 12, "align": "left"},
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id="p", page=1, type=BlockType.PARAGRAPH,
                    source_text="Hello routing flow.",
                    translated_text="你好，这是布线流程说明。",
                    translate=True,
                ),
            ]
            report = {}
            out = root / "out.pdf"
            PDFComposerService().compose(path, out, blocks, result, report=report)
            self.assertEqual(report.get("retained_blocks"), [])
            with fitz.open(out) as doc:
                text = doc[0].get_text()
                self.assertIn("布线", text)
                fonts = doc.get_page_fonts(0)
                font_blob = " ".join(str(f) for f in fonts).lower()
                # Embedded face should be our YaHei materialization / CJK family, not a random serif scramble.
                self.assertTrue(
                    any(k in font_blob for k in ("yahei", "microsoft", "msyh", "translatecjk", "hei", "noto sans cjk sc")),
                    fonts,
                )


if __name__ == "__main__":
    unittest.main()
