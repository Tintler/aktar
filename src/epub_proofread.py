"""Mevcut EPUB dosyalari icin LLM ile koruyuculu OCR/metin duzeltme (F250).

pdf_proofread'in guvenlik suzgecini (validate_patch, parse_response, apply_patches) kullanir:
- Model metni bastan yazmaz; yalnizca kisa JSON yamalari ([{"wrong", "right"}]) uretir.
- Usluba, eski kelimelere, ozel isimlere, kesme isaretlerine ve dipnotlara dokunulmaz.
- Yamalar APP_DIR/epub-duzeltme/<kitap_id>.json altinda EPUB dosya imzasiyla (mtime, boyut)
  saklanir; yarida kalirsa kaldigi bolumden surer, Kaydet denene kadar orijinal EPUB bozulmaz.
- Kaydedilirken yamalar XHTML metin dugumlerine uygulanir: <em>, <strong>, <a>, <img>, tablo
  ve CSS siniflari tek bir bayt bozulmadan korunur.
"""
from __future__ import annotations

import html
import json
import re
import threading
from pathlib import Path

import app_core
import book_reader
import languages
import pdf_proofread

STORE_DIR = 'epub-duzeltme'
STORE_VERSION = 1
CHUNK_CHARS = 4500          # tek LLM isteginde gonderilecek en fazla karakter
_STORE_LOCK = threading.RLock()
_XHTML_TOKEN = re.compile(
    r'(<!--.*?-->|<\?.*?\?>|<!\[CDATA\[.*?\]\]>|<!DOCTYPE[^>]*>|<[^>]+>)',
    re.S | re.I,
)
_TAG_NAME = re.compile(r'^<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9:_-]*)')

Cancelled = pdf_proofread.Cancelled


def _file_sig(epub_path):
    try:
        stat = Path(epub_path).stat()
        return [stat.st_mtime_ns, stat.st_size]
    except OSError:
        return None


def store_path(epub_path):
    book_id = book_reader._book_id(Path(epub_path))
    return Path(app_core.APP_DIR) / STORE_DIR / f'{book_id}.json'


def _empty_store(epub_path):
    return {
        'version': STORE_VERSION,
        'path': str(Path(epub_path).resolve()) if Path(epub_path).exists() else str(epub_path),
        'sig': _file_sig(epub_path),
        'model': '',
        'done': [],
        'patches': {},
    }


def load_store(epub_path):
    """EPUB icin kayitli LLM yamalarini okur; dosya disaridan degistiyse bos depo dondurur."""
    path = store_path(epub_path)
    empty = _empty_store(epub_path)
    sig = empty['sig']
    with _STORE_LOCK:
        try:
            data = json.loads(path.read_bytes().decode('utf-8'))
        except (OSError, ValueError):
            return empty
    if not isinstance(data, dict):
        return empty
    if sig is not None and data.get('sig') != sig:
        return empty
    done = [str(m) for m in (data.get('done') or []) if isinstance(m, str) and m]
    raw_patches = data.get('patches') if isinstance(data.get('patches'), dict) else {}
    patches = {}
    for member, items in raw_patches.items():
        if not isinstance(member, str) or not isinstance(items, list):
            continue
        valid = [checked for item in items if isinstance(item, dict)
                 and (checked := pdf_proofread.validate_patch(item.get('wrong'), item.get('right')))]
        if valid:
            patches[member] = valid
    return {
        'version': STORE_VERSION,
        'path': empty['path'],
        'sig': sig,
        'model': str(data.get('model') or ''),
        'done': list(dict.fromkeys(done)),
        'patches': patches,
    }


def save_store(epub_path, data):
    path = store_path(epub_path)
    sig = _file_sig(epub_path)
    payload = {
        'version': STORE_VERSION,
        'path': str(Path(epub_path).resolve()) if Path(epub_path).exists() else str(epub_path),
        'sig': sig,
        'model': str(data.get('model') or ''),
        'done': list(dict.fromkeys(str(m) for m in (data.get('done') or []) if m)),
        'patches': {str(k): v for k, v in (data.get('patches') or {}).items() if v},
    }
    with _STORE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix('.tmp')
        temp.write_bytes(json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'))
        temp.replace(path)
    return payload


def clear_store(epub_path, members=None):
    """members=None ise tum kitabin LLM yamalarini siler; liste verilirse yalnizca o bolumlerinkini kaldirir."""
    path = store_path(epub_path)
    if members is None:
        with _STORE_LOCK:
            path.unlink(missing_ok=True)
        return _empty_store(epub_path)
    drop = set(members if isinstance(members, (list, tuple, set)) else [members])
    data = load_store(epub_path)
    data['done'] = [m for m in data['done'] if m not in drop]
    for m in drop:
        data['patches'].pop(m, None)
    if not data['done'] and not data['patches']:
        with _STORE_LOCK:
            path.unlink(missing_ok=True)
        return data
    return save_store(epub_path, data)


def section_patches(epub_path, sources):
    """Verilen bolum kaynaklarinin (bir ya da birden cok member) birlesik yama listesi."""
    source_list = [sources] if isinstance(sources, str) else list(sources or [])
    store = load_store(epub_path)['patches']
    combined = []
    for member in source_list:
        for patch in store.get(member, ()):
            if patch not in combined:
                combined.append(dict(patch))
    return combined


def store_summary(epub_path):
    data = load_store(epub_path)
    by_section = {member: len(items) for member, items in data['patches'].items() if items}
    return {
        'model': data['model'],
        'done': len(data['done']),
        'done_sections': list(data['done']),
        'fixed_sections': list(by_section.keys()),
        'fixes': sum(by_section.values()),
        'by_section': by_section,
    }


def system_prompt(language='tr'):
    """EPUB OCR/dizgi hatasi duzeltme istemi (pdf_proofread ile ayni kati kurallar)."""
    if language == 'tr':
        return (
            'Sen bir Türkçe e-kitap OCR ve metin düzelticisisin. Verilen bölüm metni taranmış veya dönüştürülmüş '
            'bir Türkçe kitaptan gelmektedir. Metni kelime kelime tara ve YALNIZCA KESİN OCR/tarama/dizgi hatalarını '
            'eksiksiz listele: bozuk harf ve heceler (ör. "herı" -> "hem", "clindeki" -> "elindeki", '
            '"getirccck" -> "getirecek", "oları" -> "olan", "zamanırı" -> "zamanın", "kullanıları" -> "kullanılan", '
            '"Soyguncunurn" -> "Soyguncunun"), yanlış tırnak/ünlem işaretleri (ör. "*Olduğun" -> "“Olduğun", '
            '"orucu! sırasında" -> "orucu sırasında"), kopmuş ya da yapışmış kelimeler ve açık Türkçe harf '
            '(ı/i, ş/s, ğ/g, ç/c, ö/o, ü/u) bozulmaları. '
            'Üsluba, eski kelimelere, özel isimlere, kesme işaretlerine, dipnot işaret ve kısaltmalarına, '
            'çeviri tercihlerine veya geçerli kelimelere DOKUNMA. '
            'Yanıtı YALNIZCA geçerli bir JSON dizisi olarak ver: '
            '[{"wrong": "hatalı parça", "right": "doğru hali"}]. '
            'Her "wrong" metinde aynen geçmeli ve tekil olacak kadar kısa olmalı (1-3 kelime). '
            'Hata yoksa [] döndür. Açıklama yazma.'
        )
    lang_name = (languages.LANGUAGES.get(language) or ('',))[0] or languages.label(language)
    return (
        f'You are a {lang_name} e-book OCR/typo proofreader. The given chapter text comes from a scanned or '
        'converted book. Find ONLY clear OCR/scanning/character errors (garbled letters, broken or merged words, '
        'wrong quote marks). Do NOT touch style, archaic words, proper nouns, apostrophes, phrasing, or valid words. '
        'Respond ONLY with a valid JSON array: [{"wrong": "garbled snippet", "right": "corrected snippet"}]. '
        'Each "wrong" must appear verbatim in the text and be short (1-3 words). '
        'Return [] if there are no errors. No commentary.'
    )


def chunk_text(text, limit=CHUNK_CHARS):
    """Uzun bolum metnini paragraf sinirlarindan en fazla `limit` karakterlik parcalara boler."""
    raw = re.sub(r'\r\n?', '\n', str(text or '')).strip()
    if not raw:
        return []
    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', raw) if p.strip()]
    chunks, current, size = [], [], 0
    for para in paragraphs:
        if len(para) > limit:
            if current:
                chunks.append('\n\n'.join(current))
                current, size = [], 0
            # Cok uzun tek paragrafi cumle/bosluk sinirindan bol
            rest = para
            while len(rest) > limit:
                cut = rest.rfind(' ', 0, limit)
                if cut < limit // 2:
                    cut = limit
                chunks.append(rest[:cut].strip())
                rest = rest[cut:].strip()
            if rest:
                chunks.append(rest)
            continue
        added = len(para) + (2 if current else 0)
        if current and size + added > limit:
            chunks.append('\n\n'.join(current))
            current, size = [], 0
        current.append(para)
        size += len(para) + (2 if len(current) > 1 else 0)
    if current:
        chunks.append('\n\n'.join(current))
    return chunks


def proofread_text(text, language, ask, cancelled=None):
    """Duz metni parcalayip LLM'e gonderir ve yalnizca metinde gercekten eslesen guvenli yamalari dondurur."""
    chunks = chunk_text(text)
    if not chunks:
        return []
    prompt = system_prompt(language)
    found = []
    for piece in chunks:
        if cancelled and cancelled():
            raise Cancelled('EPUB metin düzeltme durduruldu; tamamlanan bölümler kaydedildi.')
        if len(pdf_proofread._LETTERS.findall(piece)) < pdf_proofread.MIN_PAGE_LETTERS:
            continue
        reply = ask(prompt, piece)
        parsed = pdf_proofread.parse_response(reply, default_page=1, valid_pages={1})
        for patch in parsed.get(1, ()):
            if patch['wrong'] in piece and patch not in found:
                found.append(patch)
    return found


def proofread_section(epub_path, sources, language, ask, model='', save=True, cancelled=None):
    """Tek bir bolumun (veya birlestirilmis kaynaklarin) ham metnini LLM ile tarar; [yama] dondurur."""
    import epub_editor
    source_list = [sources] if isinstance(sources, str) else list(sources or [])
    if not source_list:
        return []
    sec = epub_editor.section_content(epub_path, source_list, apply_llm=False)
    patches = proofread_text(sec['text'], language, ask, cancelled=cancelled)
    if save:
        store = load_store(epub_path)
        if model:
            store['model'] = model
        for member in source_list:
            if member not in store['done']:
                store['done'].append(member)
            member_sec = epub_editor.section_content(epub_path, [member], apply_llm=False) if len(source_list) > 1 else sec
            matched = [p for p in patches if p['wrong'] in member_sec['text']]
            if matched:
                store['patches'][member] = matched
            else:
                store['patches'].pop(member, None)
        save_store(epub_path, store)
    return patches


def proofread_book(epub_path, language, ask, model='', progress=None, cancelled=None, log=print):
    """EPUB'daki tum bolumleri LLM ile tarar; yarida kalirsa kaldigi bolumden surer.
    Donen: store_summary(epub_path)."""
    import epub_editor
    info = epub_editor.inspect(epub_path)
    chapters = info['chapters']
    total = len(chapters)
    store = load_store(epub_path)
    if model:
        store['model'] = model
    done_set = set(store['done'])
    prompt = system_prompt(language)

    finished = sum(1 for c in chapters if c['source'] in done_set)
    if progress:
        progress(finished, total, '')

    for chapter in chapters:
        member = chapter['source']
        if member in done_set:
            continue
        if cancelled and cancelled():
            raise Cancelled('EPUB metin düzeltme durduruldu; tamamlanan bölümler kaydedildi.')
        if progress:
            progress(finished, total, chapter['title'])
        sec = epub_editor.section_content(epub_path, [member], apply_llm=False)
        chunks = chunk_text(sec['text'])
        patches = []
        for piece in chunks:
            if cancelled and cancelled():
                raise Cancelled('EPUB metin düzeltme durduruldu; tamamlanan bölümler kaydedildi.')
            if len(pdf_proofread._LETTERS.findall(piece)) < pdf_proofread.MIN_PAGE_LETTERS:
                continue
            reply = ask(prompt, piece)
            parsed = pdf_proofread.parse_response(reply, default_page=1, valid_pages={1})
            for patch in parsed.get(1, ()):
                if patch['wrong'] in piece and patch not in patches:
                    patches.append(patch)
        done_set.add(member)
        store['done'] = list(dict.fromkeys([*store['done'], member]))
        if patches:
            store['patches'][member] = patches
        else:
            store['patches'].pop(member, None)
        save_store(epub_path, store)
        finished += 1
        if progress:
            progress(finished, total, chapter['title'])

    summary = store_summary(epub_path)
    log(f'EPUB metin düzeltme tamamlandı: {summary["fixes"]} düzeltme ({len(summary["fixed_sections"])} bölüm).')
    return summary


def apply_patches_to_xhtml(raw_bytes, member, patches):
    """Yamalari yalnizca <body> icindeki gorunur metin dugumlerine uygular; etiket/nitelik/CSS/resim bozulmaz."""
    if not patches:
        return raw_bytes
    from epub_import import decode_document
    doc = decode_document(raw_bytes, member)
    tokens = _XHTML_TOKEN.split(doc)
    in_body = False
    seen_body = False
    skip_depth = 0
    changed = False
    out = []
    for token in tokens:
        if not token:
            continue
        if token.startswith('<'):
            match = _TAG_NAME.match(token)
            if match:
                closing = bool(match.group(1))
                tag = match.group(2).lower()
                self_closing = token.rstrip().endswith('/>')
                if tag == 'body':
                    if closing:
                        in_body = False
                    elif not self_closing:
                        in_body = seen_body = True
                elif tag in ('script', 'style', 'head'):
                    if closing:
                        skip_depth = max(0, skip_depth - 1)
                    elif not self_closing:
                        skip_depth += 1
            out.append(token)
            continue
        if skip_depth or (seen_body and not in_body):
            out.append(token)
            continue
        plain = html.unescape(token)
        updated, applied = pdf_proofread.apply_patches(plain, patches, trusted=True)
        if applied and updated != plain:
            out.append(html.escape(updated, quote=False))
            changed = True
        else:
            out.append(token)
    if not changed:
        return raw_bytes
    return ''.join(out).encode('utf-8')
