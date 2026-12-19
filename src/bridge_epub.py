"""Mevcut EPUB dosyalarini sonradan duzenleme koprusu (F248): epub_editor uzerinden acma, bolum okuma ve kaydetme."""
from __future__ import annotations

import zipfile

import epub_editor


def _error(error):
    return {'error': str(error)}


class EpubEditorMixin:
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
        def run():
            updated = epub_editor.save(path, data or {})
            shelf = self._shelf()
            book_id = shelf.refresh(updated['path'])
            if book_id:
                self._emit('shelf', {'books': shelf.list(), 'added': [], 'errors': []})
            return {'summary': updated, 'book_id': book_id}
        return self._epub_call(run)
