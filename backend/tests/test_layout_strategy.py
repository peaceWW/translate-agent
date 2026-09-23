"""Tests for strategy whitelist + resolve / terms formatting."""
import tempfile
import unittest
from pathlib import Path

import fitz

from app.models.schemas import BBox, BlockType, LayoutBlock, TranslatedBlock
from app.services.layout_strategy import (
    StrategyId,
    annotate_block_heuristic,
    apply_annotation,
    format_terms_html,
    heuristic_strategy,
    is_terms_abbrev_key,
    looks_like_terms_text,
    merge_terms_column_pairs,
    parse_terms_entries,
    plan_from_strategy_id,
    promote_terms_section,
    resolve_compose_plan,
    tag_page_chrome,
    unify_paragraph_font_sizes,
    merge_soft_wrapped_paragraphs,
)
from app.services.pdf_composer import (
    PDFComposerService,
    _filter_decorative_vectors,
    _page_unified_font_sizes,
)
from app.services.pdf_parser import PDFParserService
from app.agents.layout_annotator import _parse_annotations, LayoutAnnotator


class LayoutStrategyTests(unittest.TestCase):
    def test_plan_whitelist(self):
        self.assertTrue(plan_from_strategy_id("toc_table").toc)
        self.assertTrue(plan_from_strategy_id("terms_rows").terms)
        self.assertTrue(plan_from_strategy_id("keep_breaks").keep_breaks)
        self.assertEqual(plan_from_strategy_id("nope").strategy_id, StrategyId.BODY_FLOW.value)

    def test_terms_abbrev_key_helper(self):
        self.assertTrue(is_terms_abbrev_key("AB"))
        self.assertTrue(is_terms_abbrev_key("RMB"))
        self.assertTrue(is_terms_abbrev_key("QoR"))
        self.assertFalse(is_terms_abbrev_key("Annotation Browser"))
        self.assertFalse(is_terms_abbrev_key("a"))

    def test_filter_decorative_horizontal_rule(self):
        page = fitz.Rect(0, 0, 400, 600)
        rule = fitz.Rect(20, 50, 380, 56)
        box = fitz.Rect(100, 200, 250, 320)
        kept = _filter_decorative_vectors([rule, box], page)
        self.assertEqual(kept, [box])

    def test_protect_formula_skips_terms_abbrev(self):
        blocks = [
            LayoutBlock(
                source_id="ab", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=40, y0=40, x1=70, y1=60), text="AB", translate=True,
            ),
            LayoutBlock(
                source_id="eq", page=1, type=BlockType.FORMULA,
                bbox=BBox(x0=40, y0=80, x1=200, y1=120),
                text="E = mc2", translate=False, protected=True,
            ),
        ]
        PDFParserService._protect_formula_fragments(blocks)
        self.assertTrue(blocks[0].translate)
        self.assertEqual(blocks[0].type, BlockType.PARAGRAPH)

    def test_page_unified_font_sizes_toc(self):
        blocks = [
            LayoutBlock(
                source_id="t1", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=0, y0=0, x1=100, y1=20),
                text="Purpose................................ 4",
                meta={
                    "font_size_hint": 14, "toc": True, "strategy_id": "toc_table",
                    "layout_source": "heuristic",
                },
            ),
            LayoutBlock(
                source_id="t2", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=0, y0=30, x1=100, y1=50),
                text="Audience .............................. 4",
                meta={
                    "font_size_hint": 9, "toc": True, "strategy_id": "toc_table",
                    "layout_source": "heuristic",
                },
            ),
        ]
        translated = {
            "t1": TranslatedBlock(
                source_id="t1", page=1, type=BlockType.PARAGRAPH,
                source_text=blocks[0].text, translated_text="目的................................ 4",
                translate=True,
            ),
            "t2": TranslatedBlock(
                source_id="t2", page=1, type=BlockType.PARAGRAPH,
                source_text=blocks[1].text, translated_text="受众 .............................. 4",
                translate=True,
            ),
        }
        unified = _page_unified_font_sizes(blocks, translated)
        self.assertEqual(unified["toc"], 11.5)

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

    def test_terms_pair_not_keep_breaks(self):
        """RCM + definition must be terms_rows, never cover keep_breaks."""
        text = "RCM\nRouting Constraint Manager"
        block = LayoutBlock(
            source_id="t", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=100, x1=327, y1=140),
            text=text,
            meta={"strategy_id": "keep_breaks", "layout_source": "heuristic"},
        )
        plan = resolve_compose_plan(block, text=text, source_text=text)
        self.assertEqual(plan.strategy_id, StrategyId.TERMS_ROWS.value)
        self.assertTrue(plan.terms)
        entries = parse_terms_entries(text)
        self.assertEqual(entries, [("RCM", "Routing Constraint Manager")])
        html, _ = format_terms_html(text)
        self.assertIn("terms-table", html)
        self.assertIn("RCM", html)
        self.assertIn("Routing Constraint Manager", html)

    def test_single_line_terms_pair(self):
        text = "RCM Routing Constraint Manager"
        self.assertTrue(looks_like_terms_text(text))
        self.assertEqual(
            parse_terms_entries(text),
            [("RCM", "Routing Constraint Manager")],
        )
        # Must not split Title-Case words into fake abbrevs.
        self.assertEqual(len(parse_terms_entries(text)), 1)

    def test_promote_terms_section(self):
        blocks = [
            LayoutBlock(
                source_id="h", page=1, type=BlockType.TITLE,
                bbox=BBox(x0=72, y0=40, x1=200, y1=60), text="Terms", translate=True,
            ),
            LayoutBlock(
                source_id="k", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=72, y0=80, x1=100, y1=100), text="AB", translate=True,
            ),
            LayoutBlock(
                source_id="v", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=120, y0=80, x1=320, y1=100),
                text="Annotation Browser", translate=True,
            ),
            LayoutBlock(
                source_id="p", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=72, y0=200, x1=400, y1=280),
                text="RCM\nRouting Constraint Manager", translate=True,
            ),
        ]
        for b in blocks:
            annotate_block_heuristic(b)
        n = promote_terms_section(blocks)
        self.assertGreaterEqual(n, 2)
        merged = merge_terms_column_pairs(blocks)
        self.assertGreaterEqual(merged, 1)
        ab = next(b for b in blocks if b.source_id == "k")
        self.assertEqual(ab.meta.get("strategy_id"), StrategyId.TERMS_ROWS.value)
        self.assertIn("Annotation Browser", ab.text)
        self.assertFalse(next(b for b in blocks if b.source_id == "v").translate)
        self.assertEqual(blocks[3].meta.get("strategy_id"), StrategyId.TERMS_ROWS.value)

    def test_merge_terms_aligns_columns(self):
        blocks = [
            LayoutBlock(
                source_id="h", page=1, type=BlockType.SECTION,
                bbox=BBox(x0=72, y0=40, x1=120, y1=58), text="Terms", translate=True,
            ),
            LayoutBlock(
                source_id="ab", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=72, y0=80, x1=95, y1=96), text="AB", translate=True,
                meta={"font_size_hint": 10, "line_rects": [[72, 80, 95, 96]]},
            ),
            LayoutBlock(
                source_id="ab_d", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=160, y0=80, x1=300, y1=96),
                text="Annotation Browser", translate=True,
                meta={"font_size_hint": 10, "line_rects": [[160, 80, 300, 96]]},
            ),
            LayoutBlock(
                source_id="rcm", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=72, y0=110, x1=100, y1=126), text="RCM", translate=True,
                meta={"font_size_hint": 10, "line_rects": [[72, 110, 100, 126]]},
            ),
            LayoutBlock(
                source_id="rcm_d", page=1, type=BlockType.PARAGRAPH,
                bbox=BBox(x0=160, y0=110, x1=340, y1=126),
                text="Routing Constraint Manager", translate=True,
                meta={"font_size_hint": 10, "line_rects": [[160, 110, 340, 126]]},
            ),
        ]
        merge_terms_column_pairs(blocks)
        rows = [b for b in blocks if b.translate and b.meta.get("strategy_id") == "terms_rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].bbox.x0, rows[1].bbox.x0)
        self.assertEqual(rows[0].bbox.x1, rows[1].bbox.x1)
        html, _ = format_terms_html(rows[0].text)
        self.assertIn("terms-table", html)
        self.assertIn("terms-key", html)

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

    def test_running_header_is_not_a_term(self):
        text = "APR- Chip Assembly Routing for Mature Nodes: RAK"
        block = LayoutBlock(
            source_id="hdr", page=2, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=28, x1=520, y1=48),
            text=text, translate=True,
            meta={"page_height": 792, "font_size_hint": 10, "page_width": 612},
        )
        apply_annotation(
            block,
            layout_role="terms",
            strategy_id="terms_rows",
            confidence=0.92,
            layout_source="llm",
        )
        tag_page_chrome([block])
        self.assertEqual(block.meta.get("chrome"), "header")
        plan = resolve_compose_plan(block, text=text, source_text=text)
        self.assertEqual(plan.strategy_id, StrategyId.HEADING.value)
        self.assertFalse(plan.terms)
        LayoutAnnotator().annotate_page_heuristic([block])
        self.assertEqual(block.meta.get("strategy_id"), StrategyId.HEADING.value)
        self.assertNotIn("terms", block.meta)
        self.assertTrue(block.meta.get("font_locked"))

    def test_cover_title_is_not_chrome(self):
        block = LayoutBlock(
            source_id="title", page=1, type=BlockType.TITLE,
            bbox=BBox(x0=72, y0=40, x1=520, y1=80),
            text="Virtuoso APR- Chip Assembly Routing for Mature Nodes: RAK",
            translate=True,
            meta={"page_height": 792, "font_size_hint": 18},
        )
        tag_page_chrome([block])
        self.assertNotIn("chrome", block.meta)

    def test_split_paragraph_shares_smaller_font(self):
        first = LayoutBlock(
            source_id="b_1_4p1_aaaaaa", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=200, x1=500, y1=220),
            text="To locate the violations, go to the Annotation Browser.",
            translate=True,
            meta={"font_size_hint": 9.0, "page_height": 792},
        )
        second = LayoutBlock(
            source_id="b_1_4p2_bbbbbb", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=224, x1=500, y1=248),
            text="Make sure to turn on the auto-zoom and click any violation.",
            translate=True,
            meta={"font_size_hint": 14.0, "page_height": 792},
        )
        n = unify_paragraph_font_sizes([first, second])
        self.assertEqual(n, 2)
        self.assertEqual(first.meta.get("font_size_hint"), 9.0)
        self.assertEqual(second.meta.get("font_size_hint"), 9.0)
        self.assertTrue(first.meta.get("font_locked"))
        self.assertTrue(second.meta.get("font_locked"))

    def test_soft_wrap_merges_before_translate(self):
        first = LayoutBlock(
            source_id="b1", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=200, x1=500, y1=214),
            text="To locate the violations, go to the Annotation Browser. Make sure to turn",
            translate=True,
            meta={"font_size_hint": 9, "page_height": 792, "strategy_id": "body_flow"},
        )
        second = LayoutBlock(
            source_id="b2", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=216, x1=500, y1=232),
            text="on the auto-zoom [[ICON:0]] and click on any of the violations to review:",
            translate=True,
            meta={
                "font_size_hint": 14, "page_height": 792, "strategy_id": "body_flow",
                "inline_icons": [{"id": 0, "image_path": "x.png", "width": 12, "height": 12}],
            },
        )
        n = merge_soft_wrapped_paragraphs([first, second])
        self.assertEqual(n, 1)
        self.assertIn("auto-zoom", first.text)
        self.assertIn("[[ICON:0]]", first.text)
        self.assertFalse(second.translate)
        self.assertEqual(second.meta.get("merge_into"), "b1")
        self.assertEqual(first.meta.get("font_size_hint"), 9.0)
        finished = LayoutBlock(
            source_id="b3", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=250, x1=500, y1=266),
            text="This sentence already ended.",
            translate=True,
            meta={"strategy_id": "body_flow", "page_height": 792},
        )
        nxt = LayoutBlock(
            source_id="b4", page=1, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=268, x1=500, y1=284),
            text="Next paragraph starts here.",
            translate=True,
            meta={"strategy_id": "body_flow", "page_height": 792},
        )
        self.assertEqual(merge_soft_wrapped_paragraphs([finished, nxt]), 0)

    def test_header_stays_one_line_and_body_preserves_source_size(self):
        header = "Virtuoso APR- Chip Assembly Routing for Mature Nodes: RAK"
        body_src = "To locate the violations, go to the Annotation Browser."
        body_zh = "要定位违规项，请前往注释浏览器。"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "source.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=612, height=792)
                page.insert_textbox(
                    fitz.Rect(36, 28, 576, 48), header,
                    fontsize=11, fontname="helv", align=fitz.TEXT_ALIGN_CENTER,
                )
                page.insert_textbox(
                    fitz.Rect(72, 120, 540, 160), body_src,
                    fontsize=12, fontname="helv", align=fitz.TEXT_ALIGN_LEFT,
                )
                doc.save(path)
            blocks = [
                LayoutBlock(
                    source_id="hdr", page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=30, x1=540, y1=46),
                    text=header, translate=True,
                    meta={
                        "page_height": 792, "page_width": 612, "font_size_hint": 11,
                        "align": "center", "chrome": "header",
                        "strategy_id": "heading", "layout_role": "title",
                        "layout_confidence": 0.95, "layout_source": "heuristic",
                        "font_locked": True,
                    },
                ),
                LayoutBlock(
                    source_id="body", page=1, type=BlockType.PARAGRAPH,
                    bbox=BBox(x0=72, y0=108, x1=540, y1=150),
                    text=body_src, translate=True,
                    meta={
                        "page_height": 792, "font_size_hint": 12, "align": "left",
                        "strategy_id": "body_flow", "layout_role": "paragraph",
                        "layout_confidence": 0.9, "layout_source": "heuristic",
                    },
                ),
            ]
            result = [
                TranslatedBlock(
                    source_id="hdr", page=1, type=BlockType.PARAGRAPH,
                    source_text=header, translated_text="Virtuoso APR- 成熟节点芯片组装布线：RAK", translate=True,
                ),
                TranslatedBlock(
                    source_id="body", page=1, type=BlockType.PARAGRAPH,
                    source_text=body_src, translated_text=body_zh, translate=True,
                ),
            ]
            report = {}
            PDFComposerService().compose(path, root / "out.pdf", blocks, result, report=report)
            decisions = {d["source_id"]: d for d in report["layout_decisions"]}
            self.assertEqual(decisions["body"]["font_size_src"], 12.0)
            self.assertEqual(decisions["hdr"]["align"], "center")
            self.assertNotIn("保留原文", decisions["hdr"]["result"])
            with fitz.open(root / "out.pdf") as doc:
                lines = [
                    ln.strip() for ln in doc[0].get_text().splitlines() if ln.strip()
                ]
            self.assertTrue(any("Virtuoso" in ln and "RAK" in ln for ln in lines), lines)
            self.assertFalse(any(ln == "RAK" for ln in lines), lines)

    def test_bound_style_is_not_reclassified_as_terms(self):
        text = "APR- Chip Assembly Routing for Mature Nodes: RAK"
        block = LayoutBlock(
            source_id="hdr", page=2, type=BlockType.HEADER,
            bbox=BBox(x0=72, y0=28, x1=540, y1=46),
            text=text, translate=False,
            meta={"page_height": 792, "font_size_hint": 11, "align": "center"},
        )
        body = LayoutBlock(
            source_id="p", page=2, type=BlockType.PARAGRAPH,
            bbox=BBox(x0=72, y0=120, x1=540, y1=180),
            text="This paragraph explains the routing flow in detail.",
            translate=True,
            meta={"page_height": 792, "font_size_hint": 12, "strategy_id": "body_flow"},
        )
        LayoutAnnotator().annotate_page_heuristic([block, body])
        self.assertTrue(block.translate)
        self.assertEqual(block.meta.get("style_code"), "header")
        self.assertTrue(block.meta["style"]["locked"])
        self.assertTrue(block.meta["style"]["single_line"])
        self.assertEqual(body.meta.get("style_code"), "body")
        self.assertEqual(body.meta["style"]["font_size"], 12.0)
        plan = resolve_compose_plan(block, text="APR- 成熟节点的芯片组装布线", source_text=text)
        self.assertEqual(plan.strategy_id, StrategyId.HEADING.value)
        self.assertFalse(plan.terms)
        html, _ = format_terms_html("术语\nAB\nAnnotation Browser")
        self.assertNotIn(">术语<", html)
        self.assertIn("AB", html)


if __name__ == "__main__":
    unittest.main()
