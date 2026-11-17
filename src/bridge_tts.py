"""Sesli okumanin arka ucu (Bridge'e karisan sinif); Cevirgec bridge.py'nin sesli okuma bolumu.

Ses motorlari (EMA Lightning, VoxCPM ...) ayri surecler olarak calisir (tts.py, engines/protocol.py);
paketler APP_DIR/ses-motorlari altina kurulur, hazirlanan cumleler APP_DIR/ses-onbellegi'nde tutulur.
Motor sureci yalnizca okurken baslar ve pencere kapaninca durdurulur (uygulama kapaliyken hicbir sey
calismaz). Secimler ui.json 'tts' altindadir.
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path

import audio_trim
import audiobook
import book_art
import drama3_tags
import emotion_tags
import keep_awake
import llm_provider
import text_speech
import voice_presets
from app_core import APP_DIR, ROOT
from tts import Engines


PREVIEW_TEXT = 'Merhaba, dublajda sesim böyle duyulacak.'   # F149 ses onizlemesi
PREVIEW_RECORDING = 12.0   # kayitli sesin klon kaydindan calinan en uzun sure (sn)
_PREVIEW_LOCK = threading.Lock()   # F191: ayni anda tek ses onizlemesi okunur
PREPARE_STUCK = 120        # F188: Hazirla bu kadar sn ilerlemezse nerede bekledigi Konsol'a yazilir
PREPARE_POLL = 5


def _error(error):
    return {'error': str(error)}


def remote_llm():
    """F238: ayarlardaki model sunucusu internette mi (OpenRouter vb.); okunamazsa yerel sayilir."""
    from app_core import load_config
    try:
        return llm_provider.remote(load_config())
    except Exception:  # ayar okunamadi: bellek paylasilir varsay (eski davranis)
        return False


class TtsMixin:
    def _engines(self):
        directory = Path(APP_DIR)
        cached = getattr(self, '_engines_cache', None)
        if cached is None or cached.app_dir != directory:
            self._engines_cache = Engines(directory, Path(ROOT) / 'engines', emit=self._emit,
                                          prefs=lambda: self.ui_prefs().get('tts', {}),
                                          transcribe=self._tts_transcribe, log=self._log, emotion=self._emotion_tag,
                                          cast=getattr(self, '_cast_voice', None))
        return self._engines_cache

    # ------------------------------------------------------------------ duygu etiketleri (F168, deneysel)
    def _emotion_store(self):
        directory = Path(APP_DIR)
        store = getattr(self, '_emotion_cache', None)
        if store is None or store.directory != directory / emotion_tags.STORE_DIR:
            self._emotion_cache = store = emotion_tags.Store(directory)
        return store

    def _emotion_enabled(self):
        """ui.json tts.emotion_tags: 'off' kapali; yoksa (ya da eski 'words'/'llm') etiketli surum kullanilir."""
        return (self.ui_prefs().get('tts', {}).get('emotion_tags') or 'on') != 'off'

    def _emotion_allowed(self):
        """F171: Ayarlar'da secilen etiketler (ui.json tts.emotion_allowed; yoksa calistigi bilinenler)."""
        return drama3_tags.allowed(self.ui_prefs().get('tts', {}).get('emotion_allowed'))

    def _emotion_style(self):
        """F187: ui.json tts.emotion_style: 'free' serbest yonerge (varsayilan), 'catalog' yalnizca secilen etiketler."""
        return drama3_tags.style(self.ui_prefs().get('tts', {}).get('emotion_style'))

    def _emotion_tag(self, book, text):
        """tts.Engines'in sordugu cumle etiketi: kitabin etiketli surumunden; kapaliysa ya da surum yoksa ''."""
        if not self._emotion_enabled():
            return ''
        try:
            return self._emotion_store().tag(book, text, self._emotion_allowed())
        except (OSError, ValueError):
            return ''

    def tts_emotion_catalog(self):
        """F171: Drama 3 etiket katalogu ve secili olanlar (Ayarlar)."""
        return {'tags': drama3_tags.public(), 'allowed': list(self._emotion_allowed()), 'style': self._emotion_style()}

    def tts_emotions_books(self):
        """F170: etiketli surumu olan kitaplar (kitaplikta isaret icin)."""
        try:
            return self._emotion_store().books()
        except OSError:
            return []

    def tts_emotions_info(self, book, language='tr'):
        """F170: okuyucu icin: kitabin etiketli surumu, kitabin motoru etiket destekliyor mu (Drama 3), acik mi."""
        try:
            info = self._emotion_store().info(book)
        except (OSError, ValueError) as error:
            return _error(error)
        engines = self._engines()
        engine_id, _voice = engines.choice(language)
        supported = bool(engine_id and engines._manifests().get(engine_id, {}).get('emotion_tags'))
        allowed = self._emotion_allowed()
        missing = [tag for tag in allowed if info and tag not in (info.get('allowed') or drama3_tags.DEFAULT_TAGS)]
        return {'info': info, 'engine': supported, 'enabled': self._emotion_enabled(), 'allowed': list(allowed),
                'missing': missing}

    def _emotion_local(self):
        """F238: duygu etiketlemesi bu bilgisayarin ya da yerel agin dil modeliyle suruyor mu (bellek paylasilir).
        Internetteki sunucuyla (OpenRouter) calisan is baska islere engel olmaz."""
        job = getattr(self, '_emotion_job', None)
        return job is not None and job.is_alive() and not getattr(self, '_emotion_remote', False)

    def tts_emotions_partials(self):
        """F238: yarim kalan (surdurulebilir) etiketlemeler {kitap: {'done', 'total', 'method', 'updated'}}."""
        try:
            return self._emotion_store().partials()
        except OSError:
            return {}

    def tts_emotions_create(self, book, sections, method='llm', title='', resume=False):
        """F170: butun kitabin etiketli surumunu arka planda olusturur (kitapligin sag tik menusu). `sections`:
        [{'sentences', 'breaks'}] okuyucunun bolmesiyle. Okurken etiketleme yapilmaz: ses motoru ile dil modeli
        ayni anda bellegi dolduruyordu; is basinda ses motoru durdurulur, model sunucusunda bu isin yukledigi
        model sonunda bosaltilir (F238: model sunucusu internetteyse bunlar gerekmez). Ilerleme ve bitis
        'tts_emotions' olayiyla. F238: is ara kayitla ilerler; `resume` yarim kalan isi kaldigi yerden surdurur
        (yontem ara kayittaki; kitabin metni ya da etiket secimi degistiyse surdurulemez)."""
        if not hasattr(self, '_emotion_lock'):
            self._emotion_lock = threading.Lock()
        store = self._emotion_store()
        try:
            store._path(book)
        except ValueError as error:
            return _error(error)
        if resume:
            saved = store.load_partial(book)
            if not saved:
                return _error('Sürdürülecek yarım etiketleme bulunamadı.')
            method = saved.get('method')
        method = method if method in emotion_tags.METHODS else 'llm'
        allowed = self._emotion_allowed()
        style = self._emotion_style() if method == 'llm' else 'catalog'
        if not allowed and style == 'catalog':
            return _error("Ayarlar → Ses'te Drama 3 için en az bir duygu etiketi seçin.")
        sections = [{'sentences': [' '.join(str(s).split()) for s in (part or {}).get('sentences') or ()],
                     'breaks': [int(b) for b in (part or {}).get('breaks') or ()]} for part in sections or ()]
        total = sum(len(part['sentences']) for part in sections)
        if not total:
            return _error('Kitapta etiketlenecek metin yok.')
        key = emotion_tags.resume_key(method, sections, allowed, style)
        partial = None
        if resume:
            partial = store.load_partial(book, key)
            if partial is None:
                return _error('Yarım kalan etiketleme sürdürülemiyor: kitabın metni, bölme ayarı ya da Ayarlar → '
                              "Ses'teki etiket seçimi değişmiş. Baştan oluşturun.")
        remote = method == 'llm' and remote_llm()
        with self._emotion_lock:
            job = getattr(self, '_emotion_job', None)
            if job is not None and job.is_alive():
                return _error('Duygu etiketleri zaten oluşturuluyor.')
            if not remote and getattr(self, '_art_planning_local', lambda: False)():
                return _error('Kitap görselleri planlanırken duygu etiketi oluşturulamaz (ikisi de bu bilgisayarın '
                              'dil modelini kullanır; internetteki bir model sunucusuyla birlikte çalışabilir).')
            if not remote and getattr(self, '_cast_local', lambda: False)():
                return _error('Karakter ataması sürerken duygu etiketi oluşturulamaz (ikisi de bu bilgisayarın dil '
                              'modelini kullanır; internetteki bir model sunucusuyla birlikte çalışabilir).')
            for name in ('_prepare_job', '_audiobook_job') if not remote else ():
                running = getattr(self, name, None)
                if running is not None and running.is_alive():
                    return _error('Ses hazırlanırken ya da sesli kitap kaydedilirken duygu etiketi oluşturulamaz.')
            if not resume:
                store.clear_partial(book)   # yeni is: eski ara kayit gecersiz
            cancel = threading.Event()
            self._emotion_cancel, self._emotion_remote, self._emotion_method = cancel, remote, method

            def progress(done, count):
                self._emit('tts_emotions', {'book': book, 'title': title, 'done': done, 'total': count})

            def checkpoint(state):
                try:
                    store.save_partial(book, key, state, total, method)
                except OSError as error:
                    self._log(f'UYARI: Duygu etiketlerinin ara kaydı yazılamadı: {error}')

            def work():
                from app_core import Client, keep_loaded, load_config, unload_models
                client, loaded = None, []
                try:
                    engines = getattr(self, '_engines_cache', None)
                    if not remote and engines is not None and engines.state != 'idle' and not engines._exporting:
                        engines.stop_worker()   # ses motoru bellegi bosalsin
                        engines._set('idle', '')
                    ask = None
                    if method == 'llm':
                        client = Client(load_config(), log=self._log)
                        loaded = keep_loaded(client, [client.cfg.get('model')], self._log)
                        ask = lambda prompt: client.chat([{'role': 'user', 'content': prompt}], temperature=0,
                                                         max_tokens=3000 if style == 'free' else 1500)
                    progress(0, total)
                    tags = emotion_tags.tag_book(sections, ask, cancel, progress, allowed, style, partial,
                                                 checkpoint if method == 'llm' else None)
                    info = store.save(book, method, sections, tags, allowed, style)
                    store.clear_partial(book)
                    self._log(f'Duygu etiketleri: {info["tagged"]} konuşma etiketlendi ({title or book}).')
                    self._emit('tts_emotions', {'book': book, 'title': title, 'finished': True, 'info': info})
                except emotion_tags.Cancelled:
                    self._emit('tts_emotions', {'book': book, 'title': title, 'finished': True, 'cancelled': True,
                                                'resumable': method == 'llm'})
                except Exception as error:
                    self._log(f'UYARI: Duygu etiketleri oluşturulamadı: {error}')
                    self._emit('tts_emotions', {'book': book, 'title': title, 'finished': True, 'error': str(error)})
                finally:
                    if loaded:
                        unload_models(client, loaded)

            self._emotion_job = threading.Thread(target=work, name='aktar-tts-emotions', daemon=True)
            self._emotion_job.start()
        return {'started': True, 'total': total}

    def tts_emotions_cancel(self):
        cancel = getattr(self, '_emotion_cancel', None)
        if cancel is not None:
            cancel.set()
        return True

    def tts_emotions_clear(self, book=None):
        """Kitabin etiketli surumunu siler (kitap verilmezse hepsini)."""
        try:
            self._emotion_store().clear(book)
        except (OSError, ValueError) as error:
            return _error(error)
        return True

    def _tts_transcribe(self, audio, language):
        """F158: klon kaydinin metni (Drama 3): Ayarlar'daki Whisper modeliyle kelime zamanli bolumler."""
        import speech
        from app_core import load_config
        ok, message = speech.available()
        if not ok:
            raise RuntimeError('Kaydın metni yazılmadı ve Whisper kullanılamıyor: ' + message)
        cfg = load_config()
        return speech.clip_segments(audio, cfg.get('whisper_model') or speech.DEFAULT_MODEL,
                                    cfg.get('whisper_device') or 'auto', language or '', self._log,
                                    cfg.get('whisper_cuda_dir') or '')['segments']

    def tts_server_check(self, url=None):
        """F158: Drama 3 sunucusunun saglik denetimi (Ayarlar'daki "Baglantiyi dene"). `url` bossa kayitli adres."""
        import drama3
        url = drama3.normalize_url(url or self.ui_prefs().get('tts', {}).get('drama3_url'))
        try:
            data = drama3.health(url)
        except drama3.ServerError as error:
            return _error(error)
        waiting = data.get('pending_completions')
        return {'ok': True, 'url': url,
                'message': f'Drama 3 sunucusu çalışıyor ({url})' + (f' · bekleyen istek: {waiting}' if waiting else '')}

    def tts_folder_check(self, folder=None):
        """F173: Drama 3 TR model klasorunun denetimi (Ayarlar'daki "Denetle"); sunucuyu baslatmaz."""
        import drama3_tr
        return drama3_tr.check_folder(folder if folder is not None else
                                      self.ui_prefs().get('tts', {}).get(drama3_tr.PREF_DIR))

    def tts_cloud_check(self):
        """F188: OpenRouter anahtarinin durumu (Ayarlar'daki "Anahtarı dene"; ucretsiz istek, ses uretmez)."""
        import openrouter_tts
        return dict(openrouter_tts.key_info(), key_set=bool(openrouter_tts.api_key()))

    def tts_cloud_set_key(self, value):
        """F188: OpenRouter API anahtarini isletim sistemi deposuna yazar; bos deger siler."""
        import openrouter_tts
        try:
            openrouter_tts.set_api_key(value)
        except Exception as error:  # depo yok (Linux'ta secret-tool) ya da yazilamadi
            return {'error': 'API anahtarı kaydedilemedi: ' + str(error)}
        return self.tts_cloud_check() if value else {'ok': False, 'key_set': False, 'message': 'API anahtarı silindi.'}

    def tts_status(self):
        return self._engines().status()

    def tts_engines(self):
        return self._engines().engines()

    def tts_runtime(self):
        """F183: bellekte tutulan (isinmis) ses motoru, sol alttaki panel icin; motor hic acilmadiysa None.
        Yalnizca bellekteki durumu okur, motora istek atmaz."""
        engines = getattr(self, '_engines_cache', None)
        return {'engine': engines.runtime() if engines is not None else None}

    def tts_keep_awake(self, on):
        """F189: okuma surerken ekran kararmaz, bilgisayar uyumaz; duraklatinca birakilir."""
        if getattr(self, '_keep_awake', None) is None:
            self._keep_awake = keep_awake.KeepAwake()
        return {'active': self._keep_awake.set(on)}

    def tts_unload(self):
        """F183: isinmis ses motorunu durdurur (bellek bosalir); motoru kullanan is surerken reddedilir."""
        running = getattr(self, '_tool_running', None)
        if (running is not None and running() and self._tool['kind'] in ('dub', 'dubgen')) or any(
                getattr(self, name, None) is not None and getattr(self, name).is_alive()
                for name in ('_prepare_job', '_audiobook_job', '_speech_job')):
            return _error('Ses motoru şu an bir iş için kullanılıyor (ses hazırlama, kayıt ya da dublaj).')
        engines = getattr(self, '_engines_cache', None)
        if engines is not None:
            try:
                engines.unload()
            except RuntimeError as error:
                return _error(error)
            self._log('Ses motoru bellekten boşaltıldı.')
        return self.tts_runtime()

    def tts_load(self, language=None, voice=None):
        """Kitap dili icin secilen motoru ve sesi (arka planda) hazirlar. `voice`: sayfanin kendi sesi
        (sohbet, dublaj): '' okuyucunun sesi, 'preset:<kimlik>' ses kaydi ya da '<motor>/<ses>'."""
        if self._emotion_local():   # F170: dil modeli calisirken ses motoru bellege yuklenmez (F238: yerel modelse)
            return {'state': 'error', 'message': 'Duygu etiketleri oluşturulurken ses motoru başlatılmaz; '
                    'bitmesini bekleyin ya da sağ üstteki işlerden durdurun.'}
        if getattr(self, '_cast_local', lambda: False)():   # F239: dil modeli karakter atiyor
            return {'state': 'error', 'message': 'Karakter ataması sürerken ses motoru başlatılmaz; '
                    'bitmesini bekleyin ya da sağ üstteki işlerden durdurun.'}
        if getattr(self, '_art_planning_local', lambda: False)():   # F197: dil modeli gorsel plani cikariyor
            return {'state': 'error', 'message': 'Kitap görselleri planlanırken ses motoru başlatılmaz; '
                    'bitmesini bekleyin ya da sağ üstteki işlerden durdurun.'}
        device = self.ui_prefs().get('tts', {}).get('device', 'auto')
        override = self._voice_override(voice)
        return self._engines().load(self._override_language(override, language), device, override)

    def tts_say(self, text, speed=1.0, book=None, language='tr', voice=None, cache_only=False):
        try:
            override = self._voice_override(voice)
            return self._engines().say(text, speed, book, self._override_language(override, language), override,
                                       cache_only=cache_only)
        except Exception as error:
            return _error(error)

    def tts_group_chars(self, language='tr'):
        """F177: okuyucunun tek istekte birlestirebilecegi ardisik cumlelerin karakter siniri (0: cumle cumle)."""
        try:
            return self._engines().group_chars(language)
        except Exception as error:
            return _error(error)

    def tts_preview(self, voice='', text=''):
        """F149: bir sesi dinletir (dublaj ses secicileri): motor o sese hazirlanir (bloklar), kisa bir
        metin okunur. `text` bossa ornek cumle. Kayitli ses klon kaydi tasiyorsa motor yuklenmez, o kaydin
        basi calinir. Donen: tts_say gibi {'audio', 'duration'} ya da {'error'}."""
        stored = self._preset_preview(voice)
        if stored is not None:   # F191: sesin saklanan onizlemesi
            try:
                return {'audio': base64.b64encode(stored.read_bytes()).decode('ascii'), 'recording': True}
            except OSError as error:
                return _error(error)
        recording = self._preset_recording(voice)
        if recording is not None:
            try:
                import voice_split
                return {'audio': voice_split.clip_base64(recording, 0, PREVIEW_RECORDING), 'recording': True}
            except (RuntimeError, OSError) as error:
                return _error(error)
        running = getattr(self, '_tool_running', None)
        if (running is not None and running() and self._tool['kind'] == 'dub') or self._audiobook_running():
            return {'error': 'Ses motoru şu an dublaj ya da sesli kitap için kullanılıyor.'}
        try:
            override = self._voice_override(voice)
            language = self._override_language(override, 'tr')
            error = self._load_and_wait(language, override)
            if error:
                return {'error': error}
            text = ' '.join(str(text or '').split())[:200] or PREVIEW_TEXT
            return self._engines().say(text, 1.0, None, language, override)
        except Exception as error:
            return _error(error)

    def _load_and_wait(self, language, override, cancel=None):
        """Motoru o sese hazirlar ve bitmesini bekler (bloklar). Hata metni ya da None."""
        engines = self._engines()
        device = self.ui_prefs().get('tts', {}).get('device', 'auto')
        for _attempt in range(3):   # baska bir ses yukleniyorsa o bitince yeniden istenir
            engines.load(language, device, override)
            deadline = time.monotonic() + 600
            while engines.state == 'loading' and time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    return 'Durduruldu.'
                time.sleep(0.2)
            if engines.state != 'ready':
                return engines.message or 'Ses motoru yüklenemedi.'
            if (engines.current.get('engine'), engines.current.get('voice')) == engines.choice(language, override):
                return None
        return 'Ses motoru başka bir ses için kullanılıyor.'

    def _preset_preview(self, ref):
        """Kayitli sesin (preset:<kimlik>) saklanan onizleme dosyasi (F191); yoksa None."""
        ref = str(ref or '')
        if not ref.startswith('preset:') or voice_presets.get(APP_DIR, ref[7:]) is None:
            return None
        path = voice_presets.preview_path(APP_DIR, ref[7:])
        return path if path.is_file() else None

    def _preset_recording(self, ref):
        """Kayitli sesin (preset:<kimlik>) klon kaydi dosyasi; yoksa None (tarifli ses ya da motor sesi)."""
        ref = str(ref or '')
        if not ref.startswith('preset:'):
            return None
        preset = voice_presets.get(APP_DIR, ref[7:])
        for value in ((preset or {}).get('options') or {}).values():
            path = Path(str(value))
            if path.suffix.lower() in voice_presets.AUDIO_TYPES and path.is_file():
                return path
        return None

    # ------------------------------------------------------------------ sayfa sesleri (F141)
    def _voice_override(self, ref):
        """Ses secimi -> tts.Engines override'i ({'voice', 'options'}) ya da None (okuyucunun sesi)."""
        ref = str(ref or '').strip()
        if not ref:
            return None
        if ref.startswith('preset:'):
            preset = voice_presets.get(APP_DIR, ref[7:])
            if preset is None:
                return None
            return {'voice': preset['voice'], 'options': dict(preset.get('options') or {})}
        if re.fullmatch(r'[\w-]+/[\w.-]+', ref):
            return {'voice': ref, 'options': None}
        return None

    def _override_language(self, override, language=None):
        if override:
            spec = self._voice_specs().get(override['voice'])
            if spec:
                return spec.get('language') or 'tr'
        return language or 'tr'

    def tts_voices(self):
        """Sohbet ve dublaj ses secicileri icin: kayitli sesler ve motor sesleri [{value, label, group}]."""
        specs = self._voice_specs()
        result = []
        try:
            presets = voice_presets.list_presets(APP_DIR)
        except OSError:
            presets = []
        for item in presets:
            if item.get('voice') in specs:
                result.append({'value': 'preset:' + item['id'], 'label': item.get('name') or item['id'],
                               'group': 'Kayıtlı sesler', 'language': specs[item['voice']].get('language', 'tr')})
        for value, spec in specs.items():
            name = spec.get('name') or value
            result.append({'value': value, 'label': spec['engine_name'] if name == spec['engine_name'] else f'{spec["engine_name"]} · {name}',
                           'group': 'Ses motorları', 'language': spec.get('language', 'tr'),
                           # F148: tarif/kayit isteyen ses (kayitli ses olarak ayarlanir; dublaj konusmacilarinda gizli)
                           'configurable': bool(spec.get('options'))})
        return result

    # ------------------------------------------------------------------ sesli kitap (F141)
    def _audiobook_running(self):
        job = getattr(self, '_audiobook_job', None)
        return job is not None and job.is_alive()

    def _audiobook_engines(self, key=None, language='tr', shared=None):
        """F208: sesli kitabin sesi. key: _voice_variants secimi (ses + kayitli ses + yerel/bulut); None ya da
        bulunamazsa okuyucunun sesi. Donen (engines, variant): secim icin with_prefs gorunumu (yalnizca onbellek
        okur; eksik cumle icin secim once okuyucunun sesi yapilip motor yuklenir)."""
        engines = self._engines()
        variant = next((v for v in self._voice_variants(language or 'tr') if v['key'] == key), None) if key else None
        return (engines.with_prefs(variant['tts'], shared) if variant else engines), variant

    def _audiobook_count(self, engines, chapters, speed, book, language):
        clean = audiobook.chapter_list(chapters)
        return (sum(engines.cached(book, c['sentences'], speed, language, breaks=c['breaks']) for c in clean),
                sum(len(c['sentences']) for c in clean))

    def tts_audiobook_ready(self, chapters, speed=1.0, book=None, language='tr', voice=None):
        """F207: kitabin tum sesi hazir mi (Hazirla): oyleyse sesli kitap ses motoru yuklenmeden yazilir.
        F208 voice: tts_audiobook_voices anahtari (None: okuyucunun sesi)."""
        try:
            engines, _variant = self._audiobook_engines(voice, language)
            done, total = self._audiobook_count(engines, chapters, speed, book, language or 'tr')
            return done == total
        except (OSError, ValueError, KeyError):
            return False

    def tts_audiobook_voices(self, chapters, speed=1.0, book=None, language='tr'):
        """F208: sesli kitap penceresinin ses listesi: okuyucunun sesi ve Hazirla'daki diger secimler, her biriyle
        kitabin kac cumlesi hazir. [{'key', 'label', 'count', 'total', 'current'}]; key None okuyucunun sesi."""
        language = language or 'tr'
        engines = self._engines()
        current = engines.voice_signature(language)
        shared = {}
        count, total = self._audiobook_count(engines.with_prefs(dict(self.ui_prefs().get('tts', {})), shared),
                                             chapters, speed, book, language)
        selected = '/'.join(str(part) for part in engines.choice(language) if part)
        label = 'Okuyucunun sesi'
        try:
            variants = self._voice_variants(language)
        except Exception as error:
            self._log(f'UYARI: Sesler okunamadı: {error!r}')
            variants = []
        result = [{'key': None, 'label': label, 'count': count, 'total': total, 'current': True}]
        for variant in variants:
            try:
                view = engines.with_prefs(variant['tts'], shared)
                if view.voice_signature(language) == current:
                    result[0]['label'] = f'{label} ({variant["label"]})'
                    continue
                done, _total = self._audiobook_count(view, chapters, speed, book, language)
            except Exception as error:
                self._log(f'UYARI: "{variant["label"]}" sesiyle hazırlanan ses okunamadı: {error!r}')
                continue
            result.append({'key': variant['key'], 'label': variant['label'], 'count': done, 'total': total,
                           'current': False})
        if result[0]['label'] == label and selected:
            result[0]['label'] = f'{label} ({selected})'
        return result

    def tts_video_preview(self, book=None, video=None, section=0, text=''):
        """F208: sesli kitap videosu ayarlarinin onizlemesi: bolumun (yoksa kitabin ilk) sahne gorseli uzerinde
        ornek parca, data URL (JPEG, 960 piksel genis)."""
        import base64
        import book_video
        path = None
        try:
            store, plan = self._art_store(), self._art_load(book) if book else None
            if plan:
                here, carry = book_art.section_images(plan, int(section or 0))
                shown = [s for s in plan['scenes'] if s.get('image') and not s.get('skip')]
                for scene in here[:1] or ([carry] if carry else []) or shown[:1]:
                    candidate = store.image_path(book, scene)
                    path = str(candidate) if candidate and candidate.is_file() else None
        except (OSError, ValueError, AttributeError, KeyError):
            path = None
        try:
            data = book_video.Renderer(video).preview(text or 'Örnek cümle burada okunur.', path)
        except Exception as error:
            return _error(error)
        return {'image': 'data:image/jpeg;base64,' + base64.b64encode(data).decode('ascii'), 'art': bool(path)}

    def _audiobook_images(self, book, chapters):
        """F207 mp4: kitap gorsellerinin sahneleri bolumlere 'images' [[cumle_no, yol]] olarak eklenir. Bolumun
        'sections' [[okuyucu_bolum_no, ilk_cumle], ...] sahneyi bulur; baslangic cumlesi (anchor) kaymissa bolum
        icinde metniyle aranir (tam ekran okuyucu gibi). Donen: ilk sahneden onceki gorsel (yoksa None)."""
        try:
            store, plan = self._art_store(), self._art_load(book)
        except (OSError, ValueError, AttributeError):
            return None
        if not plan:
            return None
        norm = lambda text: ' '.join(str(text or '').split())
        first = None
        for chapter in chapters:
            sections = sorted((int(n), int(i)) for n, i in chapter.get('sections') or [])
            sentences = [norm(s) for s in chapter.get('sentences') or []]
            images = []
            for k, (number, offset) in enumerate(sections):
                end = sections[k + 1][1] if k + 1 < len(sections) else len(sentences)
                here, carry = book_art.section_images(plan, number)
                if first is None and not images and k == 0 and carry:
                    path = store.image_path(book, carry)
                    first = str(path) if path and path.is_file() else None
                for scene in here:
                    path = store.image_path(book, scene)
                    if not (path and path.is_file()):
                        continue
                    index = offset + int(scene.get('start', 0))
                    anchor = norm(scene.get('anchor'))
                    if anchor and not (offset <= index < end and sentences[index] == anchor):
                        found = next((i for i in range(offset, end) if sentences[i] == anchor), None)
                        index = found if found is not None else index
                    images.append([min(max(index, offset), max(offset, end - 1)), str(path)])
            chapter['images'] = images
        return first

    def tts_audiobook(self, title, author, chapters, speed=1.0, book=None, language='tr', fmt='m4b', cover=True,
                      voice=None, video=None, restore=None):
        """Kitabin tamamini sesli kitap olarak yazar: 'm4b' (bolum isaretli tek dosya), 'mp3' (secilen klasore
        bolum basina bir dosya) ya da 'mp4' (F207/F208: ses + tam ekran okuyucu goruntusu, `video` ayarlariyla).
        Ilerleme ve sonuc 'tts_audiobook' olayiyla gelir. Butun ses hazirlanmissa (Hazirla) motor yuklu olmasa da
        yazar. F208 voice: tts_audiobook_voices anahtari; hazir olmayan ses icin once okuyucunun sesi yapilmali.
        restore: kayit icin degistirilen okuyucu sesinin onceki ui.json 'tts' tercihleri; is bitince (durdurulunca,
        hata olunca da) geri yazilir ve bitis olayinda 'tts' olarak doner."""
        if self._audiobook_running():
            return {'error': 'Bir sesli kitap kaydı zaten sürüyor.'}
        fmt = fmt if fmt in audiobook.FORMATS else 'm4b'
        language = language or 'tr'
        engines, variant = self._audiobook_engines(voice, language)
        if voice and variant is None:
            return {'error': 'Seçilen ses artık yok.'}
        if not self.tts_audiobook_ready(chapters, speed, book, language, voice):
            reader = self._engines()
            if variant is not None and engines.voice_signature(language) != reader.voice_signature(language):
                return {'error': 'Seçilen sesin bütün cümleleri hazır değil; önce okuyucunun sesi yapılmalı.'}
            if reader.state != 'ready':
                return {'error': 'Ses motoru hazır değil.'}
            engines = reader
        name = audiobook.safe_name(title)
        if fmt == 'mp3':
            target = self._dialog('open_folder', 'Sesli kitabın kaydedileceği klasörü seç')
        elif fmt == 'mp4':
            target = self._dialog('save_file', 'Sesli kitap videosunu kaydet', name + '.mp4', ('Video (*.mp4)',))
            if target and not str(target).lower().endswith('.mp4'):
                target = str(target) + '.mp4'
        else:
            target = self._dialog('save_file', 'Sesli kitabı kaydet', name + '.m4b', ('Sesli kitap (*.m4b)',))
            if target and not str(target).lower().endswith('.m4b'):
                target = str(target) + '.m4b'
        if not target:
            return None
        art = None
        if cover and book:
            try:
                art = self._shelf().cover(book)
            except (ValueError, OSError, KeyError):
                art = None
        carry = self._audiobook_images(book, chapters) if fmt == 'mp4' and book else None
        if fmt == 'mp4' and not any(c.get('images') for c in chapters) and (video or {}).get('background') != 'plain':
            self._log('Sesli kitap videosu: kitabın görseli yok, arka plan düz renk olacak.')
        cancel = threading.Event()
        self._audiobook_cancel = cancel

        def progress(done, total, chapter, count):
            self._emit('tts_audiobook', {'done': done, 'total': total, 'chapter': chapter, 'chapters': count,
                                         'title': title, 'book': book})

        def video_progress(fraction):
            self._emit('tts_audiobook', {'video': round(fraction, 3), 'title': title, 'book': book})

        def work():
            try:
                result = audiobook.build(engines, chapters, target, fmt, title, author, art, speed, book,
                                         language, progress, cancel, self._log, video_progress, carry, video=video)
                self._log('Sesli kitap kaydedildi: ' + result['output'])
                event = dict(result, finished=True, format=fmt, title=title)
            except audiobook.Stopped as error:
                event = {'finished': True, 'cancelled': True, 'error': str(error)}
            except Exception as error:
                self._log(f'HATA: Sesli kitap kaydedilemedi: {error}')
                event = {'finished': True, 'error': str(error)}
            if isinstance(restore, dict):   # F208: kayit icin secilen ses okuyucuda kalmaz
                self.save_ui_prefs({'tts': restore})
                event['tts'] = restore
            self._emit('tts_audiobook', event)

        self._audiobook_job = threading.Thread(target=work, name='aktar-tts-audiobook', daemon=True)
        self._audiobook_job.start()
        return {'started': True, 'target': str(target)}

    def tts_audiobook_cancel(self):
        cancel = getattr(self, '_audiobook_cancel', None)
        if cancel:
            cancel.set()
        return True

    def tts_cached(self, book, sentences, speed=1.0, language='tr', breaks=None):
        """Bu cumlelerden kacinin sesi hazir (motor yuklenmeden okunabilir). `breaks`: paragraf sonu cumleleri."""
        return self._engines().cached(book, sentences, speed, language or 'tr', breaks=breaks)

    def _voice_variants(self, language):
        """F190: okuyucunun gecebilecegi ses secimleri: kayitli sesler ve ayar istemeyen motor sesleri, motor
        bulutta da calisiyorsa (motor.json cache_prefs) her calisma yeriyle. [{'key', 'label', 'preset', 'voice',
        'prefs', 'tts'}]; 'tts' o secimle ui.json 'tts'."""
        from tts import language_key
        key = language_key(language)
        engines = self._engines()
        manifests = engines._manifests()
        base = dict(self.ui_prefs().get('tts', {}))
        specs = {value: spec for value, spec in self._voice_specs().items() if spec.get('language', 'tr') == key}
        try:
            presets = [p for p in voice_presets.list_presets(APP_DIR) if p.get('voice') in specs]
        except OSError:
            presets = []
        choices = [(p['voice'], p.get('options') or {}, p['id'], p.get('name') or p['id']) for p in presets]
        choices += [(value, None, '', spec['engine_name'] if (spec.get('name') or spec['engine_name']) == spec['engine_name']
                     else f'{spec["engine_name"]} · {spec["name"]}') for value, spec in specs.items() if not spec.get('options')]
        result = []
        for voice, options, preset, label in choices:
            engine_id = voice.partition('/')[0]
            manifest = manifests.get(engine_id, {})
            tts = dict(base, voices=dict(base.get('voices') or {}, **{key: voice}), active_preset=preset)
            if options is not None:
                tts['options'] = dict(base.get('options') or {}, **{voice: dict(options)})
                label = f'{label} · {specs[voice]["engine_name"]}'
            places = [{}]
            for pref, default in (manifest.get('cache_prefs') or {}).items():
                values = list(dict.fromkeys([default, manifest.get('cloud') or default, base.get(pref, default)]))
                places = [dict(place, **{pref: value}) for place in places for value in values]
            for place in places:
                cloud = any(value != (manifest.get('cache_prefs') or {}).get(pref) for pref, value in place.items())
                result.append({'key': json.dumps([voice, preset, place], sort_keys=True), 'preset': preset,
                               'voice': voice, 'prefs': place, 'tts': dict(tts, **place),
                               'label': label + (' · bulut' if cloud else ' · yerel' if place else '')})
        return result

    def tts_cached_voices(self, book, sentences, speed=1.0, language='tr', breaks=None, report=False):
        """F190: bu cumlelerin baska seslerle (kayitli ses, motor sesi, yerel/bulut) hazirlanmis olanlari; secili ses
        haric, en az bir cumlesi hazir olanlar: [{'key', 'label', 'count', 'total'}]. `report`: denenen her ses ve
        sayisi Konsol'a yazilir (Hazirla menusu acilinca)."""
        language = language or 'tr'
        engines = self._engines()
        current = engines.voice_signature(language)
        total = sum(1 for text in sentences or () if str(text).strip())
        found, notes, started = [], [], time.monotonic()
        try:
            variants = self._voice_variants(language)
        except Exception as error:
            self._log(f'UYARI: Başka seslerle hazırlanan sesler okunamadı: {error!r}')
            return _error(error)
        shared = {}   # duygu etiketleri ve onbellek dosyalari butun sesler icin bir kez okunur
        for variant in variants:   # bir sesin hatasi digerlerini gizlemesin
            try:
                view = engines.with_prefs(variant['tts'], shared)
                if view.voice_signature(language) == current:
                    notes.append(f'{variant["label"]}: seçili ses')
                    continue
                # F239: cok seslide karakter cumleleri her anlatici sesinde aynidir; yalnizca anlatim sayilir
                count = view.cached(book, sentences, speed, language, breaks=breaks, narration=True)
            except Exception as error:
                self._log(f'UYARI: "{variant["label"]}" sesiyle hazırlanan ses okunamadı: {error!r}')
                continue
            notes.append(f'{variant["label"]}: {count}/{total}')
            if count:
                found.append({'key': variant['key'], 'label': variant['label'], 'count': count, 'total': total})
        if report:
            files = len((shared.get('files') or {}).get(str(book), ()))
            prefs = self.ui_prefs().get('tts', {})
            selected = '/'.join(str(part) for part in engines.choice(language))
            self._log(f'Hazırla: başka sesler denetlendi ({time.monotonic() - started:.1f} sn, kitabın önbelleğinde '
                      f'{files} dosya, hız {speed}, {len(breaks or ())} paragraf sonu, seçili {selected} '
                      f'{prefs.get("active_preset") or "-"} {prefs.get("drama3_tr_backend") or "local"}): ' + '; '.join(notes))
        found.sort(key=lambda item: -item['count'])
        return found

    def tts_use_voice(self, key, language='tr'):
        """F190: tts_cached_voices'taki secime gecer (ses ve calisma yeri ui.json'a yazilir); guncel 'tts' tercihleri."""
        variant = next((v for v in self._voice_variants(language or 'tr') if v['key'] == key), None)
        if variant is None:
            return _error('Bu ses artık yok.')
        self.save_ui_prefs({'tts': variant['tts']})
        return {'tts': variant['tts']}

    def tts_plan(self, book, sentences, speed=1.0, language='tr', breaks=None):
        """F186: okuyucunun cumleleri hangi gruplarla isteyecegi (Hazirla ile ayni): {'groups': [[bas, son, hazir]]}."""
        try:
            view = self._engines().with_prefs(self.ui_prefs().get('tts', {}), {})
            return {'groups': view.plan(book, sentences, speed, language or 'tr', breaks)}
        except Exception as error:
            return _error(error)

    def tts_redo(self, book, sentences, index, speed=1.0, language='tr', breaks=None):
        """F205: `index` cumlesinin okuyucudaki obegini (tts_plan grubu) yeniden seslendirir (bloklar); kitabin
        geri kalani degismez. Eski ses <anahtar>.onceki.wav olarak saklanir (tts_redo_undo). Donen: tts_say gibi
        ses + {'start', 'end'}."""
        if self._audiobook_running():
            return _error('Sesli kitap kaydedilirken yeniden seslendirilemez.')
        try:
            result = self._engines().redo(book, sentences, index, speed, language or 'tr', breaks)
        except Exception as error:
            return _error(error)
        self._drop_audiobook_parts(book)
        self._log(f'Cümle {result["start"] + 1}–{result["end"] + 1} yeniden seslendirildi.')
        return result

    def tts_redo_info(self, book, sentences, index, speed=1.0, language='tr', breaks=None):
        """F205: obegin geri donulecek onceki sesi var mi: {'previous': bool}."""
        try:
            return {'previous': self._engines().has_previous(book, sentences, index, speed, language or 'tr', breaks)}
        except Exception as error:
            return _error(error)

    def tts_redo_undo(self, book, sentences, index, speed=1.0, language='tr', breaks=None):
        """F205: obegin sesini yeniden seslendirmeden onceki sesle degistirir (bir daha cagrilinca geri alir)."""
        if self._audiobook_running():
            return _error('Sesli kitap kaydedilirken ses değiştirilemez.')
        try:
            result = self._engines().undo_redo(book, sentences, index, speed, language or 'tr', breaks)
        except Exception as error:
            return _error(error)
        self._drop_audiobook_parts(book)
        return result

    def _drop_audiobook_parts(self, book):
        """F205: yarida kalan sesli kitabin saklanan bolum parcalari eski sesi tasir; cumle onbellegi kalir."""
        if book:
            shutil.rmtree(Path(self._engines().app_dir) / audiobook.WORK_DIR / audiobook.safe_name(book, 'kitap', 40),
                          ignore_errors=True)

    def tts_prepare(self, book, sentences, speed=1.0, language='tr', breaks=None):
        """Cumleleri arka planda kitabin onbellegine uretir (ayni anda tek is)."""
        job = getattr(self, '_prepare_job', None)
        if job and job.is_alive():
            return {'error': 'Bir hazırlama zaten sürüyor.'}
        cancel = threading.Event()
        self._prepare_cancel = cancel
        engines = self._engines()
        moved = [time.monotonic()]

        def progress(done, total):
            moved[0] = time.monotonic()
            self._emit('tts_prepare', {'book': book, 'done': done, 'total': total})

        def watch(job):
            """F188: is PREPARE_STUCK sn ilerlemezse nerede bekledigi Konsol'a yazilir (is bitince durur)."""
            noted = None         # ayni duraklama bir kez yazilir
            while job.is_alive() and not cancel.wait(PREPARE_POLL):
                if time.monotonic() - moved[0] > PREPARE_STUCK and moved[0] != noted:
                    noted = moved[0]
                    frame = sys._current_frames().get(job.ident)
                    where = ''.join(traceback.format_stack(frame)[-8:]) if frame else '(yığın yok)'
                    self._log(f'UYARI: Hazırla {PREPARE_STUCK} sn\'dir ilerlemiyor; şu an burada bekliyor:\n{where}')

        def work():
            try:
                done = engines.prepare(book, sentences, speed, language or 'tr', progress, cancel, breaks)
                self._emit('tts_prepare', {'book': book, 'finished': True, 'cancelled': cancel.is_set(), 'done': done})
            except Exception as error:
                self._emit('tts_prepare', {'book': book, 'finished': True, 'error': str(error)})

        self._prepare_job = threading.Thread(target=work, name='aktar-tts-prepare', daemon=True)
        self._prepare_job.start()
        threading.Thread(target=watch, args=(self._prepare_job,), name='aktar-tts-prepare-watch', daemon=True).start()
        return {'started': True, 'total': len([s for s in sentences if str(s).strip()])}

    def tts_prepare_cancel(self):
        cancel = getattr(self, '_prepare_cancel', None)
        if cancel:
            cancel.set()
        return True

    def tts_cache_info(self):
        return self._engines().cache_info()

    def tts_cache_clear(self, book=None):
        return self._engines().clear_cache(book)

    def tts_choose_reference(self):
        """Ses klonlamak icin kayit (yalnizca yol; dosyayi motor okur)."""
        return self._dialog('open_file', 'Ses kaydı seç', ('Ses kaydı (*.wav;*.mp3;*.flac;*.ogg;*.m4a)',))

    def tts_reference_peaks(self, path):
        """F173: klon kaydinin dalga bicimi {'duration', 'peaks'} (onayar penceresinde aralik secmek icin)."""
        try:
            return audio_trim.peaks(str(path))
        except (ValueError, RuntimeError, OSError) as error:
            return _error(error)

    def tts_reference_transcript(self, path, language='tr'):
        """F174: klon kaydinin kelime zamanli metni (Whisper, onbellekli): {'words': [[bas, son, kelime], ...]}."""
        import qa
        import speech
        from app_core import load_config
        try:
            model = load_config().get('whisper_model') or speech.DEFAULT_MODEL
            return audio_trim.transcript(str(path), self._tts_transcribe, qa.work_dir() / 'kayit-metni',
                                         language or '', model)
        except (ValueError, RuntimeError, OSError) as error:
            return _error(error)

    def tts_reference_audio(self, path):
        """F173/F174: kaydi dinlemek icin {'audio': base64, 'mime'} (secim ve oynatma imleci arayuzde)."""
        try:
            return audio_trim.listen_base64(str(path))
        except (ValueError, RuntimeError, OSError) as error:
            return _error(error)

    def tts_install_file(self):
        """Diskten secilen ses motoru paketini (zip) kurar."""
        path = self._dialog('open_file', 'Ses motoru paketi seç', ('Ses motoru paketi (*.zip)',))
        if not path:
            return None
        return self._engine_job(lambda: self._engines().install_zip(path), 'kuruldu')

    def _engine_job(self, job, verb):
        def work():
            try:
                engine_id = job()
                self._emit('tts_engines', {'engines': self._engines().engines(), 'done': f'Ses motoru {verb}: {engine_id}'})
            except Exception as error:
                self._emit('tts_engines', {'engines': self._engines().engines(), 'error': str(error)})

        threading.Thread(target=work, name='aktar-tts-install', daemon=True).start()
        return {'started': True}

    def tts_remove(self, engine_id):
        try:
            return self._engines().remove(engine_id)
        except (ValueError, OSError) as error:
            return _error(error)

    def tts_export(self, title, sentences, speed=1.0, book=None, language='tr', gaps=None, breaks=None):
        """Kayit yerini sorar, bolumu tek WAV olarak arka planda yazar (hazir cumleler onbellekten gelir,
        gerisi icin motor gerekir). `gaps`: her cumleden sonraki sessizlik (okuyucudaki gibi); `breaks`:
        paragraf sonlari (F186: okuyucunun gruplariyla okunur, hazirlanan ses kullanilir)."""
        engines = self._engines()
        texts = [text for text in sentences if str(text).strip()]
        if engines.state != 'ready' and engines.cached(book, sentences, speed, language or 'tr', breaks=breaks) < len(texts):
            return {'error': 'Ses motoru hazır değil ve bölümün sesi önceden hazırlanmamış.'}
        if engines.status()['exporting']:
            return {'error': 'Bir kayıt zaten sürüyor.'}
        name = re.sub(r'[\\/:*?"<>|]+', ' ', str(title or 'bolum')).strip()[:120] or 'bolum'
        path = self._dialog('save_file', 'Sesi kaydet', name + '.wav', ('WAV ses dosyası (*.wav)',))
        if not path:
            return None
        if not str(path).lower().endswith('.wav'):
            path = str(path) + '.wav'

        def work():
            try:
                count = engines.export(sentences, speed, path,
                                       lambda done, total: self._emit('tts_export', {'done': done, 'total': total}),
                                       book, language or 'tr', gaps, breaks=breaks)
                self._emit('tts_export', {'finished': True, 'path': str(path), 'count': count})
            except Exception as error:
                self._emit('tts_export', {'finished': True, 'error': str(error)})

        threading.Thread(target=work, name='aktar-tts-export', daemon=True).start()
        return {'started': True, 'path': str(path)}

    # ------------------------------------------------------------------ ses onayarlari (F137)
    def _voice_specs(self):
        """Kullanilabilir motorlarin sesleri: '<motor>/<ses>' -> motor.json ses kaydi (motor adiyla)."""
        specs = {}
        for engine in self._engines().engines():
            if not engine['mode']:
                continue
            for voice in engine['voices']:
                specs[f'{engine["id"]}/{voice["id"]}'] = dict(voice, engine_name=engine['name'])
        return specs

    def tts_presets(self):
        """{'presets', 'active'}: okuyucudaki ses secicinin listesi ve secili onayar."""
        try:
            items = [self._with_preview(item) for item in voice_presets.list_presets(APP_DIR)]
        except OSError as error:
            return _error(error)
        return {'presets': items, 'active': self.ui_prefs().get('tts', {}).get('active_preset', '')}

    def _with_preview(self, item):
        """F191: onizlemesi olan sese dinleme adresi ('preview'); dosya yenilenince adres de degisir."""
        item = dict(item)
        item['preview'] = self._audio_url(voice_presets.preview_path(APP_DIR, item['id'])) if item.pop('has_preview', False) else ''
        return item

    def _audio_url(self, path):
        try:
            return f'{self._media.file_url(path)}?v={int(path.stat().st_mtime * 1000)}'
        except Exception:
            return ''

    def tts_preset_save(self, values):
        try:
            saved = voice_presets.save(APP_DIR, values, self._voice_specs())
        except (ValueError, OSError) as error:
            return _error(error)
        if self.ui_prefs().get('tts', {}).get('active_preset') == saved['id']:
            self._apply_preset(saved)       # duzenlenen secili ses hemen gecerli olur
        return dict(self.tts_presets(), saved=self._with_preview(saved))

    def tts_preset_preview_create(self, ident, sentences, gaps=None):
        """F191: ornek metni kayitli sesle okutup taslak onizleme olarak yazar (bloklar; motor yuklenmesini bekler).
        Donen: {'url', 'duration'}, {'cancelled': True} ya da {'error'}. Saklamak icin tts_preset_preview_save."""
        ident = str(ident or '')
        if voice_presets.get(APP_DIR, ident) is None:
            return {'error': 'Ses kaydı bulunamadı.'}
        running = getattr(self, '_tool_running', None)
        if (self._speech_running() or self._audiobook_running()
                or (running is not None and running() and self._tool['kind'] in ('dub', 'dubgen'))):
            return {'error': 'Ses motoru şu an başka bir kayıt için kullanılıyor.'}
        pairs = text_speech.clean(list(sentences or ()), gaps)
        if not pairs:
            return {'error': 'Okutulacak örnek metni yazın.'}
        if sum(len(text) for text, _gap in pairs) > voice_presets.PREVIEW_LIMIT:
            return {'error': f'Örnek metin çok uzun (en fazla {voice_presets.PREVIEW_LIMIT} karakter).'}
        override = self._voice_override('preset:' + ident)
        if override is None:
            return {'error': 'Bu sesin motoru kurulu değil; Ayarlar → Sesli okuma bölümünden kurun.'}
        if not _PREVIEW_LOCK.acquire(blocking=False):
            return {'error': 'Bir önizleme zaten okunuyor.'}
        cancel = self._preview_cancel = threading.Event()
        try:
            language = self._override_language(override, 'tr')
            error = self._load_and_wait(language, override, cancel)
            if cancel.is_set():
                return {'cancelled': True}
            if error:
                return {'error': error}
            engines = self._engines()
            groups = text_speech.group(pairs, engines.group_chars(language, override))
            target = voice_presets.preview_path(APP_DIR, ident, draft=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            seconds = text_speech.write(engines, groups, 1.0, target, language, override, None, cancel)
            return {'url': self._audio_url(target), 'duration': seconds}
        except text_speech.Cancelled:
            return {'cancelled': True}
        except Exception as error:
            self._log(f'HATA: Ses önizlemesi okunamadı: {error}')
            return _error(error)
        finally:
            _PREVIEW_LOCK.release()

    def tts_preset_preview_cancel(self):
        cancel = getattr(self, '_preview_cancel', None)
        if cancel is not None:
            cancel.set()
        return True

    def tts_preset_preview_save(self, ident, text):
        """F191: son okutulan taslagi sesin onizlemesi olarak saklar (ornek metniyle)."""
        try:
            saved = voice_presets.keep_preview(APP_DIR, str(ident or ''), text)
        except (ValueError, OSError) as error:
            return _error(error)
        return dict(self.tts_presets(), saved=self._with_preview(saved))

    def tts_preset_preview_delete(self, ident):
        try:
            voice_presets.drop_preview(APP_DIR, str(ident or ''))
        except (ValueError, OSError) as error:
            return _error(error)
        return self.tts_presets()

    def tts_preset_delete(self, ident):
        try:
            voice_presets.remove(APP_DIR, str(ident or ''))
        except (ValueError, OSError) as error:
            return _error(error)
        tts = dict(self.ui_prefs().get('tts', {}))
        if tts.get('active_preset') == ident:
            tts['active_preset'] = ''
            self.save_ui_prefs({'tts': tts})
        return self.tts_presets()

    def tts_preset_order(self, ids):
        """F179: kayitli seslerin sirasi (Metinden ses > Kayitli sesler); tum ses secicileri bu sirayla listeler."""
        try:
            voice_presets.reorder(APP_DIR, [str(ident) for ident in ids or []])
        except OSError as error:
            return _error(error)
        return self.tts_presets()

    def tts_preset_image(self, path=None):
        """Ses resmi: yol verilmezse dosya penceresi acilir. {'image': data URL}; vazgecilirse None."""
        path = path or self._dialog('open_file', 'Ses resmi seç', ('Görseller (' + ';'.join(voice_presets.IMAGE_TYPES) + ')',))
        if not path:
            return None
        try:
            return {'image': voice_presets.image_from_file(path)}
        except ValueError as error:
            return _error(error)
        except OSError as error:
            return {'error': f'Görsel açılamadı: {path} ({error.strerror or error})'}

    def tts_preset_apply(self, ident):
        """Onayari secili ses yapar (ui.json 'tts'); ident bos ise secim kalkar, Ayarlar'daki ses gecerli olur.
        Guncel tts tercihlerini dondurur; okuyucu motoru tts_load ile yeniden hazirlar."""
        if not ident:
            tts = dict(self.ui_prefs().get('tts', {}), active_preset='')
            self.save_ui_prefs({'tts': tts})
            return {'tts': tts}
        preset = voice_presets.get(APP_DIR, str(ident))
        if preset is None:
            return {'error': 'Ses kaydı bulunamadı.'}
        if preset['voice'] not in self._voice_specs():
            return {'error': 'Bu sesin motoru kurulu değil; Ayarlar → Sesli okuma bölümünden kurun.'}
        return {'tts': self._apply_preset(preset)}

    def _apply_preset(self, preset):
        spec = self._voice_specs().get(preset['voice'], {})
        language = spec.get('language', 'tr')
        tts = dict(self.ui_prefs().get('tts', {}))
        tts['voices'] = dict(tts.get('voices') or {}, **{language: preset['voice']})
        tts['options'] = dict(tts.get('options') or {}, **{preset['voice']: dict(preset.get('options') or {})})
        tts['active_preset'] = preset['id']
        self.save_ui_prefs({'tts': tts})
        return tts

    # ------------------------------------------------------------------ metinden ses (F178)
    def _speech_running(self):
        job = getattr(self, '_speech_job', None)
        return job is not None and job.is_alive()

    def tts_speech_folder(self):
        """Ciktinin yazilacagi klasor (pencereyle secilir): {'folder'}; vazgecilirse None."""
        chosen = self._dialog('open_folder', 'Ses dosyalarının kaydedileceği klasörü seç')
        return {'folder': str(chosen)} if chosen else None

    def tts_speech_read(self, path):
        """Birakilan metin dosyasinin icerigi: {'text', 'name'}."""
        try:
            return {'text': text_speech.read_text(path), 'name': Path(path).stem}
        except (ValueError, OSError) as error:
            return _error(error)

    def tts_speech_create(self, sentences, gaps=None, breaks=None, voice='', folder='', name='', speed=1.0, fmt='wav'):
        """Metni `voice` sesiyle (''=Ayarlardaki ses, 'preset:<kimlik>', '<motor>/<ses>') okutup `folder`'a yazar.
        `breaks`: paragraf sonu cumle dizinleri. Arka planda; ilerleme ve sonuc 'tts_speech' olayiyla gelir."""
        if self._speech_running():
            return {'error': 'Bir ses kaydı zaten sürüyor.'}
        running = getattr(self, '_tool_running', None)
        if (running is not None and running() and self._tool['kind'] in ('dub', 'dubgen')) or self._audiobook_running():
            return {'error': 'Ses motoru şu an dublaj ya da sesli kitap için kullanılıyor.'}
        sentences = list(sentences or ())
        pairs = text_speech.clean(sentences, gaps)
        if not pairs:
            return {'error': 'Seslendirilecek metin yok.'}
        if sum(len(text) for text, _gap in pairs) > text_speech.TEXT_LIMIT:
            return {'error': 'Metin çok uzun (en fazla 200.000 karakter).'}
        folder = str(folder or '').strip()
        if not folder or not Path(folder).is_dir():
            return {'error': 'Kayıt klasörü bulunamadı; bir klasör seçin.'}
        fmt = fmt if fmt in text_speech.FORMATS else 'wav'
        override = self._voice_override(voice)
        if voice and override is None:
            return {'error': 'Seçilen ses bulunamadı.'}
        language = self._override_language(override, 'tr')
        # breaks gelen dizinlerdir; bos cumleler atlandigi icin pairs dizinlerine cevrilir
        kept = [i for i, text in enumerate(sentences) if ' '.join(str(text).split())]
        wanted = {int(i) for i in (breaks or ()) if isinstance(i, (int, float))}
        marks = [index for index, original in enumerate(kept) if original in wanted]
        try:
            target = text_speech.output_path(folder, name, pairs[0][0], fmt)
        except OSError as error:
            return _error(error)
        cancel = threading.Event()
        self._speech_cancel = cancel

        def work():
            try:
                self._emit('tts_speech', {'done': 0, 'total': len(pairs), 'loading': True})
                error = self._load_and_wait(language, override, cancel)
                if cancel.is_set():
                    raise text_speech.Cancelled('Durduruldu.')
                if error:
                    raise RuntimeError(error)
                engines = self._engines()
                groups = text_speech.group(pairs, engines.group_chars(language, override), marks)
                seconds = text_speech.write(engines, groups, speed, target, language, override,
                                            lambda done, total: self._emit('tts_speech', {'done': done, 'total': total}),
                                            cancel)
                self._log('Metinden ses kaydedildi: ' + str(target))
                try:
                    url = self._media.file_url(target)   # sayfada dinlemek icin
                except Exception:
                    url = ''
                self._emit('tts_speech', {'finished': True, 'path': str(target), 'url': url, 'duration': seconds,
                                          'count': len(pairs)})
            except text_speech.Cancelled:
                self._emit('tts_speech', {'finished': True, 'cancelled': True})
            except Exception as error:
                self._log(f'HATA: Metinden ses kaydedilemedi: {error}')
                self._emit('tts_speech', {'finished': True, 'error': str(error)})

        self._speech_job = threading.Thread(target=work, name='aktar-tts-speech', daemon=True)
        self._speech_job.start()
        return {'started': True, 'path': str(target), 'total': len(pairs)}

    def tts_speech_cancel(self):
        cancel = getattr(self, '_speech_cancel', None)
        if cancel:
            cancel.set()
        return True

    def _stop_tts_for_close(self):
        """Pencere kapaninca: hazirlama durur, motor sureci kapatilir."""
        self.tts_prepare_cancel()
        self.tts_audiobook_cancel()
        self.tts_speech_cancel()
        self.tts_preset_preview_cancel()
        if getattr(self, '_keep_awake', None) is not None:
            self._keep_awake.set(False)
        cancel = getattr(self, '_emotion_cancel', None)
        if cancel is not None:
            cancel.set()   # F168: model sunucusuyla etiketleme
        job = getattr(self, '_audiobook_job', None)
        if job is not None and job.is_alive():
            job.join(5)
        cached = getattr(self, '_engines_cache', None)
        if cached is not None:
            cached.shutdown()
