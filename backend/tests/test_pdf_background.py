import unittest
import fitz
from app.services.pdf_background import presentation_backgrounds
from app.services.pdf_composer import _check_protected_pixels, _glyph_redaction_rects, PDFComposerService
from app.models.schemas import TranslatedBlock
from app.services.pdf_parser import PDFParserService
from pathlib import Path
import tempfile


class BackgroundTests(unittest.TestCase):
    def page(self):
        doc=fitz.open(); page=doc.new_page(width=300,height=300)
        backdrop=fitz.open(); image=backdrop.new_page(width=300,height=300)
        image.draw_rect((0,0,300,20),fill=(1,0,0),color=None)
        page.insert_image(page.rect,stream=image.get_pixmap().tobytes('png'))
        for y in [60,100,140]: page.insert_text((30,y),'Example text')
        backdrop.close()
        return doc

    def test_white_background_and_scanned_page(self):
        with self.page() as doc:
            backgrounds,art=presentation_backgrounds(doc[0])
            self.assertEqual(backgrounds,[doc[0].rect]); self.assertTrue(art)
            scan=doc[0].get_pixmap().tobytes('png')
        with fitz.open() as doc:
            page=doc.new_page(width=300,height=300); page.insert_image(page.rect,stream=scan)
            self.assertEqual(presentation_backgrounds(page),([],[]))
            # An OCR text layer does not make the scan's printed text a blank backdrop.
            for y in [60,100,140]: page.insert_text((30,y),'Example text')
            self.assertEqual(presentation_backgrounds(page),([],[]))

    def test_background_qa_allows_only_known_text_changes(self):
        with self.page() as source, self.page() as target:
            allowed=fitz.Rect(25,40,180,70)
            target[0].draw_rect(allowed,fill=(1,1,1),color=None)
            report={'protected_regions_checked':0}
            _check_protected_pixels(source[0],target[0],[source[0].rect],report,1,allowed=[allowed])
            target[0].draw_rect((0,0,300,20),fill=(0,1,0),color=None)
            with self.assertRaises(ValueError):
                _check_protected_pixels(source[0],target[0],[source[0].rect],report,1,allowed=[allowed])

    def test_sparse_slide_ignores_rotated_watermarks_and_edge_chrome(self):
        with self.page() as doc:
            page = doc[0]
            for rect in page.search_for('Example text'):
                page.add_redact_annot(rect, fill=False)
            page.apply_redactions(images=0, graphics=0)
            page.insert_text((30, 100), 'One editable body line')
            page.insert_text((30, 18), 'Title over colored frame')
            page.insert_text((290, 260), 'Confidential watermark', rotate=90)
            backgrounds, artwork = presentation_backgrounds(page)
            self.assertEqual(backgrounds, [page.rect])
            self.assertTrue(artwork)

    def test_sparse_scanned_body_is_not_an_editable_background(self):
        with self.page() as source:
            scan = source[0].get_pixmap().tobytes('png')
        with fitz.open() as doc:
            page = doc.new_page(width=300, height=300)
            page.insert_image(page.rect, stream=scan)
            page.insert_text((30, 100), 'Example text')
            self.assertEqual(presentation_backgrounds(page), ([], []))

    def test_password_required_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'locked.pdf'
            with self.page() as doc:
                doc.save(path,encryption=fitz.PDF_ENCRYPT_AES_256,user_pw='open-password',owner_pw='owner-password')
            with self.assertRaisesRegex(ValueError,'打开密码'):
                PDFParserService().page_count(path)

    def test_retained_large_title_survives_adjacent_translation(self):
        """Font boxes overlap although the visible glyphs do not; keep the title."""
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            source=root/'source.pdf'
            with self.page() as doc:
                page=doc[0]
                # Clear the helper's sample text; leave the background image.
                for r in page.search_for('Example text'):
                    page.add_redact_annot(r,fill=False)
                page.apply_redactions(images=0,graphics=0)
                page.insert_text((65,58),'RETAINED TITLE',fontsize=26)
                page.insert_text((30,78),'Introduction:',fontsize=20)
                page.insert_text((30,130),'The first body paragraph remains unchanged.',fontsize=10)
                page.insert_text((30,150),'The second body paragraph remains unchanged.',fontsize=10)
                doc.save(source)
            blocks=PDFParserService().parse(source,root/'assets')
            intro=next(b for b in blocks if b.text.startswith('Introduction'))
            title=next(b for b in blocks if b.text.startswith('RETAINED'))
            self.assertLess(intro.bbox.y0,title.bbox.y1)
            translation=TranslatedBlock(source_id=intro.source_id,page=1,type=intro.type,
                source_text=intro.text,translated_text='简介：',translate=True)
            report={}
            output=root/'translated.pdf'
            PDFComposerService().compose(source,output,blocks,[translation],report=report)
            with fitz.open(output) as doc:
                text=doc[0].get_text()
                self.assertIn('RETAINED TITLE',text)
                self.assertIn('简介',text)
                self.assertNotIn('Introduction',text)
            self.assertFalse(report['pixel_warnings'])
            self.assertTrue(any(r['source_id']==title.source_id for r in report['retained_blocks']))

    def test_glyph_removal_includes_superscripts_and_subscripts(self):
        with fitz.open() as doc:
            page=doc.new_page(width=300,height=300)
            page.insert_text((30,100),'Voltage',fontsize=16)
            page.insert_text((86,92),'2',fontsize=7)
            page.insert_text((95,104),'n',fontsize=7)
            page.insert_text((30,70),'KEEP TITLE',fontsize=20)
            raw=page.get_text('rawdict')['blocks']
            removals=_glyph_redaction_rects([fitz.Rect(25,80,110,108)],raw)
            self.assertTrue(removals)
            for r in removals:
                page.add_redact_annot(r,fill=False)
            page.apply_redactions(images=0,graphics=0)
            # Reopen to avoid validating a stale native render/text cache.
            with fitz.open(stream=doc.tobytes(),filetype='pdf') as checked:
                self.assertEqual(checked[0].get_text().strip(),'KEEP TITLE')

    def test_large_prose_over_background_is_not_a_figure(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            source=root/'source.pdf'
            with self.page() as doc:
                doc[0].insert_textbox(fitz.Rect(30,160,270,260),
                    'This is a long legal paragraph containing native editable text. '*5,
                    fontsize=10)
                doc.save(source)
            blocks=PDFParserService().parse(source,root/'assets')
            prose=next(b for b in blocks if b.text.startswith('This is a long'))
            self.assertTrue(prose.translate)
            self.assertNotEqual(prose.type.value,'figure')
