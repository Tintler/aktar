"""PDF OCR metnini dil modeliyle koruyuculu duzeltme (F246).

Tum sayfayi yeniden yazdirmak yerine yalnizca kesin OCR/tarama hatalarini kisa JSON yamalari
([{"page", "wrong", "right"}]) olarak ister. Avantajlari:
- Hiz: sayfa basina yalnizca ~30-60 cikti token'i (tam yeniden yazimdan 4-5 kat hizli).
- Guvenlik: cumle yeniden yazma, ozetleme, dipnot/satir silme yapisal olarak engellenir;
  her yama harf benzerligi, uzunluk ve kelime sayisi süzgecinden gecer.
- Geri alinabilirlik: ham OCR ciktilari (ocr/) degismez; yamalar <PDF>-pdf/duzeltme-llm.json
  icinde saklanir ve yarida kalirsa kaldigi sayfadan surer.
"""
from __future__ import annotations

import functools
import json
import re
import threading
from difflib import SequenceMatcher
from pathlib import Path

import languages

STORE_FILE = 'duzeltme-llm.json'
STORE_VERSION = 1
BATCH_CHARS = 4500          # tek istekte gonderilecek en fazla karakter (~2-3 sayfa)
MAX_BATCH_PAGES = 4         # tek istekte en fazla sayfa
MIN_PAGE_LETTERS = 20       # bundan az harfli sayfa (bos/kapak/sayfa no) modele gitmez
MAX_PATCH_WORDS = 5         # daha uzun yama cumle yeniden yazimidir -> red
MAX_PATCH_CHARS = 60
MIN_SIMILARITY = 0.55       # OCR sekil normalizasyonu ile benzerlik esigi

# OCR'in sik karistirdigi goruntu benzerlikleri (yalnizca süzgec benzerlik hesabinda)
_OCR_PAIRS = (
    ('rn', 'm'),
    ('rı', 'm'),
    ('ri', 'm'),
    ('cl', 'd'),
    ('vv', 'w'),
    ('ii', 'u'),
    ('ıı', 'n'),
    ('nn', 'm'),
)
_OCR_CHARS = str.maketrans({
    'ı': 'i', 'İ': 'i', 'I': 'i', 'l': 'i', '1': 'i', '|': 'i',
    'ğ': 'g', 'ş': 's', 'ç': 'c', 'ö': 'o', 'ü': 'u', 'â': 'a', 'î': 'i', 'û': 'u',
    '0': 'o', '5': 's', '8': 'b', 'q': 'g',
    '“': '"', '”': '"', '‘': "'", '’': "'", '«': '"', '»': '"', '*': '"',
})
_APOSTROPHE = re.compile(r"['’`´]")
_FOOTNOTE_TAG = re.compile(r'(?:^|[\s(])[-–—]?\s*(?:ç\.?n\.?|y\.?h\.?n\.?|e\.?n\.?|y\.?n\.?|ed\.?|çev\.?|haz\.?)(?:[\s).]|$)', re.I)
_LETTERS = re.compile(r'[^\W\d_]')
_HYPHEN_SPLIT = re.compile(r'(\w+)-\s*\n\s*(\w+)')
_PAGE_MARKER = re.compile(r'^=== SAYFA (\d+) ===$', re.M)


class Cancelled(Exception):
    """Kullanici duzeltme isini durdurdu; tamamlanan sayfalar saklandi."""


def _ocr_norm(text):
    value = str(text).casefold().translate(_OCR_CHARS)
    for src, dst in _OCR_PAIRS:
        value = value.replace(src, dst)
    return re.sub(r'\s+', ' ', value).strip()


def _only_apostrophe_diff(wrong, right):
    """Yalnizca kesme isareti ekleyip/cikaran degisiklik (orn. 'Şehit'imiz' -> 'Şehitimiz') OCR hatasi degildir."""
    return _APOSTROPHE.sub('', wrong) == _APOSTROPHE.sub('', right)


def validate_patch(wrong, right):
    """Tek bir OCR yamasini guvenlik suzgecinden gecirir. Gecerliyse {'wrong', 'right'}, degilse None."""
    if not isinstance(wrong, str) or not isinstance(right, str):
        return None
    wrong = wrong.strip()
    right = right.strip()
    if not wrong or not right or wrong == right:
        return None
    if '\n' in wrong or '\n' in right:
        return None
    if len(wrong) > MAX_PATCH_CHARS or len(right) > MAX_PATCH_CHARS:
        return None
    w_words = wrong.split()
    r_words = right.split()
    if len(w_words) > MAX_PATCH_WORDS or len(r_words) > MAX_PATCH_WORDS:
        return None
    if abs(len(w_words) - len(r_words)) > 1:
        return None
    if abs(len(right) - len(wrong)) > max(3, int(len(wrong) * 0.35)):
        return None
    if _only_apostrophe_diff(wrong, right):
        return None
    if _FOOTNOTE_TAG.search(wrong):
        return None
    # Dogrudan ya da OCR goruntu benzerligiyle yakin olmali; baska kelimeye cevirmeyi reddet.
    raw_ratio = SequenceMatcher(None, wrong.casefold(), right.casefold()).ratio()
    norm_ratio = SequenceMatcher(None, _ocr_norm(wrong), _ocr_norm(right)).ratio()
    if max(raw_ratio, norm_ratio) < MIN_SIMILARITY:
        return None
    # Baska anlamsal kelimeye donusum engeli: uzun kelimelerde (6+ harf) ham benzerlik de makul olmali.
    if len(wrong) >= 6 and raw_ratio < 0.50 and norm_ratio < 0.72:
        return None
    return {'wrong': wrong, 'right': right}


@functools.lru_cache(maxsize=2048)
def _hyphen_pattern(phrase):
    """'zamanırı' icin ham OCR metninde 'za-\\nmanırı' gibi satir sonu tireli halini de yakalayan regex."""
    # Her karakter arasina istege bagli '-\\s*\\n\\s*' izin ver (yalnizca harf-harf gecisinde).
    parts = []
    for index, ch in enumerate(phrase):
        if index > 0 and phrase[index - 1].isalpha() and ch.isalpha():
            parts.append(r'(?:-\s*\n\s*)?')
        elif ch == ' ':
            parts.append(r'\s+')
            continue
        parts.append(re.escape(ch))
    return re.compile(''.join(parts))


def _matches_in_text(text, wrong):
    """wrong metinde birebir ya da satir sonu tireli haliyle geciyor mu."""
    if wrong in text:
        return True
    return bool(_hyphen_pattern(wrong).search(text))


def apply_patches(text, patches, trusted=False):
    """Onayli yamalari bir sayfanin ham metnine uygular; (yeni metin, uygulanan yamalar).
    trusted=True ise yamalar onceden validate_patch'ten gecmistir (load_store ciktisi)."""
    if not text or not patches:
        return text, []
    current = text
    applied = []
    for item in patches:
        if not isinstance(item, dict):
            continue
        if trusted:
            wrong, right = item.get('wrong'), item.get('right')
            if not wrong or not right:
                continue
            checked = {'wrong': wrong, 'right': right}
        else:
            checked = validate_patch(item.get('wrong'), item.get('right'))
            if not checked:
                continue
            wrong, right = checked['wrong'], checked['right']
        if wrong in current:
            current = current.replace(wrong, right)
            applied.append(checked)
            continue
        pattern = _hyphen_pattern(wrong)
        updated, count = pattern.subn(lambda _m, rep=right: rep, current)
        if count:
            current = updated
            applied.append(checked)
    return current, applied


def system_prompt(language='tr', multi_page=True):
    """OCR duzeltme sistem istemi (kitabin diline gore)."""
    if language == 'tr':
        page_rule = ('Metin === SAYFA N === basliklariyla sayfalara ayrilmistir. Her hata icin sayfa numarasini '
                     '("page": N) yaz. ' if multi_page else '')
        return (
            'Sen bir Türkçe kitap OCR düzelticisisin. Verilen metin taranmış bir Türkçe kitaptan OCR ile okunmuştur. '
            'Metni kelime kelime tara ve YALNIZCA KESİN OCR/tarama hatalarını eksiksiz listele: bozuk harf ve heceler '
            '(ör. "herı" -> "hem", "clindeki" -> "elindeki", "getirccck" -> "getirecek", "oları" -> "olan", '
            '"zamanırı" -> "zamanın", "Soyguncunurn" -> "Soyguncunun"), yanlış tırnak/ünlem işaretleri '
            '(ör. "*Olduğun" -> "“Olduğun", "orucu! sırasında" -> "orucu sırasında"), kopmuş ya da yapışmış kelimeler '
            've açık Türkçe harf (ı/i, ş/s, ğ/g, ç/c, ö/o, ü/u) bozulmaları. '
            'Üsluba, eski kelimelere, özel isimlere, kesme işaretlerine, dipnot işaret ve kısaltmalarına, '
            'çeviri tercihlerine veya geçerli kelimelere DOKUNMA. '
            + page_rule
            + 'Yanıtı YALNIZCA geçerli bir JSON dizisi olarak ver: '
            + ('[{"page": 10, "wrong": "hatalı parça", "right": "doğru hali"}]. '
               if multi_page else '[{"wrong": "hatalı parça", "right": "doğru hali"}]. ')
            + 'Her "wrong" metinde aynen geçmeli ve tekil olacak kadar kısa olmalı (1-3 kelime). '
            + 'Hata yoksa [] döndür. Açıklama yazma.'
        )
    lang_name = (languages.LANGUAGES.get(language) or ('',))[0] or languages.label(language)
    page_rule = ('The text is split into pages marked === SAYFA N ===. Include "page": N for each fix. '
                 if multi_page else '')
    return (
        f'You are a {lang_name} book OCR proofreader. The given text was extracted from a scanned book via OCR. '
        'Find ONLY clear OCR/scanning errors (garbled letters, broken or merged words, wrong quote marks). '
        'Do NOT touch style, archaic words, proper nouns, apostrophes, phrasing, or valid words. '
        + page_rule
        + 'Respond ONLY with a valid JSON array: '
        + ('[{"page": 10, "wrong": "garbled snippet", "right": "corrected snippet"}]. '
           if multi_page else '[{"wrong": "garbled snippet", "right": "corrected snippet"}]. ')
        + 'Each "wrong" must appear verbatim in the text and be short (1-3 words). '
        + 'Return [] if there are no errors. No commentary.'
    )


def parse_response(raw, default_page=None, valid_pages=None):
    """Model yanitindan JSON yama listesi cikarir: {sayfa: [{'wrong', 'right'}]}."""
    text = str(raw or '').strip()
    if not text:
        return {}
    # Dusunme bloklarini ve markdown kod citlerini temizle
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.S | re.I).strip()
    fence = re.search(r'```(?:json)?\s*(\[.*?\])\s*```', text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find('['), text.rfind(']')
        if start >= 0 and end > start:
            text = text[start:end + 1]
    try:
        items = json.loads(text)
    except ValueError:
        # Tek bir bozuk JSON ogesi tum yigini cope atmasin: saglam {...} nesnelerini tek tek kurtar.
        items = []
        for match in re.finditer(r'\{[^{}]*\}', text):
            try:
                obj = json.loads(match.group(0))
            except ValueError:
                continue
            if isinstance(obj, dict):
                items.append(obj)
    if not isinstance(items, list):
        return {}
    by_page = {}
    allowed = set(valid_pages) if valid_pages is not None else None
    for item in items:
        if not isinstance(item, dict):
            continue
        checked = validate_patch(item.get('wrong'), item.get('right'))
        if not checked:
            continue
        page = item.get('page', default_page)
        try:
            page = int(page)
        except (TypeError, ValueError):
            if default_page is None:
                continue
            page = int(default_page)
        if allowed is not None and page not in allowed:
            continue
        bucket = by_page.setdefault(page, [])
        if checked not in bucket:
            bucket.append(checked)
    return by_page


# ---------------------------------------------------------------------- onbellek
_STORE_LOCK = threading.RLock()
_STORE_CACHE = {}           # str(path) -> (mtime_ns, size, parsed_dict)
_STORE_CACHE_LIMIT = 8


def store_path(work):
    return Path(work) / STORE_FILE


def _copy_store(data):
    return {
        'version': STORE_VERSION,
        'model': data['model'],
        'done': list(data['done']),
        'patches': {k: [dict(p) for p in v] for k, v in data['patches'].items()},
    }


def _read_store_cached(work):
    """duzeltme-llm.json dosyasini (mtime_ns, size) anahtariyla bellekte tutar (salt okunur kullanim icin)."""
    empty = {'version': STORE_VERSION, 'model': '', 'done': [], 'patches': {}}
    path = store_path(work)
    try:
        stat = path.stat()
    except OSError:
        with _STORE_LOCK:
            _STORE_CACHE.pop(str(path), None)
        return empty
    sig = (stat.st_mtime_ns, stat.st_size)
    cache_key = str(path)
    with _STORE_LOCK:
        hit = _STORE_CACHE.get(cache_key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    try:
        data = json.loads(path.read_bytes().decode('utf-8'))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    done = sorted({int(p) for p in (data.get('done') or []) if str(p).isdigit()})
    raw_patches = data.get('patches') if isinstance(data.get('patches'), dict) else {}
    patches = {}
    for key, items in raw_patches.items():
        if not str(key).isdigit() or not isinstance(items, list):
            continue
        valid = [checked for item in items if isinstance(item, dict)
                 and (checked := validate_patch(item.get('wrong'), item.get('right')))]
        if valid:
            patches[str(int(key))] = valid
    parsed = {'version': STORE_VERSION, 'model': str(data.get('model') or ''), 'done': done, 'patches': patches}
    with _STORE_LOCK:
        if len(_STORE_CACHE) >= _STORE_CACHE_LIMIT:
            _STORE_CACHE.pop(next(iter(_STORE_CACHE)))
        _STORE_CACHE[cache_key] = (sig, parsed)
    return parsed


def load_store(work):
    """{'version': 1, 'model': str, 'done': [int], 'patches': {'10': [{'wrong', 'right'}]}}."""
    return _copy_store(_read_store_cached(work))


def save_store(work, data):
    path = store_path(work)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        'version': STORE_VERSION,
        'model': str(data.get('model') or ''),
        'done': sorted({int(p) for p in (data.get('done') or [])}),
        'patches': {str(int(k)): v for k, v in (data.get('patches') or {}).items() if v},
    }
    temp = path.with_suffix('.tmp')
    temp.write_bytes(json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'))
    temp.replace(path)
    with _STORE_LOCK:
        _STORE_CACHE.pop(str(path), None)
    return payload


def clear_store(work, page=None):
    """page=None ise tum LLM duzeltmesini siler; page verilirse yalnizca o sayfanin yamalarini kaldirir."""
    path = store_path(work)
    if page is None:
        path.unlink(missing_ok=True)
        with _STORE_LOCK:
            _STORE_CACHE.pop(str(path), None)
        return {'version': STORE_VERSION, 'model': '', 'done': [], 'patches': {}}
    page = int(page)
    data = load_store(work)
    data['done'] = [p for p in data['done'] if p != page]
    data['patches'].pop(str(page), None)
    if not data['done'] and not data['patches']:
        path.unlink(missing_ok=True)
        with _STORE_LOCK:
            _STORE_CACHE.pop(str(path), None)
        return data
    return save_store(work, data)


def page_patches(work, page):
    return [dict(p) for p in _read_store_cached(work)['patches'].get(str(int(page)), ())]


def store_summary(work):
    data = _read_store_cached(work)
    pages = sorted(int(k) for k in data['patches'])
    total = sum(len(v) for v in data['patches'].values())
    return {'model': data['model'], 'done': len(data['done']), 'fixed_pages': pages, 'fixes': total}


# ---------------------------------------------------------------------- duzeltme akisi
def _prepare_for_llm(raw_pages, language):
    """Her sayfanin metnini LLM'in kolay okuyacagi sekilde (ust/alt bilgisiz, tire birlesmis) hazirlar."""
    import pdf_book
    blocks = pdf_book.strip_running([pdf_book._blocks(text) for text in raw_pages])
    vocabulary = pdf_book._vocabulary(blocks)
    return ['\n\n'.join(pdf_book.dehyphenate(p, language, vocabulary) for p in page) for page in blocks]


def _batches(items, limit=BATCH_CHARS, max_pages=MAX_BATCH_PAGES):
    """[(sayfa_no, temiz_metin)] -> yigin listesi."""
    groups, current, chars = [], [], 0
    for page, text in items:
        size = len(text) + 24
        if current and (chars + size > limit or len(current) >= max_pages):
            groups.append(current)
            current, chars = [], 0
        current.append((page, text))
        chars += size
    if current:
        groups.append(current)
    return groups


def _filter_to_raw(raw_text, patches):
    """Yalnizca sayfanin ham metninde gercekten eslesen (birebir ya da tireli) yamalari tutar."""
    return [patch for patch in patches if _matches_in_text(raw_text, patch['wrong'])]


def proofread_page(raw_pages, page, language, ask, work=None, model=''):
    """Tek sayfa icin LLM OCR duzeltmesi; work verilirse duzeltme-llm.json guncellenir. Donen: [yama]."""
    page = int(page)
    if not 1 <= page <= len(raw_pages):
        raise ValueError('Sayfa bulunamadı.')
    prepared = _prepare_for_llm(raw_pages, language)[page - 1]
    raw = raw_pages[page - 1]
    patches = []
    if len(_LETTERS.findall(prepared)) >= MIN_PAGE_LETTERS:
        reply = ask(system_prompt(language, multi_page=False), prepared)
        parsed = parse_response(reply, default_page=page, valid_pages={page})
        patches = _filter_to_raw(raw, parsed.get(page, []))
    if work is not None:
        store = load_store(work)
        if model:
            store['model'] = model
        if page not in store['done']:
            store['done'].append(page)
        if patches:
            store['patches'][str(page)] = patches
        else:
            store['patches'].pop(str(page), None)
        save_store(work, store)
    return patches


def proofread_book(raw_pages, work, language, ask, model='', skip_pages=(), progress=None, cancelled=None, log=print):
    """Tum kitabi yiginlar halinde LLM ile tarar; yarida kalirsa kaldigi sayfadan surer.
    skip_pages: elle duzeltilmis sayfalar (bunlara dokunulmaz).
    Donen: store_summary(work)."""
    total = len(raw_pages)
    store = load_store(work)
    if model:
        store['model'] = model
    done_set = set(store['done'])
    skip_set = {int(p) for p in skip_pages}
    prepared = _prepare_for_llm(raw_pages, language)

    # Bos/cok kisa veya elle duzeltilmis sayfalar modele gitmeden tamamlandi sayilir.
    todo = []
    changed = False
    for page in range(1, total + 1):
        if page in done_set:
            continue
        if page in skip_set or len(_LETTERS.findall(prepared[page - 1])) < MIN_PAGE_LETTERS:
            done_set.add(page)
            changed = True
        else:
            todo.append((page, prepared[page - 1]))
    if changed:
        store['done'] = sorted(done_set)
        save_store(work, store)

    finished = len(done_set)
    if progress:
        progress(finished, total)

    for batch in _batches(todo):
        if cancelled and cancelled():
            raise Cancelled('OCR düzeltme durduruldu; tamamlanan sayfalar kaydedildi.')
        multi = len(batch) > 1
        if multi:
            user = '\n\n'.join(f'=== SAYFA {page} ===\n{text}' for page, text in batch)
            default_page = None
        else:
            user = batch[0][1]
            default_page = batch[0][0]
        valid_pages = {page for page, _text in batch}
        reply = ask(system_prompt(language, multi_page=multi), user)
        parsed = parse_response(reply, default_page=default_page, valid_pages=valid_pages)
        # Cok sayfali yiginda model sayfa numarasini bir yana kaydirdiysa ham metinden dogru sayfaya yerlestir.
        unmatched = []
        if multi:
            for page, items in list(parsed.items()):
                kept = _filter_to_raw(raw_pages[page - 1], items)
                dropped = [item for item in items if item not in kept]
                parsed[page] = kept
                unmatched.extend(dropped)
            for item in unmatched:
                owners = [p for p, _t in batch if _matches_in_text(raw_pages[p - 1], item['wrong'])]
                if len(owners) == 1:
                    bucket = parsed.setdefault(owners[0], [])
                    if item not in bucket:
                        bucket.append(item)
        for page, _text in batch:
            patches = _filter_to_raw(raw_pages[page - 1], parsed.get(page, []))
            if patches:
                store['patches'][str(page)] = patches
            else:
                store['patches'].pop(str(page), None)
            done_set.add(page)
        store['done'] = sorted(done_set)
        save_store(work, store)
        finished = len(done_set)
        if progress:
            progress(finished, total)

    summary = store_summary(work)
    log(f'PDF OCR düzeltme tamamlandı: {summary["fixes"]} düzeltme ({len(summary["fixed_pages"])} sayfa).')
    return summary
