"""Tests for post-vision layout absorb and composer overlap resolution."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import fitz

from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock
from app.services.layout_absorb import apply_semantic_absorbs
from app.services.translation_validation import validate_page
from app.services.pdf_composer import (
    PDFComposerService,
    _shrink_prepared_pair,
    _significant_overlap,
    _OVERLAP_RATIO_PREPARED,
)


class LayoutAbsorbTests(unittest.TestCase):
    def test_promotes_longer_vision_text_and_marks_absorb(self):
        # Classic √ split: leading prose ends with orphan radical; continuation starts with Id.
        blocks = [
            LayoutBlock(
                source_id="a", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=50, y0=100, x1=280, y1=160),
                text="Since gm ∝ √",
                translate=True,
            ),
            LayoutBlock(
                source_id="b", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=50, y0=160, x1=280, y1=220),
                text="Id, the power is reduced to 1/4.",
                translate=True,
            ),
        ]
        short = "由于 gm ∝ √"
        long = "由于 gₘ ∝ √I_d，功耗降至原来的 1/4。"
        results = [
            TranslatedBlock(
                source_id="a", page=1, type=BlockType.PARAGRAPH,
                source_text=blocks[0].text, translated_text=short, translate=True,
                qa={"vision": True},
            ),
            TranslatedBlock(
                source_id="b", page=1, type=BlockType.PARAGRAPH,
                source_text=blocks[1].text, translated_text=long, translate=True,
                qa={"vision": True},
            ),
        ]
        out = apply_semantic_absorbs(blocks, results)
        out = validate_page(blocks, out, 'zh')
        by_id = {tb.source_id: tb for tb in out}
        self.assertIn('1/4', by_id['a'].source_text)
        self.assertEqual(by_id['b'].qa['translation_status'], 'merged')
        self.assertEqual(by_id["a"].translated_text, long)
        self.assertTrue(by_id["b"].translated_text.startswith("[MERGED_INTO:a]"))
        self.assertEqual(by_id["a"].qa.get("promoted_from"), "b")


class ComposerOverlapTests(unittest.TestCase):
    def test_shrink_prepared_pair_separates_vertical_overlap(self):
        a = fitz.Rect(50, 100, 200, 180)
        b = fitz.Rect(50, 150, 200, 230)
        self.assertTrue(_significant_overlap(a, b, _OVERLAP_RATIO_PREPARED))
        shrunk = _shrink_prepared_pair(a, b)
        self.assertIsNotNone(shrunk)
        na, nb = shrunk
        self.assertFalse(_significant_overlap(na, nb, _OVERLAP_RATIO_PREPARED))
        self.assertLess(na.y1, nb.y0)

    def test_keeps_longer_translation_when_boxes_overlap(self):
        """Smaller bbox with longer Chinese must not be discarded for area."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=500)
                page.insert_text((50, 120), "Since gm ∝")
                page.insert_text((50, 180), "Id, power drops.")
                doc.save(source)
            blocks = [
                LayoutBlock(
                    source_id="small", page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=50, y0=100, x1=220, y1=150),
                    text="Since gm ∝",
                    translate=True,
                    meta={"font_size_hint": 10},
                ),
                LayoutBlock(
                    source_id="large", page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=50, y0=130, x1=350, y1=220),
                    text="Id, power drops.",
                    translate=True,
                    meta={"font_size_hint": 10},
                ),
            ]
            long_zh = "由于gₘ∝√I_d，若带宽减半则功耗降至四分之一，Rd可加倍。"
            short_zh = "功耗下降。"
            translated = [
                TranslatedBlock(
                    source_id="small", page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[0].text, translated_text=long_zh, translate=True,
                ),
                TranslatedBlock(
                    source_id="large", page=1, type=BlockType.PARAGRAPH,
                    source_text=blocks[1].text, translated_text=short_zh, translate=True,
                ),
            ]
            report = {}
            output = root / "out.pdf"
            PDFComposerService().compose(source, output, blocks, translated, report=report)
            # After absorb-less compose, overlap resolver should keep the longer text.
            with fitz.open(output) as doc:
                text = doc[0].get_text().replace(" ", "").replace("\n", "")
            retained_ids = {e["source_id"] for e in report.get("retained_blocks", [])}
            # Longer translation must appear; if one is retained it must be the short one.
            if "small" in retained_ids:
                self.fail("完整长译文所在块不应因面积较小被保留原文")
            self.assertIn("功耗", text)


if __name__ == "__main__":
    unittest.main()
