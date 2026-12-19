"""Mevcut EPUB duzenleyici (F248): epub_editor ve bridge_epub."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / 'src'))

import tempfile
import unittest
from unittest import mock
import zipfile
from pathlib import Path

from book_reader import EpubBook
import epub_editor
from epub_meta import book_info
import pdf_book


def _sample_epub(path, with_extras=True):
    """Kapakli, CSS ve gorsel iceren ornek EPUB 3 olusturur."""
    chapters = [
        {'title': 'Ön Söz', 'paragraphs': ['İlk paragraf.', 'İkinci paragraf.'], 'level': 0},
        {'title': 'Kısım Bir', 'paragraphs': ['Kısım girişi.'], 'level': 0},
        {'title': 'Bölüm 1', 'paragraphs': ['Birinci sahne.', 'İkinci sahne.', 'Üçüncü sahne.'], 'level': 1},
        {'title': 'Bölüm 2', 'paragraphs': ['Son bölüm metni.'], 'level': 1},
    ]
    cover = b'\xff\xd8\xff\xe0FAKEJPEG'
    pdf_book.write_epub(path, chapters, 'Deneme Kitabı', 'Yazar Adı', 'tr', cover=cover)
    if with_extras:
        # Bir bolume resim ve CSS ekleyip korundugunu dogrulayalim.
        with zipfile.ZipFile(path, 'r') as zin:
            items = {name: zin.read(name) for name in zin.namelist()}
        items['OEBPS/styles/main.css'] = b'body { color: #222; }'
        items['OEBPS/images/fig1.png'] = b'\x89PNG\r\n\x1a\nFAKEPNG'
        items['OEBPS/text/bolum004.xhtml'] = (
            '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" lang="tr"><head><title>Bölüm 2</title>'
            '<link rel="stylesheet" href="../styles/main.css"/></head>'
            '<body><h1>Bölüm 2</h1><p>Son bölüm metni.</p><img src="../images/fig1.png" alt="şekil"/></body></html>'
        ).encode('utf-8')
        opf = items['OEBPS/content.opf'].decode('utf-8').replace(
            '</manifest>',
            '<item id="css1" href="styles/main.css" media-type="text/css"/>'
            '<item id="img1" href="images/fig1.png" media-type="image/png"/></manifest>',
        )
        items['OEBPS/content.opf'] = opf.encode('utf-8')
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as zout:
            zout.writestr(zipfile.ZipInfo('mimetype'), items.pop('mimetype'), compress_type=zipfile.ZIP_STORED)
            for name, content in items.items():
                zout.writestr(name, content)
    return path


class EpubEditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.epub = _sample_epub(self.root / 'kitap.epub')

    def test_inspect_and_section_content(self):
        info = epub_editor.inspect(self.epub)
        self.assertEqual((info['title'], info['author'], info['language']), ('Deneme Kitabı', 'Yazar Adı', 'tr'))
        self.assertIsNotNone(info['cover'])
        self.assertFalse(info['has_pdf_work'])
        self.assertEqual([c['title'] for c in info['chapters']], ['Ön Söz', 'Kısım Bir', 'Bölüm 1', 'Bölüm 2'])
        self.assertEqual([c['level'] for c in info['chapters']], [0, 0, 1, 1])
        self.assertTrue(info['chapters'][3]['has_rich'])
        self.assertFalse(info['chapters'][0]['has_rich'])

        sec = epub_editor.section_content(self.epub, info['chapters'][2]['sources'])
        self.assertIn('Birinci sahne.', sec['text'])
        self.assertEqual(len(sec['paragraphs']), 4)  # h1 + 3 p

    def test_reorder_rename_levels_hide_toc_preserves_rich_content_and_cover(self):
        info = epub_editor.inspect(self.epub)
        ch = info['chapters']
        # Bolum 2'yi (gorselli + CSS'li) basa al, On Soz'u icindekilerden gizle, ustveriyi degistir.
        new_chapters = [
            {'title': 'Yeniden Adlı', 'level': 0, 'in_toc': True, 'sources': ch[3]['sources'], 'edited': False},
            {'title': 'Ön Söz', 'level': 0, 'in_toc': False, 'sources': ch[0]['sources'], 'edited': False},
            {'title': 'Kısım Bir', 'level': 0, 'in_toc': True, 'sources': ch[1]['sources'], 'edited': False},
            {'title': 'Bölüm Bir', 'level': 1, 'in_toc': True, 'sources': ch[2]['sources'], 'edited': False},
        ]
        updated = epub_editor.save(self.epub, {
            'title': 'Yeni Başlık', 'author': 'Yeni Yazar', 'language': 'tr', 'chapters': new_chapters,
        })
        self.assertEqual((updated['title'], updated['author']), ('Yeni Başlık', 'Yeni Yazar'))
        self.assertEqual([c['title'] for c in updated['chapters']], ['Yeniden Adlı', 'Ön Söz', 'Kısım Bir', 'Bölüm Bir'])
        self.assertEqual([c['in_toc'] for c in updated['chapters']], [True, False, True, True])
        self.assertTrue(updated['chapters'][0]['has_rich'])
        # Kapak, CSS ve gorsel korundu!
        self.assertIsNotNone(book_info(self.epub)['cover'])
        with zipfile.ZipFile(self.epub) as zf:
            names = set(zf.namelist())
            self.assertIn('OEBPS/images/kapak.jpg', names)
            self.assertIn('OEBPS/images/fig1.png', names)
            self.assertIn('OEBPS/styles/main.css', names)
            # Calibre ve EPUB 3 okuyucular icin kati XML namespace dogrulamasi (F249).
            import xml.etree.ElementTree as ET
            opf_ns = '{http://www.idpf.org/2007/opf}'
            dc_ns = '{http://purl.org/dc/elements/1.1/}'
            ncx_ns = '{http://www.daisy.org/z3986/2005/ncx/}'
            xhtml_ns = '{http://www.w3.org/1999/xhtml}'
            pkg = ET.fromstring(zf.read('OEBPS/content.opf'))
            self.assertEqual(pkg.tag, opf_ns + 'package')
            self.assertEqual(pkg.findtext(f'{opf_ns}metadata/{dc_ns}title'), 'Yeni Başlık')
            itemrefs = pkg.findall(f'{opf_ns}spine/{opf_ns}itemref')
            self.assertEqual(len(itemrefs), 4)
            manifest_ids = {el.attrib['id'] for el in pkg.findall(f'{opf_ns}manifest/{opf_ns}item')}
            for ref in itemrefs:
                self.assertIn(ref.attrib['idref'], manifest_ids)
            ncx = ET.fromstring(zf.read('OEBPS/toc.ncx'))
            self.assertEqual(ncx.tag, ncx_ns + 'ncx')
            self.assertTrue(len(ncx.findall(f'.//{ncx_ns}navPoint')) >= 3)
            nav = ET.fromstring(zf.read('OEBPS/nav.xhtml'))
            self.assertEqual(nav.tag, xhtml_ns + 'html')
            self.assertIsNotNone(nav.find(f'.//{xhtml_ns}nav'))
        book = EpubBook(self.epub)
        self.assertEqual([(e['title'], e['depth']) for e in book.toc],
                         [('Yeniden Adlı', 0), ('Kısım Bir', 0), ('Bölüm Bir', 1)])
        self.assertIn('data:image/png;base64,', book.section_html(0))

    def test_merge_split_edit_and_delete(self):
        info = epub_editor.inspect(self.epub)
        ch = info['chapters']
        # On Soz + Kisim Bir birlesir (dokunulmadan XHTML birlestirme),
        # Bolum 1 ikiye bolunur, Bolum 2 silinir.
        new_chapters = [
            {'title': 'Giriş', 'level': 0, 'in_toc': True, 'sources': ch[0]['sources'] + ch[1]['sources'], 'edited': False},
            {'title': 'Bölüm 1A', 'level': 0, 'in_toc': True, 'sources': ch[2]['sources'], 'edited': True,
             'text': 'Bölüm 1A\n\nBirinci sahne düzeltildi.'},
            {'title': 'Bölüm 1B', 'level': 1, 'in_toc': True, 'sources': [], 'edited': True,
             'text': 'İkinci sahne.\n\nÜçüncü sahne.'},
        ]
        updated = epub_editor.save(self.epub, {
            'title': 'Deneme Kitabı', 'author': 'Yazar Adı', 'language': 'tr', 'chapters': new_chapters,
        })
        self.assertEqual([c['title'] for c in updated['chapters']], ['Giriş', 'Bölüm 1A', 'Bölüm 1B'])
        book = EpubBook(self.epub)
        self.assertEqual(len(book.sections), 3)
        h0 = book.section_html(0)
        self.assertIn('İlk paragraf.', h0)
        self.assertIn('Kısım girişi.', h0)
        self.assertIn('Birinci sahne düzeltildi.', book.section_html(1))
        self.assertIn('Üçüncü sahne.', book.section_html(2))

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            epub_editor.save(self.epub, {'title': 'X', 'chapters': []})
        with self.assertRaises(ValueError):
            epub_editor.save(self.epub, {'title': 'X', 'chapters': [{'title': '  ', 'sources': [], 'edited': True, 'text': 'a'}]})


class BridgeEpubEditorTests(unittest.TestCase):
    def setUp(self):
        import bridge
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for target_name in ('bridge.APP_DIR', 'book_core.APP_DIR', 'app_core.APP_DIR'):
            patcher = mock.patch(target_name, self.root)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.events = []
        self.bridge = bridge.Bridge(emit=lambda event, data: self.events.append((event, data)))
        self.epub = _sample_epub(self.root / 'kitap.epub')

    def test_bridge_edit_refreshes_shelf_and_reader_cache(self):
        added = self.bridge.shelf_add([str(self.epub)])
        book_id = added['added'][0]
        opened_before = self.bridge.reader_open(book_id)
        self.assertEqual(opened_before['title'], 'Deneme Kitabı')
        self.assertEqual(opened_before['path'], str(self.epub.resolve()))

        summary = self.bridge.epub_edit_open(str(self.epub))
        self.assertNotIn('error', summary)
        sec = self.bridge.epub_edit_section(str(self.epub), summary['chapters'][0]['sources'])
        self.assertIn('İlk paragraf.', sec['text'])

        chapters = summary['chapters']
        chapters[0] = dict(chapters[0], title='Yeni Ön Söz', edited=True, text='Yeni Ön Söz\n\nGüncel metin.')
        saved = self.bridge.epub_edit_save(str(self.epub), {
            'title': 'Güncel Kitap', 'author': 'Güncel Yazar', 'language': 'tr', 'chapters': chapters,
        })
        self.assertNotIn('error', saved)
        self.assertEqual(saved['book_id'], book_id)
        self.assertEqual(self.bridge.shelf_list()[0]['title'], 'Güncel Kitap')
        opened_after = self.bridge.reader_open(book_id)
        self.assertEqual(opened_after['title'], 'Güncel Kitap')
        self.assertEqual(opened_after['toc'][0]['title'], 'Yeni Ön Söz')
        self.assertIn('Güncel metin.', self.bridge.reader_section(book_id, 0)['html'])

    def test_pdf_work_detected_for_shelf_and_review_without_pdf(self):
        work = self.root / 'Roman - Yazar-pdf'
        (work / 'ocr').mkdir(parents=True)
        (work / 'ocr' / '0001.txt').write_text('BÖLÜM 1\n\nİlk sayfa metni.', encoding='utf-8')
        (work / 'ocr' / '0002.txt').write_text('BÖLÜM 2\n\nİkinci sayfa metni.', encoding='utf-8')
        epub_path = work / 'Roman - Yazar.epub'
        _sample_epub(epub_path, with_extras=False)
        self.bridge.shelf_add([str(epub_path)])
        shelf = self.bridge.shelf_list()
        self.assertTrue(shelf[0]['has_pdf_work'])

        # Kaynak .pdf olmadan da EPUB yolundan PDF gozden gecirme acilip EPUB yeniden uretilebilir.
        rev = self.bridge.pdf_review(str(epub_path))
        self.assertNotIn('error', rev)
        self.assertFalse(rev['has_pdf'])
        self.assertEqual(rev['pages'], 2)
        pv = self.bridge.pdf_page(str(epub_path), 1)
        self.assertEqual(pv['image'], '')
        self.assertIn('İlk sayfa metni.', pv['text'])
        rebuilt = self.bridge.pdf_rebuild(str(epub_path), 'reading')
        self.assertNotIn('error', rebuilt)
        self.assertIsNotNone(book_info(epub_path)['cover'])   # eski kapak korundu


class EpubProofreadTests(unittest.TestCase):
    def setUp(self):
        import bridge
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for target_name in ('bridge.APP_DIR', 'book_core.APP_DIR', 'app_core.APP_DIR'):
            patcher = mock.patch(target_name, self.root)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.events = []
        self.done = __import__('threading').Event()

        def emit(event, data):
            self.events.append((event, data))
            if event == 'epub_proofread' and data.get('finished'):
                self.done.set()

        self.bridge = bridge.Bridge(emit=emit)
        self.epub = self.root / 'ocr-hatali.epub'
        chapters = [
            {'title': 'Bölüm 1',
             'paragraphs': ['Genç rahip zamanırı kibar hitap tarzı ile herı de eski bir belge buldu.'],
             'level': 0},
            {'title': 'Bölüm 2',
             'paragraphs': ['Soyguncunurn elindeki alet kullanıları en eski kopyaydı.'],
             'level': 0},
        ]
        pdf_book.write_epub(self.epub, chapters, 'Hatalı EPUB', 'Yazar', 'tr', cover=b'\xff\xd8\xff\xe0COVER')
        # Bolum 2'ye bicimlendirme, baglanti ve resim ekleyerek korundugunu dogrulayalim.
        with zipfile.ZipFile(self.epub, 'r') as zin:
            items = {name: zin.read(name) for name in zin.namelist()}
        items['OEBPS/images/sekil.png'] = b'\x89PNG\r\n\x1a\nIMG'
        items['OEBPS/text/bolum002.xhtml'] = (
            '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" lang="tr"><head><title>Bölüm 2</title>'
            '<style>.zamanırı { color: red; }</style></head>'
            '<body><h1>Bölüm 2</h1><p class="herı"><em>Soyguncunurn</em> elindeki alet '
            '<strong>kullanıları</strong> en eski kopyaydı.</p>'
            '<img src="../images/sekil.png" alt="herı"/></body></html>'
        ).encode('utf-8')
        opf = items['OEBPS/content.opf'].decode('utf-8').replace(
            '</manifest>',
            '<item id="img1" href="images/sekil.png" media-type="image/png"/></manifest>',
        )
        items['OEBPS/content.opf'] = opf.encode('utf-8')
        with zipfile.ZipFile(self.epub, 'w', zipfile.ZIP_DEFLATED) as zout:
            zout.writestr(zipfile.ZipInfo('mimetype'), items.pop('mimetype'), compress_type=zipfile.ZIP_STORED)
            for name, content in items.items():
                zout.writestr(name, content)

    def test_apply_patches_to_xhtml_preserves_tags_attrs_and_style(self):
        import xml.etree.ElementTree as ET
        import epub_proofread
        raw = (
            '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><style>.herı { color: red; }</style></head>'
            '<body><p class="herı"><em>Soyguncunurn</em> herı de zamanırı kullanıları.</p>'
            '<img src="herı.png" alt="herı"/></body></html>'
        ).encode('utf-8')
        patches = [
            {'wrong': 'Soyguncunurn', 'right': 'Soyguncunun'},
            {'wrong': 'herı', 'right': 'hem'},
            {'wrong': 'zamanırı', 'right': 'zamanın'},
            {'wrong': 'kullanıları', 'right': 'kullanılan'},
        ]
        out = epub_proofread.apply_patches_to_xhtml(raw, 'ch.xhtml', patches).decode('utf-8')
        self.assertIn('<em>Soyguncunun</em> hem de zamanın kullanılan.', out)
        self.assertIn('.herı { color: red; }', out)     # <style> bozulmadi
        self.assertIn('class="herı"', out)               # nitelik bozulmadi
        self.assertIn('src="herı.png"', out)             # resim yolu bozulmadi
        ET.fromstring(out.encode('utf-8'))               # gecerli XML

    def test_chunk_text_splits_long_chapters(self):
        import epub_proofread
        text = '\n\n'.join(f'Paragraf {i} ' + ('kelime ' * 60) for i in range(20))
        chunks = epub_proofread.chunk_text(text, limit=1200)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(len(c) <= 1200 for c in chunks))

    def test_bridge_proofread_book_resumes_applies_on_save_and_clears_store(self):
        import xml.etree.ElementTree as ET
        import epub_proofread

        seen_models = []

        def fake_chat(self_client, messages, **_kw):
            seen_models.append(self_client.cfg.get('model'))
            text = messages[-1]['content']
            if 'zamanırı' in text:
                return ('[{"wrong": "zamanırı", "right": "zamanın"},'
                        ' {"wrong": "herı", "right": "hem"}]')
            if 'Soyguncunurn' in text:
                return ('[{"wrong": "Soyguncunurn", "right": "Soyguncunun"},'
                        ' {"wrong": "kullanıları", "right": "kullanılan"}]')
            return '[]'

        with mock.patch('app_core.Client.chat', fake_chat), \
             mock.patch('bridge_epub.keep_loaded', return_value=[]), \
             mock.patch('bridge_epub.unload_models'):
            started = self.bridge.epub_proofread(str(self.epub), 'custom-llm')
            self.assertTrue(started.get('started'))
            self.assertTrue(self.done.wait(15))

        finished = [d for e, d in self.events if e == 'epub_proofread' and d.get('finished')][-1]
        self.assertNotIn('error', finished)
        self.assertEqual(finished['proofread']['fixes'], 4)
        self.assertEqual(seen_models, ['custom-llm', 'custom-llm'])

        # Kaydetmeden once orijinal EPUB'a henuz yazilmadi, ama section_content yamali gosterir.
        self.assertIn('zamanırı', EpubBook(self.epub).section_html(0))
        sec0 = self.bridge.epub_edit_section(str(self.epub), ['OEBPS/text/bolum001.xhtml'])
        self.assertIn('zamanın', sec0['text'])
        self.assertEqual(len(sec0['llm_patches']), 2)

        # Kaydet: yamalar XHTML'e islenir, resim/em/strong/OPF ad alani korunur, depo temizlenir.
        info = self.bridge.epub_edit_open(str(self.epub))
        self.assertEqual(info['llm']['fixes'], 4)
        saved = self.bridge.epub_edit_save(str(self.epub), {
            'title': info['title'], 'author': info['author'], 'language': info['language'],
            'chapters': info['chapters'],
        })
        self.assertNotIn('error', saved)
        self.assertEqual(saved['summary']['llm']['fixes'], 0)
        self.assertFalse(epub_proofread.store_path(self.epub).exists())

        book = EpubBook(self.epub)
        self.assertIn('zamanın', book.section_html(0))
        self.assertIn('hem de', book.section_html(0))
        h1 = book.section_html(1)
        self.assertIn('<em>Soyguncunun</em>', h1)
        self.assertIn('<strong>kullanılan</strong>', h1)
        self.assertIn('data:image/png;base64,', h1)
        with zipfile.ZipFile(self.epub) as zf:
            pkg = ET.fromstring(zf.read('OEBPS/content.opf'))
            self.assertEqual(pkg.tag, '{http://www.idpf.org/2007/opf}package')

    def test_bridge_proofread_single_section_and_clear(self):
        def fake_chat(self_client, messages, **_kw):
            return '[{"wrong": "zamanırı", "right": "zamanın"}]'

        with mock.patch('app_core.Client.chat', fake_chat), \
             mock.patch('bridge_epub.keep_loaded', return_value=[]), \
             mock.patch('bridge_epub.unload_models'):
            res = self.bridge.epub_proofread_section(str(self.epub), ['OEBPS/text/bolum001.xhtml'], 'm1')
            self.assertNotIn('error', res)
            self.assertEqual(len(res['patches']), 1)
            self.assertIn('zamanın', res['view']['text'])
            # Elle duzenlenmis metin yolu
            edited_res = self.bridge.epub_proofread_section(
                str(self.epub), ['OEBPS/text/bolum001.xhtml'], 'm1', edited_text='Özel metin zamanırı buradaydı.'
            )
            self.assertEqual(edited_res['text'], 'Özel metin zamanın buradaydı.')

        cleared = self.bridge.epub_proofread_clear(str(self.epub), ['OEBPS/text/bolum001.xhtml'])
        self.assertEqual(cleared['summary']['llm']['fixes'], 0)
        self.assertIn('zamanırı', cleared['view']['text'])


if __name__ == '__main__':
    unittest.main()
