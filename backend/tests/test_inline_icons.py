import tempfile
import unittest
from pathlib import Path

import fitz

from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock
from app.services.math_layout import ensure_icon_markers, translated_html
from app.services.pdf_composer import PDFComposerService
from app.services.pdf_parser import PDFParserService, _insert_icon_marker


class InlineIconTests(unittest.TestCase):
    def test_marker_prefers_empty_parens(self):
        line = _insert_icon_marker(
            "turn on the auto-zoom () and click",
            "[[ICON:0]]", 100, 40, 300,
        )
        self.assertIn("([[ICON:0]])", line)

    def test_attach_marks_figure_inside_line(self):
        icon = Path(tempfile.mkdtemp()) / "icon.png"
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8), 0)
        pix.save(str(icon))
        blocks = [
            LayoutBlock(
                source_id="fig", page=1, type=BlockType.FIGURE,
                bbox=BBox(x0=180, y0=70, x1=194, y1=84),
                text="", translate=False, protected=True, image_path=str(icon),
            ),
            LayoutBlock(
                source_id="p", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=40, y0=60, x1=360, y1=90),
                text="turn on the auto-zoom () and click",
                meta={"line_rects": [[40, 60, 360, 90]]},
            ),
        ]
        PDFParserService._attach_inline_icons(blocks)
        self.assertTrue(blocks[0].meta.get("inline_image"))
        self.assertIn("[[ICON:0]]", blocks[1].text)
        self.assertEqual(blocks[1].meta["inline_icons"][0]["image_path"], str(icon))

    def test_ensure_marker_restored_inside_parens(self):
        source = "auto-zoom ([[ICON:0]]) and click"
        translated = "自动缩放（）并点击"
        out = ensure_icon_markers(source, translated)
        self.assertIn("[[ICON:0]]", out)
        self.assertIn("（[[ICON:0]]）", out)

    def test_translated_html_embeds_icon(self):
        with tempfile.TemporaryDirectory() as directory:
            icon = Path(directory) / "icon.png"
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8), 0)
            pix.save(str(icon))
            html, prose, archive = translated_html(
                "开启自动缩放（[[ICON:0]]）并点击",
                11,
                inline_icons=[{
                    "id": 0, "image_path": str(icon), "width": 10, "height": 10,
                }],
            )
            self.assertIn("<img", html)
            self.assertNotIn("[[ICON:", html)
            self.assertNotIn("ICON", prose)
            self.assertGreater(len(archive.entry_list), 0)

    def test_compose_reflows_icon_inside_sentence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            icon = root / "icon.png"
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8), 0)
            pix.save(str(icon))
            source = root / "source.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=420, height=240)
                page.insert_textbox(
                    fitz.Rect(40, 60, 380, 110),
                    "Make sure to turn on the auto-zoom () and click any violation.",
                    fontsize=11,
                )
                page.insert_image(fitz.Rect(210, 72, 224, 86), filename=str(icon))
                doc.save(source)
            blocks = [
                LayoutBlock(
                    source_id="p", page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=40, y0=60, x1=380, y1=110),
                    text="Make sure to turn on the auto-zoom ([[ICON:0]]) and click any violation.",
                    meta={
                        "font_size_hint": 11, "align": "left",
                        "line_rects": [[40, 60, 380, 110]],
                        "inline_icons": [{
                            "id": 0, "image_path": str(icon),
                            "bbox": [210, 72, 224, 86], "width": 14, "height": 14,
                        }],
                    },
                ),
                LayoutBlock(
                    source_id="fig", page=1, type=BlockType.FIGURE,
                    bbox=BBox(x0=210, y0=72, x1=224, y1=86),
                    text="", translate=False, image_path=str(icon),
                    meta={"inline_image": True},
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id="p", page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[0].text,
                    translated_text="请务必开启自动缩放（[[ICON:0]]）并点击任意违规项。",
                    translate=True,
                ),
            ]
            report = {}
            PDFComposerService().compose(source, root / "out.pdf", blocks, result, report=report)
            self.assertEqual(report.get("retained_blocks"), [])
            decision = report["layout_decisions"][0]
            self.assertFalse(str(decision.get("result", "")).startswith("保留原文"))
            with fitz.open(root / "out.pdf") as doc:
                text = doc[0].get_text()
                self.assertIn("自动缩放", text)
                self.assertNotIn("auto-zoom", text)
                self.assertTrue(doc[0].get_images())


if __name__ == "__main__":
    unittest.main()
