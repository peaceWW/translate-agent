import copy
import tempfile
import unittest
from pathlib import Path

import fitz

from app.agents.layout_annotator import LayoutAnnotator
from app.models.schemas import BBox, BlockType, LayoutBlock
from app.services.pdf_parser import PDFParserService
from app.services.pdf_regions import RegionRules, segment_text_blocks, regions_allow_merge
from app.services.semantic_builder import build_semantic_units


def line(text, x=40, y=100, right=240, size=10, bold=False, direction=(1, 0)):
    bbox = [x, y, right, y+size]
    return {'bbox': bbox, 'dir': direction, 'spans': [
        {'text': text, 'bbox': bbox, 'size': size, 'font': 'Bold' if bold else 'Regular',
         'flags': 16 if bold else 0, 'color': 0, 'origin': (x, y+size)}]}


def raw(*lines):
    return {'type': 0, 'lines': list(lines)}


def texts(regions):
    return ['\n'.join(''.join(s['text'] for s in l['spans']) for l in r['lines']) for r in regions]


class RegionTests(unittest.TestCase):
    def test_inline_fragments_join_without_mutating_source_spans(self):
        blocks = [raw(line('This is a', right=90)), raw(line('single sentence.', x=95))]
        original = copy.deepcopy(blocks)
        result = segment_text_blocks(blocks)
        self.assertEqual(texts(result), ['This is a single sentence.'])
        self.assertEqual(result[0]['region_source_lines'], [[0, 0], [1, 0]])
        self.assertEqual(blocks, original)

    def test_gap_threshold_is_relative_and_configurable(self):
        blocks = [raw(line('This is a', right=90)), raw(line('single sentence.', x=101))]
        self.assertEqual(len(segment_text_blocks(blocks)), 2)
        self.assertEqual(len(segment_text_blocks(blocks, rules=RegionRules(max_inline_gap=1.2))), 1)

    def test_smaller_bullet_is_attached_even_when_its_top_is_lower(self):
        blocks = [raw(line('\uf06e', x=40, right=47, y=105, size=7)),
                  raw(line('First list entry', x=55, right=230, y=100, size=16, bold=True))]
        result = segment_text_blocks(blocks)
        self.assertEqual(texts(result), ['\uf06e First list entry'])
        self.assertEqual(result[0]['region_kind'], 'list_item')

    def test_touching_word_fragments_do_not_gain_a_space(self):
        blocks = [raw(line('circ', right=60)), raw(line('uit', x=60, right=73))]
        self.assertEqual(texts(segment_text_blocks(blocks)), ['circuit'])

    def test_merge_does_not_jump_over_an_intervening_heading(self):
        blocks = [raw(line('This paragraph ends here', y=100),
                      line('new paragraph content', y=123)),
                  raw(line('Heading', y=111, bold=True))]
        result = segment_text_blocks(blocks)
        self.assertEqual(len(result), 3)
        self.assertFalse(any('here\nnew' in t for t in texts(result)))

    def test_fragments_at_different_baselines_stay_separate(self):
        blocks = [raw(line('This is a', right=90)), raw(line('different row', x=95, y=107))]
        self.assertEqual(len(segment_text_blocks(blocks)), 2)

    def test_wrapped_prose_across_native_blocks_is_one_region(self):
        blocks = [raw(line('The circuit operates with')), raw(line('a stable input voltage.', y=112))]
        self.assertEqual(len(segment_text_blocks(blocks)), 1)

    def test_title_and_list_boundaries_inside_one_native_block(self):
        blocks = [raw(line('Device information', size=16, bold=True),
                      line('The circuit operates with', y=118),
                      line('a stable input voltage.', y=130),
                      line('1. First device type', y=142),
                      line('2. Second device type', y=154))]
        result = segment_text_blocks(blocks)
        self.assertEqual(len(result), 4)
        self.assertEqual(result[1]['region_boundary_before'], 'style')
        self.assertEqual(result[2]['region_kind'], 'list_item')
        self.assertEqual(result[3]['region_boundary_before'], 'list')

    def test_large_gap_and_blank_are_hard_boundaries(self):
        for second, reason in [(line('a new paragraph begins.', y=122), 'gap'),
                               (line('a new paragraph begins.', y=114), 'blank')]:
            middle = [line(' ', y=111)] if reason == 'blank' else []
            result = segment_text_blocks([raw(line('The circuit operates with'), *middle, second)])
            self.assertEqual(len(result), 2)
            self.assertEqual(result[1]['region_boundary_before'], reason)

    def test_horizontal_and_vertical_obstacles_prevent_merge(self):
        cases = [([raw(line('The circuit operates with'), line('a stable voltage.', y=115))],
                  [[35,112,250,113]]),
                 ([raw(line('Left cell', right=100)), raw(line('Right cell', x=108))],
                  [[103,90,104,130]])]
        for blocks, obstacles in cases:
            self.assertEqual(len(segment_text_blocks(blocks, obstacles=obstacles)), 2)

    def test_columns_and_repeated_table_gutters_are_not_joined(self):
        blocks = [raw(line('left column line', x=40, right=110, y=y)) for y in (100,114,128)]
        blocks += [raw(line('right column line', x=118, right=200, y=y)) for y in (100,114,128)]
        result = segment_text_blocks(blocks)
        self.assertEqual(len(result), 2)
        self.assertTrue(all(not ('left' in t and 'right' in t) for t in texts(result)))

    def test_rotated_objects_are_not_body_regions(self):
        blocks = [raw(line('watermark', direction=(.707, .707)), line('normal prose'))]
        result = segment_text_blocks(blocks)
        self.assertEqual(len(result), 2)
        self.assertEqual(sum(r['region_kind']=='rotated_text' for r in result), 1)

    def test_every_nonempty_line_has_one_owner(self):
        blocks = [raw(line('Header', bold=True, size=16), line('First body line', y=120),
                      line('next body line', y=132), line('• Item', y=146)),
                  raw(line('side note', x=300, right=360, y=120)),
                  raw(line('watermark', direction=(0, 1)))]
        refs = [tuple(ref) for r in segment_text_blocks(blocks) for ref in r['region_source_lines']]
        self.assertCountEqual(refs, [(0,0),(0,1),(0,2),(0,3),(1,0),(2,0)])

    def test_legacy_mode_returns_original_blocks(self):
        blocks = [raw(line('Heading', size=18), line('Body text', y=120))]
        self.assertIs(segment_text_blocks(blocks, rules=RegionRules(enabled=False)), blocks)

    def test_invalid_thresholds_fail_explicitly(self):
        for kwargs in ({'min_line_overlap': 0}, {'min_font_ratio': 1.1},
                       {'max_inline_gap': -1}, {'max_wrap_gap': float('nan')}):
            with self.assertRaises(ValueError):
                RegionRules(**kwargs)

    def test_layout_and_semantic_passes_respect_separator(self):
        a = LayoutBlock(source_id='a', page=1, type=BlockType.PARAGRAPH,
                        bbox=BBox(x0=40,y0=100,x1=240,y1=110), text='The circuit operates with',
                        meta={'region_id':'a', 'strategy_id':'body_flow'})
        b = LayoutBlock(source_id='b', page=1, type=BlockType.PARAGRAPH,
                        bbox=BBox(x0=40,y0=115,x1=240,y1=125), text='a new independent paragraph.',
                        meta={'region_id':'b', 'region_boundary_before':'separator', 'strategy_id':'body_flow'})
        self.assertFalse(regions_allow_merge(a,b))
        LayoutAnnotator().annotate_page_heuristic([a,b])
        self.assertFalse(b.meta.get('merge_into'))
        self.assertEqual(len(build_semantic_units([a,b])), 2)

    def test_parser_protects_rotated_text_and_keeps_real_separator(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root/'source.pdf'
            with fitz.open() as doc:
                p=doc.new_page(width=400,height=500)
                p.insert_text((40,150), 'The circuit operates with', fontsize=10)
                p.draw_line((35,154),(250,154),color=(0,0,0))
                p.insert_text((40,164), 'a separate paragraph.', fontsize=10)
                p.insert_text((380,300), 'Rotated watermark', fontsize=10, rotate=90)
                doc.save(source)
            blocks=PDFParserService().parse(source, root/'assets', pages=[1])
            a=next(b for b in blocks if b.text.startswith('The circuit'))
            b=next(b for b in blocks if b.text.startswith('a separate'))
            rotated=next(b for b in blocks if 'Rotated' in b.text)
            self.assertEqual(b.meta['region_boundary_before'], 'separator')
            self.assertFalse(regions_allow_merge(a,b))
            LayoutAnnotator().annotate_page_heuristic(blocks)
            self.assertFalse(rotated.translate)
            self.assertTrue(rotated.protected)
            self.assertFalse(b.meta.get('merge_into'))
            # An empty extraction is a no-op; translation requests reject it separately.
            self.assertEqual(PDFParserService().parse(source, root/'assets', pages=[]), [])
            for invalid in ([0], [2], [True]):
                with self.assertRaises(ValueError):
                    PDFParserService().parse(source, root/'assets', pages=invalid)


if __name__ == '__main__':
    unittest.main()
