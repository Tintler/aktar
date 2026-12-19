"""PDF'den kitap (F138): taranmis PDF'i okuyup EPUB yapar; sonuc Okuma'ya ya da Kitap Cevir'e gider.

Sayfalar Ayarlar'daki OCR motoruyla okunur (library.vision_reader: Tesseract, OCR modeli ya da gorsel
model). Tesseract secili ise kitabin dili once birkac sayfadan anlasilir ve kitabin tamami tek dille
('tur' ya da 'eng') okunur. Is pencere icindeki bir is parcaciginda calisir; pencere kapaninca durur,
okunan sayfalar <PDF>-pdf/ocr altinda kalir ve bir sonraki sefer kaldigi yerden surer.
"""
from __future__ import annotations

import threading
from pathlib import Path

import documents
import languages
import library
import llm_provider
import pdf_book
import pdf_proofread
from app_core import Client, GracefulStop, keep_loaded, load_config, unload_models


class PdfMixin:
    _pdf_job = None
    _pdf_stop = None
    _pdf_uses_llm = False

    def _pdf_running(self):
        job = self._pdf_job
        return job is not None and job.is_alive()

    def _pdf_llm_running(self):
        return self._pdf_running() and bool(self._pdf_uses_llm)

    def _pdf_stop_tts_if_local(self, cfg):
        if llm_provider.remote(cfg):
            return
        engines = getattr(self, '_engines_cache', None)
        if engines is not None and engines.state != 'idle' and not getattr(engines, '_exporting', False):
            engines.stop_worker()
            engines._set('idle', '')

    def _pdf_run_proofread(self, pdf, work, language, stop, progress, model=''):
        cfg = dict(load_config())
        chosen = str(model or '').strip() or str(cfg.get('model') or '').strip()
        if chosen:
            cfg['model'] = chosen
        self._pdf_stop_tts_if_local(cfg)
        client = Client(cfg, log=self._log)
        loaded = []
        try:
            loaded = keep_loaded(client, [chosen], self._log)
            raw_pages = pdf_book.load_raw_texts(pdf, work)
            skip = pdf_book.edited_pages(work)

            def ask(system, user):
                return client.chat([{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
                                   temperature=0, max_tokens=1500)

            return pdf_proofread.proofread_book(raw_pages, work, language, ask, model=chosen,
                                                skip_pages=skip, progress=progress,
                                                cancelled=stop.is_set if stop else None, log=self._log)
        finally:
            if loaded:
                unload_models(client, loaded)

    def pdf_info(self, path=None):
        """PDF secer (yol verilmezse pencere acilir) ve bilgisini dondurur: sayfa, tahmini baslik/yazar,
        daha once okunan sayfa sayisi."""
        path = path or self._dialog('open_file', 'Taranmış PDF seç', ('PDF (*.pdf)',))
        if not path:
            return None
        pdf = Path(str(path))
        if pdf.suffix.lower() != '.pdf' or not pdf.is_file():
            return {'error': 'PDF dosyası değil: ' + str(path)}
        try:
            count = pdf_book.page_count(pdf)
            title, author = pdf_book.guess_title_author(pdf)
            has_text_layer = pdf_book.has_text_layer(pdf)
        except Exception as error:   # bozuk/sifreli PDF
            return {'error': f'PDF açılamadı: {error}'}
        work = pdf_book.work_dir(pdf)
        read = len({path.name[:4] for path in (work / 'ocr').glob('*.txt')}) if (work / 'ocr').is_dir() else 0
        cfg = load_config()
        engine = documents.ocr_engine(cfg)
        llm = pdf_proofread.store_summary(work)
        return {'path': str(pdf), 'name': pdf.name, 'pages': count, 'read': read, 'title': title, 'author': author,
                'work': str(work), 'engine': documents.READER_NAMES.get(engine, engine),
                'has_text_layer': has_text_layer, 'llm': llm, 'model': str(cfg.get('model') or ''),
                'running': self._pdf_running()}

    def pdf_convert(self, path, title='', author='', target='reading', proofread=False,
                    ignore_text_layer=False, proofread_model=''):
        """Arka planda: sayfalari okur, istege bagli LLM ile OCR hatalarini duzeltir, EPUB yazar.
        Ilerleme 'pdf_progress', sonuc 'pdf_done' olayiyla gelir.
        target: 'reading' (Okuma'ya eklenir) ya da 'books' (Kitap Cevir'de acilir)."""
        if self._pdf_running():
            return {'error': 'Bir PDF zaten okunuyor.'}
        pdf = Path(str(path))
        if not pdf.is_file():
            return {'error': 'PDF bulunamadı: ' + str(path)}
        stop = threading.Event()
        self._pdf_stop = stop
        self._pdf_uses_llm = False

        def emit(stage, done=0, total=0):
            self._emit('pdf_progress', {'path': str(pdf), 'stage': stage, 'done': done, 'total': total})

        def work():
            try:
                cfg = dict(load_config())
                folder = pdf_book.work_dir(pdf)
                visual_flag = folder / 'ocr' / '.visual'
                if ignore_text_layer and not visual_flag.exists():
                    pdf_book.clear_ocr(folder)
                    pdf_proofread.clear_store(folder)
                    visual_flag.parent.mkdir(parents=True, exist_ok=True)
                    visual_flag.write_text('1', encoding='utf-8')
                if documents.ocr_engine(cfg) == 'tesseract':
                    emit('Kitabın dili belirleniyor…')
                    language = pdf_book.sample_language(pdf, library.vision_reader(cfg, self._log))
                    cfg['tesseract_lang'] = languages.tesseract(language)
                    self._log(f'PDF: kitap dili {language}; Tesseract dili {cfg["tesseract_lang"]}.')
                read = library.vision_reader(cfg, self._log)
                texts = pdf_book.read_pages(pdf, folder, read,
                                            lambda done, total: emit('Sayfalar okunuyor', done, total),
                                            stop.is_set, self._log, ignore_text_layer=bool(ignore_text_layer))
                llm_summary = None
                if proofread:
                    self._pdf_uses_llm = True
                    book_lang = pdf_book.load_book(folder).get('language') or pdf_book.detect_language('\n'.join(texts))
                    emit('Dil modeliyle düzeltiliyor', 0, len(texts))
                    llm_summary = self._pdf_run_proofread(
                        pdf, folder, book_lang, stop,
                        lambda done, total: emit('Dil modeliyle düzeltiliyor', done, total),
                        model=proofread_model,
                    )
                    self._pdf_uses_llm = False
                emit('Kitap oluşturuluyor…')
                epub, info = pdf_book.build_epub(pdf, folder, title=title.strip() or None,
                                                 author=author.strip() if author is not None else None, log=self._log)
                result = {'path': str(pdf), 'epub': str(epub), 'target': target, **info,
                          'language_label': languages.label(info.get('language')),
                          'proofread': llm_summary}
                if target == 'reading':
                    added = self.shelf_add([str(epub)])
                    if added and added.get('added'):
                        result['book_id'] = added['added'][0]
                        getattr(self._shelf(), '_cache', {}).pop(result['book_id'], None)   # yeniden uretildiyse
                self._emit('pdf_done', result)
            except (GracefulStop, pdf_proofread.Cancelled) as error:
                self._emit('pdf_done', {'path': str(pdf), 'cancelled': True, 'error': str(error)})
            except Exception as error:
                self._log(f'HATA: PDF okunamadı: {error}')
                self._emit('pdf_done', {'path': str(pdf), 'error': str(error)})
            finally:
                self._pdf_uses_llm = False

        self._pdf_job = threading.Thread(target=work, name='aktar-pdf-book', daemon=True)
        self._pdf_job.start()
        return {'started': True}

    # ------------------------------------------------------------------ gozden gecirme
    def _pdf_work(self, path):
        return pdf_book.resolve_source(path)

    def _pdf_label(self, pdf, work, raw_path):
        if pdf is not None:
            return str(pdf), pdf.name
        return str(raw_path), work.name

    def _pdf_call(self, action):
        try:
            return action()
        except (ValueError, OSError, KeyError) as error:
            return {'error': str(error)}

    def pdf_review(self, path, redetect=False):
        """Gozden gecirme ozeti: kitap bilgisi, bolumler, uyarilar, duzeltilen sayfalar. redetect: bolumleri
        otomatik yeniden bul (kayitli duzenlemeler silinir)."""
        def run():
            pdf, work = self._pdf_work(path)
            if self._pdf_running():
                raise ValueError('PDF okunurken gözden geçirilemez; okuma bitince açın.')
            key_path, name = self._pdf_label(pdf, work, path)
            return dict(pdf_book.review(pdf, work, self._log, bool(redetect)), path=key_path, name=name)
        return self._pdf_call(run)

    def pdf_page(self, path, page):
        def run():
            pdf, work = self._pdf_work(path)
            return pdf_book.page_view(pdf, work, int(page))
        return self._pdf_call(run)

    def pdf_save_page(self, path, page, text):
        def run():
            pdf, work = self._pdf_work(path)
            if str(text).strip() == pdf_book.ocr_text(work, int(page)).strip():
                pdf_book.revert_page(work, int(page))     # OCR'in aynisi: duzeltme tutulmaz
            else:
                pdf_book.save_page(work, int(page), str(text))
            return pdf_book.page_view(pdf, work, int(page))
        return self._pdf_call(run)

    def pdf_revert_page(self, path, page):
        def run():
            pdf, work = self._pdf_work(path)
            pdf_book.revert_page(work, int(page))
            return pdf_book.page_view(pdf, work, int(page))
        return self._pdf_call(run)

    def pdf_save_structure(self, path, data):
        """Kitap adi, yazar, dil ve bolum sinirlarini kaydeder (kitap.json); ozeti dondurur."""
        def run():
            pdf, work = self._pdf_work(path)
            pdf_book.save_book(work, dict(data or {}, auto=False))
            key_path, name = self._pdf_label(pdf, work, path)
            return dict(pdf_book.review(pdf, work, self._log), path=key_path, name=name)
        return self._pdf_call(run)

    def pdf_rebuild(self, path, target='reading'):
        """Duzeltmelerle EPUB'u yeniden yazar (OCR yapilmaz). Okuma'daki kitap yerinde guncellenir."""
        def run():
            pdf, work = self._pdf_work(path)
            epub, info = pdf_book.build_epub(pdf, work, log=self._log)
            key_path, _name = self._pdf_label(pdf, work, path)
            result = {'path': key_path, 'epub': str(epub), 'target': target, **info}
            if target == 'reading':
                added = self.shelf_add([str(epub)])
                if added and added.get('added'):
                    result['book_id'] = added['added'][0]
                    self._shelf().refresh(result['book_id'])   # eski bolumler ve ustveri guncellensin
                    self._emit('shelf', {'books': self._shelf().list(), 'added': [], 'errors': []})
            return result
        return self._pdf_call(run)

    def pdf_proofread(self, path, model=''):
        """Gozden gecirmeden tum kitabi dil modeliyle duzeltir (kaldigi yerden surer).
        Olay: 'pdf_proofread' ({path, done, total} / {path, finished, summary, proofread})."""
        if self._pdf_running():
            return {'error': 'Bir PDF işlemi zaten çalışıyor.'}
        try:
            pdf, work = self._pdf_work(path)
        except ValueError as error:
            return {'error': str(error)}
        key_path, name = self._pdf_label(pdf, work, path)
        stop = threading.Event()
        self._pdf_stop = stop
        self._pdf_uses_llm = True

        def run():
            try:
                book = pdf_book.load_book(work)
                raw = pdf_book.load_raw_texts(pdf, work)
                language = book.get('language') or pdf_book.detect_language('\n'.join(raw))
                self._emit('pdf_proofread', {'path': key_path, 'done': 0, 'total': len(raw)})
                summary_llm = self._pdf_run_proofread(
                    pdf, work, language, stop,
                    lambda done, total: self._emit('pdf_proofread', {'path': key_path, 'done': done, 'total': total}),
                    model=model,
                )
                pdf_book.invalidate_cache(work)
                review_data = dict(pdf_book.review(pdf, work, self._log), path=key_path, name=name)
                self._emit('pdf_proofread', {'path': key_path, 'finished': True,
                                             'summary': review_data, 'proofread': summary_llm})
            except pdf_proofread.Cancelled as error:
                pdf_book.invalidate_cache(work)
                review_data = dict(pdf_book.review(pdf, work, self._log), path=key_path, name=name)
                self._emit('pdf_proofread', {'path': key_path, 'finished': True, 'cancelled': True,
                                             'error': str(error), 'summary': review_data,
                                             'proofread': pdf_proofread.store_summary(work)})
            except Exception as error:
                self._log(f'HATA: PDF OCR düzeltme yapılamadı: {error}')
                self._emit('pdf_proofread', {'path': key_path, 'finished': True, 'error': str(error)})
            finally:
                self._pdf_uses_llm = False

        self._pdf_job = threading.Thread(target=run, name='aktar-pdf-proofread', daemon=True)
        self._pdf_job.start()
        return {'started': True}

    def pdf_proofread_page(self, path, page, model=''):
        """Tek sayfa icin dil modeliyle OCR duzeltmesi; guncel sayfa gorunumunu dondurur."""
        if self._pdf_running():
            return {'error': 'PDF işlemi sürerken tek sayfa düzeltilemez.'}

        def run():
            pdf, work = self._pdf_work(path)
            number = int(page)
            book = pdf_book.load_book(work)
            cfg = dict(load_config())
            chosen = str(model or '').strip() or str(cfg.get('model') or '').strip()
            if chosen:
                cfg['model'] = chosen
            self._pdf_stop_tts_if_local(cfg)
            client = Client(cfg, log=self._log)
            loaded = []
            try:
                loaded = keep_loaded(client, [chosen], self._log)
                edited = pdf_book.edit_path(work, number).exists()
                texts = pdf_book.load_texts(pdf, work) if edited else pdf_book.load_raw_texts(pdf, work)
                language = book.get('language') or pdf_book.detect_language('\n'.join(texts))

                def ask(system, user):
                    return client.chat([{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
                                       temperature=0, max_tokens=1500)

                if edited:
                    patches = pdf_proofread.proofread_page(texts, number, language, ask, work=None, model=chosen)
                    if patches:
                        updated, applied = pdf_proofread.apply_patches(texts[number - 1], patches)
                        if applied:
                            pdf_book.save_page(work, number, updated)
                        patches = applied
                else:
                    patches = pdf_proofread.proofread_page(texts, number, language, ask, work=work, model=chosen)
                    pdf_book.invalidate_cache(work)
            finally:
                if loaded:
                    unload_models(client, loaded)
            return {'view': pdf_book.page_view(pdf, work, number), 'patches': patches,
                    'llm': pdf_proofread.store_summary(work)}

        try:
            return run()
        except (ValueError, OSError, KeyError, RuntimeError) as error:
            return {'error': str(error)}

    def pdf_proofread_clear(self, path, page=None):
        """LLM OCR duzeltmelerini kaldirir (page verilirse yalnizca o sayfa, None ise tum kitap)."""
        if self._pdf_running():
            return {'error': 'PDF işlemi sürerken düzeltmeler silinemez.'}

        def run():
            pdf, work = self._pdf_work(path)
            pdf_proofread.clear_store(work, None if page is None else int(page))
            pdf_book.invalidate_cache(work)
            key_path, name = self._pdf_label(pdf, work, path)
            result = {'summary': dict(pdf_book.review(pdf, work, self._log), path=key_path, name=name)}
            if page is not None:
                result['view'] = pdf_book.page_view(pdf, work, int(page))
            return result
        return self._pdf_call(run)

    def pdf_cancel(self):
        stop = self._pdf_stop
        if stop is not None:
            stop.set()
        return True

    def _stop_pdf_for_close(self):
        if self._pdf_running():
            self.pdf_cancel()
            self._pdf_job.join(5)
