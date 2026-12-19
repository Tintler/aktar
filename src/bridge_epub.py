"""Mevcut EPUB dosyalarini sonradan duzenleme (F248) ve LLM ile metin duzeltme (F250) koprusu."""
from __future__ import annotations

from pathlib import Path
import threading
import zipfile

from app_core import Client, keep_loaded, load_config, unload_models
import epub_editor
import epub_proofread
import llm_provider
import pdf_proofread


def _error(error):
    return {'error': str(error)}


class EpubEditorMixin:
    _epub_proofread_job = None
    _epub_proofread_stop = None

    def _epub_proofread_running(self):
        job = self._epub_proofread_job
        return job is not None and job.is_alive()

    def _epub_stop_tts_if_local(self, cfg):
        if llm_provider.remote(cfg):
            return
        engines = getattr(self, '_engines_cache', None)
        if engines is not None and engines.state != 'idle' and not getattr(engines, '_exporting', False):
            engines.stop_worker()
            engines._set('idle', '')

    def _epub_call(self, action):
        try:
            return action()
        except (ValueError, OSError, KeyError, zipfile.BadZipFile) as error:
            return _error(error)

    def epub_edit_open(self, path=None):
        """EPUB dosyasini duzenleyici icin acar (yol verilmezse dosya secim penceresi acilir)."""
        path = path or self._dialog('open_file', 'Düzenlenecek EPUB seç', ('EPUB (*.epub)',))
        if not path:
            return None
        return self._epub_call(lambda: epub_editor.inspect(path))

    def epub_edit_section(self, path, sources):
        """Secili bolumun (veya birlestirilmis bolumlerin) duzenlenebilir metnini ve paragraflarini dondurur."""
        return self._epub_call(lambda: epub_editor.section_content(path, sources))

    def epub_edit_save(self, path, data):
        """Duzenlemeleri EPUB dosyasina yazar; kitapliktaysa onbellegi ve ustveriyi yeniler."""
        if self._epub_proofread_running():
            return _error('Metin düzeltme sürerken EPUB kaydedilemez; önce durdurun.')

        def run():
            updated = epub_editor.save(path, data or {})
            shelf = self._shelf()
            book_id = shelf.refresh(updated['path'])
            if book_id:
                self._emit('shelf', {'books': shelf.list(), 'added': [], 'errors': []})
            return {'summary': updated, 'book_id': book_id}
        return self._epub_call(run)

    # ------------------------------------------------------------------ LLM metin duzeltme (F250)
    def epub_proofread(self, path, model=''):
        """EPUB'daki tum bolumleri arka planda dil modeliyle tarar (kaldigi bolumden surer).
        Olay: 'epub_proofread' ({path, title, done, total, current} / {path, finished, summary, proofread})."""
        if self._epub_proofread_running():
            return _error('Bir EPUB metin düzeltme işi zaten çalışıyor.')
        try:
            info = epub_editor.inspect(path)
        except (ValueError, OSError, KeyError, zipfile.BadZipFile) as error:
            return _error(error)
        key_path = info['path']
        book_title = info['title']
        language = info['language']
        total = len(info['chapters'])
        stop = threading.Event()
        self._epub_proofread_stop = stop

        def run():
            cfg = dict(load_config())
            chosen = str(model or '').strip() or str(cfg.get('model') or '').strip()
            if chosen:
                cfg['model'] = chosen
            loaded = []
            client = None
            try:
                self._epub_stop_tts_if_local(cfg)
                client = Client(cfg, log=self._log)
                loaded = keep_loaded(client, [chosen], self._log)

                def ask(system, user):
                    return client.chat(
                        [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
                        temperature=0, max_tokens=1500,
                    )

                def progress(done, total_count, current=''):
                    self._emit('epub_proofread', {
                        'path': key_path, 'title': book_title,
                        'done': done, 'total': total_count, 'current': current,
                    })

                progress(info['llm'].get('done', 0), total, '')
                summary_llm = epub_proofread.proofread_book(
                    key_path, language, ask, model=chosen,
                    progress=progress, cancelled=stop.is_set, log=self._log,
                )
                refreshed = epub_editor.inspect(key_path)
                self._emit('epub_proofread', {
                    'path': key_path, 'title': book_title, 'finished': True,
                    'summary': refreshed, 'proofread': summary_llm,
                })
            except epub_proofread.Cancelled as error:
                refreshed = epub_editor.inspect(key_path)
                self._emit('epub_proofread', {
                    'path': key_path, 'title': book_title, 'finished': True, 'cancelled': True,
                    'error': str(error), 'summary': refreshed,
                    'proofread': epub_proofread.store_summary(key_path),
                })
            except Exception as error:
                self._log(f'HATA: EPUB metin düzeltme yapılamadı: {error}')
                self._emit('epub_proofread', {
                    'path': key_path, 'title': book_title, 'finished': True, 'error': str(error),
                })
            finally:
                if loaded and client is not None:
                    unload_models(client, loaded)

        self._epub_proofread_job = threading.Thread(target=run, name='aktar-epub-proofread', daemon=True)
        self._epub_proofread_job.start()
        return {'started': True, 'path': key_path, 'title': book_title, 'total': total}

    def epub_proofread_section(self, path, sources, model='', edited_text=None):
        """Secili bolum icin dil modeliyle metin duzeltmesi; guncel bolum gorunumunu dondurur."""
        if self._epub_proofread_running():
            return _error('Kitap düzeltmesi sürerken tek bölüm düzeltilemez.')

        def run():
            info = epub_editor.inspect(path)
            key_path = info['path']
            language = info['language']
            cfg = dict(load_config())
            chosen = str(model or '').strip() or str(cfg.get('model') or '').strip()
            if chosen:
                cfg['model'] = chosen
            self._epub_stop_tts_if_local(cfg)
            client = Client(cfg, log=self._log)
            loaded = []
            try:
                loaded = keep_loaded(client, [chosen], self._log)

                def ask(system, user):
                    return client.chat(
                        [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
                        temperature=0, max_tokens=1500,
                    )

                if edited_text is not None:
                    patches = epub_proofread.proofread_text(str(edited_text), language, ask)
                    updated, applied = pdf_proofread.apply_patches(str(edited_text), patches, trusted=True)
                    return {'text': updated, 'patches': applied, 'llm': epub_proofread.store_summary(key_path)}
                patches = epub_proofread.proofread_section(key_path, sources, language, ask, model=chosen, save=True)
            finally:
                if loaded:
                    unload_models(client, loaded)
            return {
                'view': epub_editor.section_content(key_path, sources),
                'patches': patches,
                'llm': epub_proofread.store_summary(key_path),
            }

        try:
            return run()
        except (ValueError, OSError, KeyError, RuntimeError, zipfile.BadZipFile) as error:
            return _error(error)

    def epub_proofread_clear(self, path, sources=None):
        """EPUB LLM metin duzeltmelerini kaldirir (sources=None tum kitap, liste ise o bolum)."""
        if self._epub_proofread_running():
            return _error('Metin düzeltme sürerken düzeltmeler silinemez.')

        def run():
            resolved = str(Path(path).resolve()) if Path(path).exists() else str(path)
            epub_proofread.clear_store(resolved, sources)
            result = {'summary': epub_editor.inspect(resolved)}
            if sources:
                result['view'] = epub_editor.section_content(resolved, sources)
            return result
        return self._epub_call(run)

    def epub_proofread_cancel(self):
        stop = self._epub_proofread_stop
        if stop is not None:
            stop.set()
        return True

    def _stop_epub_for_close(self):
        if self._epub_proofread_running():
            self.epub_proofread_cancel()
            self._epub_proofread_job.join(5)
