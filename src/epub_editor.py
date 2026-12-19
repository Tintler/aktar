"""Mevcut EPUB dosyalarini sonradan duzenleme (F248): ustveri, icindekiler (TOC), bolum siralama/birlesme/bolme ve metin.

Degistirilmemis bolumlerin orijinal XHTML'leri, CSS'leri, fontlari ve tum gorselleri (kapak dahil) oldugu gibi
korunur. Yalnizca metni duzenlenen, birlestirilen ya da bolunen bolumler yeniden yazilir; OPF, EPUB3 nav.xhtml ve
toc.ncx yeni sira ve hiyerarsiyle atomik olarak guncellenir.
"""
from __future__ import annotations

from datetime import datetime, timezone
import html
from html.parser import HTMLParser
from pathlib import Path
import posixpath
import re
from urllib.parse import quote
import uuid
import xml.etree.ElementTree as ET
import zipfile

from book_reader import DOCUMENT_TYPES, EpubBook
from epub_import import decode_document, local, target
from epub_meta import book_info
import epub_proofread
import languages
import pdf_book
import pdf_proofread

_BLOCK_TAGS = {'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'li', 'pre'}
_HEADING_TAGS = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
_DROP_TAGS = {'script', 'style', 'head', 'title', 'nav'}
_RICH_TAGS = {'img', 'image', 'svg', 'table', 'audio', 'video'}
_BODY_INNER = re.compile(r'<body\b[^>]*>(.*)</body>', re.I | re.S)


class _SectionExtractor(HTMLParser):
    """XHTML govdesinden okunabilir paragraflari, ilk basligi ve zengin icerik (resim/tablo) bilgisini cikarir."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_body = False
        self.seen_body = False
        self.drop = 0
        self.block_stack = []
        self.buf = []
        self.paragraphs = []    # [{'text': str, 'heading': bool}]
        self.first_heading = ''
        self.has_rich = False

    def _flush(self, heading=False):
        text = re.sub(r'\s+', ' ', ''.join(self.buf)).strip()
        self.buf = []
        if text:
            self.paragraphs.append({'text': text, 'heading': heading})
            if heading and not self.first_heading:
                self.first_heading = text

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == 'body':
            self.in_body = self.seen_body = True
            return
        if self.drop or tag in _DROP_TAGS:
            if tag in _DROP_TAGS:
                self.drop += 1
            return
        if self.seen_body and not self.in_body:
            return
        if tag in _RICH_TAGS:
            self.has_rich = True
        if tag == 'br':
            self.buf.append(' ')
            return
        if tag in _BLOCK_TAGS:
            if self.buf:
                self._flush(bool(self.block_stack and self.block_stack[-1] in _HEADING_TAGS))
            self.block_stack.append(tag)
        elif tag in ('div', 'section', 'article') and self.buf and not self.block_stack:
            self._flush(False)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self.drop or (self.seen_body and not self.in_body):
            return
        if tag in _RICH_TAGS:
            self.has_rich = True
        elif tag == 'br':
            self.buf.append(' ')

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == 'body':
            if self.buf:
                self._flush(bool(self.block_stack and self.block_stack[-1] in _HEADING_TAGS))
            self.in_body = False
            return
        if tag in _DROP_TAGS:
            self.drop = max(0, self.drop - 1)
            return
        if self.drop or (self.seen_body and not self.in_body):
            return
        if tag in _BLOCK_TAGS:
            is_head = tag in _HEADING_TAGS
            self._flush(is_head)
            if tag in self.block_stack:
                while self.block_stack:
                    if self.block_stack.pop() == tag:
                        break
        elif tag in ('div', 'section', 'article') and self.buf and not self.block_stack:
            self._flush(False)

    def handle_data(self, data):
        if self.drop or (self.seen_body and not self.in_body):
            return
        self.buf.append(data)

    def close(self):
        super().close()
        if self.buf:
            self._flush(bool(self.block_stack and self.block_stack[-1] in _HEADING_TAGS))


def _extract(raw_bytes, member):
    parser = _SectionExtractor()
    parser.feed(decode_document(raw_bytes, member))
    parser.close()
    return parser


def _preview_text(paragraphs, limit=140):
    for item in paragraphs:
        if not item['heading'] and item['text']:
            return item['text'][:limit]
    return paragraphs[0]['text'][:limit] if paragraphs else ''


def inspect(epub_path):
    """EPUB dosyasini duzenleme icin acar: ustveri, kapak, spine+TOC bolum listesi ve PDF kaynak bilgisi."""
    path = Path(str(epub_path))
    if not path.is_file() or path.suffix.lower() != '.epub':
        raise ValueError('EPUB dosyası bulunamadı: ' + str(epub_path))
    book = EpubBook(path)
    meta = book_info(path, with_cover=True)
    # Her spine bolumune karsilik gelen ilk TOC girdisi (baslik ve derinlik).
    toc_by_section = {}
    for entry in book.toc:
        sec = entry['section']
        if sec not in toc_by_section:
            toc_by_section[sec] = entry
    llm = epub_proofread.store_summary(path)
    chapters = []
    with zipfile.ZipFile(path) as archive:
        for index, section in enumerate(book.sections):
            member = section['path']
            toc_entry = toc_by_section.get(index)
            extracted = _extract(archive.read(member), member)
            title = (toc_entry['title'] if toc_entry else '') or extracted.first_heading or f'Bölüm {index + 1}'
            title = ' '.join(title.split())
            level = 1 if (toc_entry and int(toc_entry.get('depth', 0)) >= 1) else 0
            chapters.append({
                'id': f's{index}',
                'source': member,
                'sources': [member],
                'title': title,
                'level': level,
                'in_toc': toc_entry is not None,
                'size': section['size'],
                'has_rich': extracted.has_rich,
                'llm_fixes': llm['by_section'].get(member, 0),
                'preview': _preview_text(extracted.paragraphs),
            })
    pdf_src, pdf_work = pdf_book.find_work_for_epub(path)
    lang = book.language if book.language in languages.LANGUAGES else 'tr'
    return {
        'path': str(path.resolve()),
        'name': path.name,
        'title': meta['title'],
        'author': meta['author'],
        'language': lang,
        'cover': meta['cover'],
        'has_pdf_work': pdf_work is not None,
        'pdf_path': str(pdf_src) if pdf_src is not None else (str(pdf_work) if pdf_work is not None else ''),
        'llm': llm,
        'chapters': chapters,
    }


def section_content(epub_path, sources, apply_llm=True):
    """Bir (veya birlestirilmis birden cok) spine bolumunun duzenlenebilir metnini ve paragraflarini dondurur.
    apply_llm=True ise kayitli LLM yamalari uygulanmis halini ve uygulanan yamalari birlikte verir."""
    path = Path(str(epub_path))
    if not path.is_file():
        raise ValueError('EPUB dosyası bulunamadı: ' + str(epub_path))
    source_list = [sources] if isinstance(sources, str) else list(sources or [])
    if not source_list:
        raise ValueError('Bölüm kaynağı belirtilmedi.')
    paragraphs = []
    has_rich = False
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        for member in source_list:
            if member not in names:
                raise ValueError('Bölüm dosyası EPUB içinde bulunamadı: ' + str(member))
            extracted = _extract(archive.read(member), member)
            has_rich = has_rich or extracted.has_rich
            paragraphs.extend(extracted.paragraphs)
    raw_text = '\n\n'.join(p['text'] for p in paragraphs)
    text = raw_text
    applied = []
    if apply_llm:
        patches = epub_proofread.section_patches(path, source_list)
        if patches:
            text, applied = pdf_proofread.apply_patches(raw_text, patches, trusted=True)
            if applied:
                updated_paras = []
                for p in paragraphs:
                    patched, _a = pdf_proofread.apply_patches(p['text'], patches, trusted=True)
                    updated_paras.append({'text': patched, 'heading': p['heading']})
                paragraphs = updated_paras
    return {
        'text': text,
        'raw_text': raw_text,
        'has_rich': has_rich,
        'llm_patches': applied,
        'paragraphs': [{'ordinal': i, 'text': p['text'][:240], 'heading': p['heading']}
                       for i, p in enumerate(paragraphs)],
    }


def _paragraphs_from_text(text):
    raw = re.sub(r'\r\n?', '\n', str(text or ''))
    result = []
    for block in re.split(r'\n\s*\n', raw):
        cleaned = re.sub(r'\s+', ' ', block).strip()
        if cleaned:
            result.append(cleaned)
    return result


def _render_xhtml(title, text, language):
    paragraphs = _paragraphs_from_text(text)
    title_clean = ' '.join(str(title or '').split())
    body_parts = []
    start = 0
    if paragraphs and title_clean and paragraphs[0].casefold() == title_clean.casefold():
        body_parts.append(f'<h1>{html.escape(paragraphs[0])}</h1>')
        start = 1
    elif title_clean:
        body_parts.append(f'<h1>{html.escape(title_clean)}</h1>')
    for paragraph in paragraphs[start:]:
        body_parts.append(f'<p>{html.escape(paragraph)}</p>')
    body = ''.join(body_parts)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{html.escape(language)}" xml:lang="{html.escape(language)}">'
        f'<head><title>{html.escape(title_clean or "Bölüm")}</title></head>'
        f'<body>{body}</body></html>'
    ).encode('utf-8')


def _merge_xhtml(archive, sources, title, language):
    """Birden cok orijinal XHTML'in <body> iceriklerini duzenlemeden birlestirir (ayni dizindeki kaynaklar korunur)."""
    bodies = []
    head_links = ''
    for idx, member in enumerate(sources):
        doc = decode_document(archive.read(member), member)
        if idx == 0:
            links = re.findall(r'<link\b[^>]*/?>', doc, re.I)
            head_links = ''.join(link if link.endswith('/>') else link[:-1] + '/>' for link in links)
        match = _BODY_INNER.search(doc)
        bodies.append(match.group(1) if match else doc)
    joined = '\n<hr class="merged-break"/>\n'.join(b.strip() for b in bodies if b.strip())
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{html.escape(language)}" xml:lang="{html.escape(language)}">'
        f'<head><title>{html.escape(title)}</title>{head_links}</head>'
        f'<body>{joined}</body></html>'
    ).encode('utf-8')


def _unique_member(base_dir, stem, used):
    candidate = posixpath.normpath(posixpath.join(base_dir, f'{stem}.xhtml')) if base_dir else f'{stem}.xhtml'
    n = 1
    while candidate in used:
        n += 1
        candidate = posixpath.normpath(posixpath.join(base_dir, f'{stem}_{n}.xhtml')) if base_dir else f'{stem}_{n}.xhtml'
    used.add(candidate)
    return candidate


def _rel_href(opf_dir, member):
    rel = posixpath.relpath(member, opf_dir) if opf_dir else member
    return quote(rel, safe='/-._~')


def _build_nav_and_ncx(entries, title, language, ident, opf_dir):
    """entries: [(level, play_order, member, label)] (yalnizca in_toc=True olanlar)."""
    nav_items, ncx_items = [], []
    index = 0
    while index < len(entries):
        _level, order, member, label = entries[index]
        href = _rel_href(opf_dir, member)
        esc_label = html.escape(label)
        children = []
        index += 1
        while index < len(entries) and entries[index][0] == 1:
            children.append(entries[index])
            index += 1
        sub_nav = ''.join(f'<li><a href="{_rel_href(opf_dir, m)}">{html.escape(lbl)}</a></li>'
                          for _lv, _ord, m, lbl in children)
        sub_ncx = ''.join(
            f'<navPoint id="n{ord_}" playOrder="{ord_}"><navLabel><text>{html.escape(lbl)}</text></navLabel>'
            f'<content src="{_rel_href(opf_dir, m)}"/></navPoint>'
            for _lv, ord_, m, lbl in children
        )
        nav_items.append(f'<li><a href="{href}">{esc_label}</a>' + (f'<ol>{sub_nav}</ol>' if children else '') + '</li>')
        ncx_items.append(
            f'<navPoint id="n{order}" playOrder="{order}"><navLabel><text>{esc_label}</text></navLabel>'
            f'<content src="{href}"/>{sub_ncx}</navPoint>'
        )
    heading = languages.TOC_TITLES.get(language, 'Contents')
    nav_doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{html.escape(language)}" xml:lang="{html.escape(language)}">'
        f'<head><title>{html.escape(title)}</title></head>'
        f'<body><nav epub:type="toc" id="toc"><h1>{html.escape(heading)}</h1>'
        f'<ol>{"".join(nav_items)}</ol></nav></body></html>'
    ).encode('utf-8')
    ncx_doc = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        f'<head><meta name="dtb:uid" content="{html.escape(ident)}"/></head>'
        f'<docTitle><text>{html.escape(title)}</text></docTitle>'
        f'<navMap>{"".join(ncx_items)}</navMap></ncx>'
    ).encode('utf-8')
    return nav_doc, ncx_doc


def save(epub_path, data, output_path=None):
    """Duzenlenen ustveri, bolum sirasi, icindekiler ve metinleri atomik olarak EPUB'a yazar.

    data: {'title', 'author', 'language', 'chapters': [
        {'title', 'level' (0|1), 'in_toc' (bool), 'sources': [member, ...], 'edited': bool, 'text': str}
    ]}
    """
    src_path = Path(str(epub_path))
    if not src_path.is_file():
        raise ValueError('EPUB dosyası bulunamadı: ' + str(epub_path))
    raw_chapters = list(data.get('chapters') or [])
    if not raw_chapters:
        raise ValueError('En az bir bölüm olmalı.')
    title = ' '.join(str(data.get('title') or '').split()) or src_path.stem
    author = ' '.join(str(data.get('author') or '').split())
    language = data.get('language') if data.get('language') in languages.LANGUAGES else 'tr'

    cleaned_chapters = []
    for item in raw_chapters:
        ch_title = ' '.join(str(item.get('title') or '').split())
        if not ch_title:
            raise ValueError('Bölüm adı boş olamaz.')
        sources = list(item.get('sources') or ([item['source']] if item.get('source') else []))
        edited = bool(item.get('edited'))
        if not edited and not sources:
            raise ValueError(f'"{ch_title}" bölümü için içerik bulunamadı.')
        cleaned_chapters.append({
            'title': ch_title,
            'level': 1 if int(item.get('level', 0)) else 0,
            'in_toc': bool(item.get('in_toc', True)),
            'sources': sources,
            'edited': edited,
            'text': str(item.get('text') or '') if edited else None,
        })

    # Yalnizca mevcut dosyadan okuyup yeni arsive yaz.
    with zipfile.ZipFile(src_path, 'r') as archive:
        names = set(archive.namelist())
        container_bytes = archive.read('META-INF/container.xml')
        container = ET.fromstring(container_bytes)
        opf_path = next(node.attrib['full-path'] for node in container.iter() if local(node.tag) == 'rootfile')
        opf_dir = posixpath.dirname(opf_path)
        package = ET.fromstring(archive.read(opf_path))

        # Eski kimlik ve kapak meta etiketini koru.
        ident = next(((node.text or '').strip() for node in package.iter()
                      if local(node.tag) == 'identifier' and (node.text or '').strip()), '')
        if not ident:
            ident = 'urn:uuid:' + str(uuid.uuid4())
        cover_meta_id = next((node.attrib.get('content', '') for node in package.iter()
                              if local(node.tag) == 'meta' and node.attrib.get('name') == 'cover'), '')

        # Eski manifest ogeleri, eski spine yollari ve eski nav/ncx yollari.
        manifest_items = [dict(node.attrib) for node in package.iter() if local(node.tag) == 'item']
        manifest_by_id = {item['id']: item for item in manifest_items if 'id' in item}
        old_spine_paths = set()
        for node in package.iter():
            if local(node.tag) == 'itemref' and node.attrib.get('idref') in manifest_by_id:
                item = manifest_by_id[node.attrib['idref']]
                if item.get('media-type') in DOCUMENT_TYPES:
                    try:
                        p, _ = target(opf_path, item['href'])
                        old_spine_paths.add(p)
                    except ValueError:
                        pass

        old_nav_paths = set()
        preserved_manifest = []     # (id, member_path, media_type, properties)
        used_ids = {'nav', 'ncx'}
        used_members = {opf_path}
        for item in manifest_items:
            href = item.get('href', '')
            media = item.get('media-type', '')
            props = item.get('properties', '')
            try:
                member, _ = target(opf_path, href)
            except ValueError:
                continue
            if 'nav' in props.split() or media == 'application/x-dtbncx+xml':
                old_nav_paths.add(member)
                continue
            if member in old_spine_paths:
                continue
            if member not in names:
                continue
            item_id = item.get('id') or f'res_{len(preserved_manifest) + 1}'
            while item_id in used_ids:
                item_id = item_id + '_'
            if item.get('id') == cover_meta_id and cover_meta_id:
                cover_meta_id = item_id
            used_ids.add(item_id)
            used_members.add(member)
            preserved_manifest.append((item_id, member, media, props))

        # Yeni nav ve ncx yollari (OPF dizininde, baska bir kaynakla cakismayacak bicimde).
        nav_member = posixpath.normpath(posixpath.join(opf_dir, 'nav.xhtml')) if opf_dir else 'nav.xhtml'
        if nav_member in used_members:
            nav_member = _unique_member(opf_dir, 'aktar_nav', used_members)
        else:
            used_members.add(nav_member)
        ncx_member = posixpath.normpath(posixpath.join(opf_dir, 'toc.ncx')) if opf_dir else 'toc.ncx'
        if ncx_member in used_members:
            ncx_member = _unique_member(opf_dir, 'aktar_toc', used_members)
        else:
            used_members.add(ncx_member)

        # Yeni bolum dosyalarini hazirla.
        # Varsayilan bolum klasoru: eski spine dosyalarinin ilk klasoru (yoksa opf_dir/text).
        first_old_dir = posixpath.dirname(next(iter(old_spine_paths))) if old_spine_paths else (
            posixpath.join(opf_dir, 'text') if opf_dir else 'text'
        )
        new_files = []       # [(member, bytes)]
        spine_ids = []
        toc_list = []        # [(level, play_order, member, title)]
        stored_llm = epub_proofread.load_store(src_path)['patches']

        def _chapter_patches(src_list):
            combined = []
            for m in src_list:
                for p in stored_llm.get(m, ()):
                    if p not in combined:
                        combined.append(p)
            return combined

        for number, chapter in enumerate(cleaned_chapters, 1):
            ch_id = f'c{number}'
            while ch_id in used_ids:
                ch_id = ch_id + '_'
            used_ids.add(ch_id)

            sources = [s for s in chapter['sources'] if s in names]
            if not chapter['edited'] and len(sources) == 1:
                # Dokunulmamis orijinal bolum: ayni yolda (cakisirsa benzersiz adla), bayt bayt korunur.
                # Kayitli LLM yamasi varsa yalnizca XHTML metin dugumlerine uygulanir (resim/CSS korunur).
                member = sources[0] if sources[0] not in used_members else _unique_member(
                    posixpath.dirname(sources[0]), Path(sources[0]).stem, used_members
                )
                used_members.add(member)
                content = archive.read(sources[0])
                ch_patches = _chapter_patches(sources)
                if ch_patches:
                    content = epub_proofread.apply_patches_to_xhtml(content, sources[0], ch_patches)
            elif not chapter['edited'] and len(sources) >= 2:
                # Birlestirilmis bolum: ilk bolumun dizininde birlestirilir.
                base_dir = posixpath.dirname(sources[0])
                stem = Path(sources[0]).stem
                member = sources[0] if sources[0] not in used_members else _unique_member(base_dir, stem, used_members)
                used_members.add(member)
                content = _merge_xhtml(archive, sources, chapter['title'], language)
                ch_patches = _chapter_patches(sources)
                if ch_patches:
                    content = epub_proofread.apply_patches_to_xhtml(content, sources[0], ch_patches)
            else:
                # Metni duzenlenmis ya da bolunmus bolum.
                if sources and sources[0] not in used_members:
                    member = sources[0]
                    used_members.add(member)
                else:
                    base_dir = posixpath.dirname(sources[0]) if sources else first_old_dir
                    member = _unique_member(base_dir, f'bolum{number:03d}', used_members)
                content = _render_xhtml(chapter['title'], chapter['text'], language)

            new_files.append((member, content))
            spine_ids.append((ch_id, member))
            if chapter['in_toc']:
                lvl = chapter['level'] if toc_list else 0
                toc_list.append((lvl, len(toc_list) + 1, member, chapter['title']))

        if not toc_list and spine_ids:
            # En az bir TOC girdisi olsun (EPUB okuyucular icin).
            toc_list.append((0, 1, spine_ids[0][1], cleaned_chapters[0]['title']))

        nav_bytes, ncx_bytes = _build_nav_and_ncx(toc_list, title, language, ident, opf_dir)

        modified = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        manifest_xml = [
            f'<item id="nav" href="{_rel_href(opf_dir, nav_member)}" media-type="application/xhtml+xml" properties="nav"/>',
            f'<item id="ncx" href="{_rel_href(opf_dir, ncx_member)}" media-type="application/x-dtbncx+xml"/>',
        ]
        for ch_id, member in spine_ids:
            manifest_xml.append(
                f'<item id="{html.escape(ch_id)}" href="{_rel_href(opf_dir, member)}" media-type="application/xhtml+xml"/>'
            )
        for item_id, member, media, props in preserved_manifest:
            prop_attr = f' properties="{html.escape(props)}"' if props else ''
            manifest_xml.append(
                f'<item id="{html.escape(item_id)}" href="{_rel_href(opf_dir, member)}" '
                f'media-type="{html.escape(media)}"{prop_attr}/>'
            )
        spine_xml = [f'<itemref idref="{html.escape(ch_id)}"/>' for ch_id, _m in spine_ids]
        cover_meta_xml = (f'<meta name="cover" content="{html.escape(cover_meta_id)}"/>'
                          if cover_meta_id and any(it[0] == cover_meta_id for it in preserved_manifest) else '')
        opf_bytes = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:identifier id="bookid">{html.escape(ident)}</dc:identifier>'
            f'<dc:title>{html.escape(title)}</dc:title>'
            + (f'<dc:creator>{html.escape(author)}</dc:creator>' if author else '')
            + f'<dc:language>{html.escape(language)}</dc:language>'
            f'<meta property="dcterms:modified">{modified}</meta>{cover_meta_xml}'
            '</metadata><manifest>' + ''.join(manifest_xml) + '</manifest>'
            '<spine toc="ncx">' + ''.join(spine_xml) + '</spine></package>'
        ).encode('utf-8')

        # Korunacak diger arsiv dosyalari (resimler, CSS, fontlar, META-INF icindeki diger dosyalar).
        skip_members = {'mimetype', 'META-INF/container.xml', opf_path} | old_spine_paths | old_nav_paths
        extra_files = []
        for name in archive.namelist():
            if name in skip_members or name.endswith('/'):
                continue
            if name in {m for m, _c in new_files} or name in (nav_member, ncx_member):
                continue
            extra_files.append((name, archive.read(name)))

    dst_path = Path(str(output_path)) if output_path else src_path
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    temp = dst_path.with_name(dst_path.name + '.tmp')
    with zipfile.ZipFile(temp, 'w', zipfile.ZIP_DEFLATED) as out:
        out.writestr(zipfile.ZipInfo('mimetype'), 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        out.writestr('META-INF/container.xml', container_bytes)
        out.writestr(opf_path, opf_bytes)
        out.writestr(nav_member, nav_bytes)
        out.writestr(ncx_member, ncx_bytes)
        for member, content in new_files:
            out.writestr(member, content)
        for member, content in extra_files:
            out.writestr(member, content)
    temp.replace(dst_path)
    if dst_path.resolve() == src_path.resolve():
        epub_proofread.clear_store(src_path)
    return inspect(dst_path)
