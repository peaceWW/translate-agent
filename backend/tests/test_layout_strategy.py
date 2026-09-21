"""Tests for strategy whitelist + resolve / terms formatting."""
import tempfile
import unittest
from pathlib import Path

import fitz

from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock
from app.services.layout_strategy import (
    StrategyId,
    apply_annotation,
    format_terms_html,
    heuristic_strategy,
    parse_terms_entries,
    plan_from_strategy_id,
    resolve_compose_plan,
)
from app.services.pdf_composer import PDFComposerService
from app.agents.layout_annotator import _parse_annotations, LayoutAnnotator


class LayoutStrategyTests(unittest.TestCase):
    def test_plan_whitelist(self):
        self.assertTrue(plan_from_strategy_id("toc_table").toc)
        self.assertTrue(plan_from_strategy_id("terms_rows").terms)
        self.assertTrue(plan_from_strategy_id("keep_breaks").keep_breaks)
        self.assertEqual(plan_from_strategy_id("nope").strategy_id, StrategyId.BODY_FLOW.value)

    def test_resolve_prefers_meta_strategy(self):
        block = LayoutBlock(
            source_id="t1", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=0, y0=0, x1=100, y1=40),
            text="AB\nAnnotation Browser\nRMB\nRight Mouse Button",
        )
        apply_annotation(
            block,
            layout_role="terms",
            strategy_id="terms_rows",
            confidence=0.9,
            layout_source="llm",
        )
        plan = resolve_compose_plan(block)
        self.assertEqual(plan.strategy_id, StrategyId.TERMS_ROWS.value)
        self.assertTrue(plan.terms)

    def test_resolve_falls_back_when_confidence_low(self):
        block = LayoutBlock(
            source_id="p1", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=0, y0=0, x1=400, y1=80),
            text="This is a normal paragraph about routing flows.",
            meta={
                "strategy_id": "terms_rows",
                "layout_role": "terms",
                "layout_confidence": 0.1,
                "layout_source": "llm",
            },
        )
        # Low confidence LLM label must not force terms on body prose.
        plan = resolve_compose_plan(block)
        self.assertEqual(plan.strategy_id, StrategyId.BODY_FLOW.value)

    def test_heuristic_toc(self):
        text = (
            "Purpose................................ 4\n"
            "Audience .............................. 4\n"
            "Terms ................................. 4"
        )
        block = LayoutBlock(
            source_id="toc", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=100, x1=500, y1=200), text=text,
        )
        plan = heuristic_strategy(block)
        self.assertTrue(plan.toc)

    def test_terms_html_only_when_parsed(self):
        flat = "AB 标注浏览器 RMB 右键按钮 RA 布线助手 RCM 约束管理器"
        entries = parse_terms_entries(flat)
        self.assertGreaterEqual(len(entries), 3)
        html, _ = format_terms_html(flat)
        self.assertIn("terms-table", html)
        self.assertIn("标注浏览器", html)

    def test_parse_annotations_json(self):
        raw = '{"annotations":[{"source_id":"a","layout_role":"terms","strategy_id":"terms_rows","confidence":0.88}]}'
        mapping = _parse_annotations(raw)
        self.assertEqual(mapping["a"]["strategy_id"], "terms_rows")

    def test_annotate_page_heuristic_sets_meta(self):
        blocks = [
            LayoutBlock(
                source_id="b1", page=1, type=BlockType.TITLE,
                bbox=BBox(x0=50, y0=50, x1=200, y1=70), text="Overview",
            ),
            LayoutBlock(
                source_id="b2", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=50, y0=90, x1=400, y1=140),
                text="Normal body paragraph about the design flow.",
            ),
        ]
        n = LayoutAnnotator().annotate_page_heuristic(blocks)
        self.assertEqual(n, 2)
        self.assertEqual(blocks[0].meta.get("strategy_id"), StrategyId.HEADING.value)
        self.assertEqual(blocks[1].meta.get("strategy_id"), StrategyId.BODY_FLOW.value)

    def test_compose_uses_terms_strategy_from_meta(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.pdf"
            source = "AB\nAnnotation Browser\nRMB\nRight Mouse Button"
            translated = "AB 标注浏览器 RMB 右键鼠标按钮"
            with fitz.open() as doc:
                page = doc.new_page(width=500, height=400)
                page.insert_textbox(fitz.Rect(72, 80, 450, 300), source, fontsize=11)
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id="terms", page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=80, x1=450, y1=300),
                    text=source,
                    meta={
                        "font_size_hint": 11,
                        "align": "left",
                        "layout_role": "terms",
                        "strategy_id": "terms_rows",
                        "layout_confidence": 0.95,
                        "layout_source": "llm",
                    },
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id="terms", page=1, type=BlockType.PARAGRAPH,
                    source_text=source, translated_text=translated, translate=True,
                ),
            ]
            report = {}
            PDFComposerService().compose(path, root / "out.pdf", blocks, result, report=report)
            decision = next(d for d in report["layout_decisions"] if d["source_id"] == "terms")
            self.assertEqual(decision["element"], "terms")
            self.assertEqual(decision["strategy_id"], "terms_rows")
            self.assertEqual(decision["align"], "left")


if __name__ == "__main__":
    unittest.main()
